"""HTTP front of the browser container: one agent-browser session per chat.

Nodes reach it through ``gateway.py``.  Every request names a session.  Elements
are addressed by the refs of the last snapshot (``e12``), and an action carries
the page and label its approval was given for, so a page that changed in the
meantime cannot swap what gets clicked.

Everything but ``/health`` needs the token in ``PEBBLE_BROWSER_TOKEN``, which
the nodes have too.  Without one set here no person can take a browser over.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import glob
import hmac
import json
import os
import re
import signal
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, quote_plus

from browser_logins import Logins, chromium, host_of  # type: ignore[import-not-found]
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import JSONResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Coroutine

    from starlette.requests import Request
    from starlette.types import ASGIApp, Receive, Scope, Send
    from websockets.asyncio.client import ClientConnection

MAX_SESSIONS = max(1, int(os.environ.get("BROWSER_MAX_SESSIONS", "1")))
IDLE_SECONDS = float(os.environ.get("BROWSER_IDLE_SECONDS", "600"))
# A chat that asks for a browser may take over one unused for this long.
YIELD_SECONDS = float(os.environ.get("BROWSER_YIELD_SECONDS", "120"))
COMMAND_TIMEOUT = 45.0
MAX_CHARS = 60_000
ASK_SECONDS = 5.0  # for the address when a view opens
MAX_INPUTS = 1000  # a person's, waiting for the page
SETTLE_SECONDS = 1.0
MAX_WATCHERS = 64
MAX_WATCHERS_PER_SESSION = 16  # more than the node allows one user
MAX_FPS = 5
MAX_FPS_HELD = 15  # while a person uses the browser
HOLD_SECONDS = 300.0  # a person who does nothing for this long has left
HOLD_WAIT = 30.0  # how long an agent's call waits for a person to finish
MAX_FRAME = 4 * 1024 * 1024
LINK_SECONDS = 5.0  # how long input waits for a view that is still connecting
# Taken out of the environment, so that no Chromium inherits it.
TOKEN = os.environ.pop("PEBBLE_BROWSER_TOKEN", "").strip()

_SESSION = re.compile(r"[A-Za-z0-9_-]{1,64}")
_REF = re.compile(r"e\d{1,6}")
_KEY = re.compile(r"((Control|Shift|Alt|Meta)\+){0,3}([A-Za-z0-9]|[A-Z][A-Za-z]{1,15}|F\d{1,2})")
_FIELD = re.compile(
    r"(\s*- (?:textbox|searchbox|combobox|spinbutton)\b.*?\[[^\]]*ref=e\d+\]):.*", re.DOTALL
)
_DIRECTIONS = {"up", "down", "left", "right"}
ACTS = {"click", "fill", "select", "press"}
IN_USE = (
    "the person is using the browser. Do not try again now: "
    "stop here and tell them to write when they are done"
)


class BrowserError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class Session:
    name: str
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    used: float = field(default_factory=time.monotonic)
    refs: dict[str, dict[str, str]] = field(default_factory=dict)
    url: str = ""
    title: str = ""
    # A person has taken over: nothing the agent asks for runs until they hand
    # back.  `ready` once the agent's last action is through.
    held: bool = False
    ready: bool = False
    held_at: float = 0.0
    # How often a person was at it.  What was approved before that is void, and
    # `unseen` until the agent has looked at what they left.
    turn: int = 0
    unseen: bool = False
    # Open windows, oldest first, and the one in front.  [] until the stream said.
    windows: list[str] = field(default_factory=list)
    front: str = ""
    free: asyncio.Event = field(default_factory=asyncio.Event)
    typed: Typed = field(default_factory=lambda: Typed())
    # The owner's saved logins, if this browser started with them.
    logins: Logins | None = None
    visited: set[str] = field(default_factory=set)  # hosts, while held
    logging_in: bool = False  # the person typed something while they had it


class Typed:
    """What a person typed, kept only to take it out of what the agent reads."""

    # Shorter pieces would blank ordinary words everywhere.
    SHORTEST = 4

    def __init__(self) -> None:
        self.any = False
        self._run = ""
        self._runs: list[str] = []

    def add(self, text: str) -> None:
        self.any = True
        self._run += text

    def backspace(self) -> None:
        self._run = self._run[:-1]

    def end(self) -> None:
        """The person moved on: a click, Enter, Tab or an arrow key."""
        run, self._run = self._run.strip(), ""
        if len(run) >= self.SHORTEST and run not in self._runs:
            self._runs = sorted([*self._runs[-199:], run], key=len, reverse=True)

    def hide(self, text: str) -> str:
        for run in self._runs:
            forms = "|".join(re.escape(f) for f in {run, quote(run), quote_plus(run)})
            text = re.sub(forms, "•••", text, flags=re.IGNORECASE)
        return text

    def hide_fields(self, snapshot: str) -> str:
        """A page's elements without the contents of its fields."""
        if not self.any:
            return snapshot
        lines = []
        in_value = False
        for line in snapshot.splitlines():
            if not re.match(r"\s*- ", line) and in_value:
                continue  # the value goes on
            found = _FIELD.match(line)
            in_value = found is not None
            lines.append(found.group(1) if found else line)
        return self.hide("\n".join(lines))


sessions: dict[str, Session] = {}
_slots = asyncio.Lock()


async def run(session: str, *args: str) -> dict[str, Any]:
    """One agent-browser command; returns its ``data``."""
    proc = await asyncio.create_subprocess_exec(
        "agent-browser",
        "--session",
        session,
        "--json",
        *args,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), COMMAND_TIMEOUT)
    except TimeoutError:
        raise BrowserError("the page took too long", 504) from None
    finally:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
    try:
        reply = json.loads(out)
    except ValueError:
        raise BrowserError("the browser gave no answer", 502) from None
    if not reply.get("success"):
        raise BrowserError(str(reply.get("error") or "the browser refused")[:500], 422)
    data = reply.get("data")
    return data if isinstance(data, dict) else {}


def unsandboxed() -> bool:
    """Whether any Chromium here runs with its sandbox switched off."""
    for path in glob.glob("/proc/[0-9]*/cmdline"):
        with contextlib.suppress(OSError), open(path, "rb") as f:
            argv = f.read().split(b"\0")
            if b"chromium" in argv[0] and b"--no-sandbox" in argv:
                return True
    return False


def state_file(name: str, kind: str) -> Path:
    """agent-browser keeps a session's process id and stream port in files."""
    return Path.home() / ".agent-browser" / f"{name}.{kind}"


async def end_browser(name: str) -> None:
    """End a session's agent-browser; Chromium and its profile go with it.

    Not with its ``close`` command: policy.json does not allow that one.
    """
    try:
        pid = int(state_file(name, "pid").read_text())
        os.kill(pid, signal.SIGTERM)
        for _ in range(50):
            await asyncio.sleep(0.1)
            os.kill(pid, 0)
        os.kill(pid, signal.SIGKILL)
    except (OSError, ValueError):
        pass  # gone


def browser_pid(name: str) -> int:
    try:
        return int(state_file(name, "pid").read_text())
    except ValueError as e:
        raise OSError("no browser") from e


async def load_logins(s: Session) -> None:
    if s.logins is None:
        return
    pid = browser_pid(s.name)
    cookies = s.logins.for_browser()
    try:
        await chromium(pid, "Storage.setCookies", cookies=cookies)
    except OSError:
        # One cookie it does not like refuses them all.
        for cookie in cookies:
            with contextlib.suppress(OSError):
                await chromium(pid, "Storage.setCookies", cookies=[cookie])


async def keep_logins(s: Session, used: set[str]) -> None:
    """Save the browser's cookies for the listed sites, and for *used* hosts."""
    if s.logins is None:
        return
    with contextlib.suppress(OSError, ValueError, WebSocketException, TimeoutError):
        async with asyncio.timeout(10):
            found = await chromium(browser_pid(s.name), "Storage.getCookies")
        s.logins.update(found.get("cookies") or [], used)


async def close(session: Session) -> None:
    if sessions.get(session.name) is not session:
        return
    await keep_logins(session, set())
    sessions.pop(session.name, None)
    await end_browser(session.name)


async def acquire(name: str, logins: Logins | None = None) -> Session:
    async with _slots:
        if name in sessions:
            return sessions[name]
        profile = logins.profile if logins else None
        # Two browsers with the same logins would overwrite each other's.
        same = [s for s in sessions.values() if s.logins and s.logins.profile == profile]
        while same or len(sessions) >= MAX_SESSIONS:
            idle = [s for s in same or sessions.values() if not s.held and not s.lock.locked()]
            oldest = min(idle, key=lambda s: s.used, default=None)
            if oldest is None or time.monotonic() - oldest.used < YIELD_SECONDS:
                raise BrowserError("another chat is using the browser, try again in a minute", 409)
            await close(oldest)
            same = []
        sessions[name] = Session(name, logins=logins)
        return sessions[name]


def given_logins(body: dict[str, Any]) -> Logins | None:
    """The owner's logins, if the node sent their key and they are switched on."""
    sent = body.get("logins")
    if not isinstance(sent, dict):
        return None
    try:
        logins = Logins(str(sent.get("profile") or ""), str(sent.get("key") or ""))
    except ValueError:
        raise BrowserError("bad logins") from None
    return logins if logins.on else None


async def part_with_other_logins(name: str, logins: Logins | None, action: str) -> None:
    """End a browser whose logins do not belong to whoever is asking now.

    A node sends no logins when somebody else writes in the chat.
    """
    s = sessions.get(name)
    if s is None or s.held:
        return
    wanted = logins.profile if logins else None
    has = s.logins.profile if s.logins else None
    if has != wanted and (has or action == "open"):
        async with s.lock:
            await close(s)


async def look(s: Session) -> dict[str, Any]:
    data = await run(s.name, "snapshot", "-c", "-i")
    refs = data.get("refs") or {}
    s.refs = {
        k: {"role": str(v.get("role", "")), "name": s.typed.hide(str(v.get("name", "")))[:200]}
        for k, v in refs.items()
    }
    told = {w: w.url for w in Watcher.all if w.name == s.name}
    url = str((await run(s.name, "get", "url")).get("url", ""))
    if url != s.url:
        s.url, s.title = url, ""  # the old title is not this page's
    for w, before in told.items():
        if w.url == before:  # else the stream just said something newer
            w.url = ""
    s.title = str((await run(s.name, "get", "title")).get("title", ""))
    text = ""
    with contextlib.suppress(BrowserError):  # an image or an empty document
        text = str((await run(s.name, "get", "text", "body")).get("text", ""))
    s.unseen = False
    return {
        "url": s.typed.hide(s.url),
        "title": s.typed.hide(s.title),
        "text": s.typed.hide(text)[:MAX_CHARS],
        "elements": s.typed.hide_fields(str(data.get("snapshot", "")))[:MAX_CHARS],
    }


async def check_target(s: Session, body: dict[str, Any]) -> None:
    """The page and element are still what the approval showed."""
    now = str((await run(s.name, "get", "url")).get("url", ""))
    if now != s.url or body.get("url") != s.typed.hide(s.url):
        raise BrowserError("the page changed since you last looked, look again", 409)
    ref = body.get("ref")
    if ref is None:
        return
    if not isinstance(ref, str) or not _REF.fullmatch(ref) or ref not in s.refs:
        raise BrowserError(f"no element {ref!r} here, look again", 409)
    if body.get("expect") != s.refs[ref]:
        raise BrowserError("that element changed since you last looked, look again", 409)


async def act(s: Session, action: str, body: dict[str, Any]) -> None:
    if s.unseen or body.get("turn", 0) != s.turn:
        raise BrowserError("a person used the browser since you last looked, look again", 409)
    ref, value = body.get("ref"), body.get("value")
    if isinstance(ref, str) and ref in s.refs:
        await point_at(s, ref)
    # Last, so nothing lies between the check and the action.
    await check_target(s, body)
    if action == "press":
        if not isinstance(value, str) or not _KEY.fullmatch(value):
            raise BrowserError("value must be a key such as Enter, Tab or Control+a")
        if ref:
            await run(s.name, "focus", f"@{ref}")
        await run(s.name, "press", value)
        return
    if not ref:
        raise BrowserError(f"{action} needs an element")
    if action == "click":
        await run(s.name, "click", f"@{ref}")
        return
    if not isinstance(value, str) or len(value) > 10_000:
        raise BrowserError(f"{action} needs a value")
    if value.startswith("-"):
        # The command line would read it as an option.
        raise BrowserError("text that starts with '-' is not supported")
    await run(s.name, action, f"@{ref}", value)


async def handle(request: Request) -> JSONResponse:
    name, action = request.path_params["session"], request.path_params["action"]
    try:
        if not _SESSION.fullmatch(name):
            raise BrowserError("bad session")
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise BrowserError("bad request")
        logins = given_logins(body)
        waiting = sessions.get(name)
        if waiting is not None and waiting.held:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(waiting.free.wait(), HOLD_WAIT)
        await part_with_other_logins(name, logins, action)
        if action != "open" and name not in sessions:
            raise BrowserError("no page is open, open one first", 409)
        s = await acquire(name, logins)
        async with s.lock:
            if s.held:
                raise BrowserError(IN_USE, 423)
            if sessions.get(name) is not s:
                raise BrowserError("no page is open, open one first", 409)
            s.used = time.monotonic()
            try:
                return JSONResponse(await dispatch(s, action, body))
            finally:
                s.used = time.monotonic()
    except BrowserError as e:
        return JSONResponse({"error": str(e)}, status_code=e.status)


async def dispatch(s: Session, action: str, body: dict[str, Any]) -> dict[str, Any]:
    if action == "state":
        return {
            "url": s.typed.hide(s.url),
            "title": s.typed.hide(s.title),
            "refs": s.refs,
            "turn": s.turn,
            # Whether a saved login may count on this page.
            "login": s.logins is not None and s.logins.covers(s.url),
        }
    if action == "close":
        await close(s)
        return {"closed": True}
    if action == "open":
        url = body.get("url")
        if not isinstance(url, str) or not re.match(r"https?://[^\s]+$", url):
            raise BrowserError("url must start with http:// or https://")
        try:
            if s.logins and not s.url:
                await run(s.name, "open", "about:blank")
                await load_logins(s)
            await run(s.name, "open", url)
        except (BrowserError, OSError) as e:
            if not s.url:
                s.logins = None  # nothing to save
                await close(s)
            if isinstance(e, BrowserError):
                raise
            raise BrowserError("the saved logins could not be loaded", 500) from None
        if unsandboxed():
            s.logins = None
            await close(s)
            raise BrowserError("Chromium started without its sandbox, refusing to use it", 500)
    elif action == "back":
        await run(s.name, "back")
    elif action == "scroll":
        if body.get("value") not in _DIRECTIONS:
            raise BrowserError("value must be up, down, left or right")
        await run(s.name, "scroll", body["value"], "800")
    elif action in ACTS:
        await act(s, action, body)
        with contextlib.suppress(BrowserError):
            await run(s.name, "wait", "600")
    elif action not in ("look", "read"):
        raise BrowserError("unknown action", 404)
    return await look(s)


def number(value: Any) -> float:
    return float(value) if isinstance(value, (int, float)) and abs(value) < 1e6 else 0.0


class Watcher:
    """One open live view: pictures of a session's page, never its content.

    To the viewer: ``page`` (url, title), ``size`` and ``pointer`` (CSS pixels
    of the page), ``held``, ``refused`` (a take-over), ``windows`` (count), ``closed``, and JPEG frames as binary messages.  The
    viewer answers each frame with ``{"type": "ack"}`` once it is drawn, and only
    then is the next one asked for, so a slow connection skips frames.

    ``take``, ``release`` and input (see ``to_input``) let a person use the
    browser.  The node passes these on for the chat's owner only.
    """

    all: set[Watcher] = set()

    def __init__(self, ws: WebSocket, name: str) -> None:
        self.ws, self.name = ws, name
        self.drawn = asyncio.Event()
        self.stream: ClientConnection | None = None
        self.linked = asyncio.Event()  # `stream` is there
        self.inputs: asyncio.Queue[tuple[Session, dict[str, Any]]] = asyncio.Queue(MAX_INPUTS)
        # From other tasks, so nobody waits for a slow viewer.
        self.post: asyncio.Queue[dict[str, Any]] = asyncio.Queue(20)
        self.url = ""  # from the stream, if that is newer than the last look
        self.sent: dict[str, Any] = {}

    async def tell(self, kind: str, **fields: Any) -> None:
        """Send a message unless it says the same as the last of its kind."""
        if self.sent.get(kind) != fields:
            self.sent[kind] = fields
            await self.ws.send_json({"type": kind, **fields})

    async def tell_held(self, s: Session) -> None:
        held = held_state(s)
        if self.sent.get("held") != held:
            # The node kept these from everybody but the owner.
            self.sent.pop("page", None)
            self.sent.pop("size", None)
        await self.tell("held", **held)

    async def tell_page(self) -> None:
        s = sessions.get(self.name)
        if s is None:
            return
        await self.tell_held(s)  # first, as it decides who may see the rest
        url = self.url or s.url
        await self.tell("page", url=url[:2000], title=s.title[:300] if url == s.url else "")

    async def listen(self) -> None:
        """What the viewer sends, until they leave."""
        with contextlib.suppress(WebSocketDisconnect):
            while True:
                raw = await self.ws.receive_text()
                try:
                    message = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(message, dict):
                    continue
                kind, s = message.get("type"), sessions.get(self.name)
                if kind == "ack":
                    self.drawn.set()
                elif s is None or not s.url:
                    continue
                elif kind == "take":
                    if TOKEN:
                        take(s)
                    else:
                        tell_viewers(s, "refused")
                elif kind == "release" and s.held:
                    await self.settle()
                    in_background(hand_back(s))
                elif s.held and s.ready:
                    with contextlib.suppress(asyncio.QueueFull):
                        self.inputs.put_nowait((s, message))
        await self.settle()

    async def settle(self) -> None:
        """What was typed last still counts, but a dead page holds nobody up."""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.inputs.join(), SETTLE_SECONDS)

    async def work(self) -> None:
        """Input in its order; apart from `listen`, so letting go never waits for it."""
        while True:
            s, message = await self.inputs.get()
            if s.held and s.ready:
                await self.use(s, message)
            self.inputs.task_done()

    async def use(self, s: Session, message: dict[str, Any]) -> None:
        s.held_at = time.monotonic()
        if message.get("type") == "window":
            await self.next_window(s)
            return
        note_typing(s.typed, message)
        s.logging_in = s.logging_in or message.get("type") == "text"
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.linked.wait(), LINK_SECONDS)
        stream = self.stream
        if stream is not None:
            with contextlib.suppress(WebSocketException):
                for event in to_input(message):
                    await stream.send(json.dumps(event))

    async def next_window(self, s: Session) -> None:
        if len(s.windows) > 1 and s.front in s.windows:
            at = (s.windows.index(s.front) + 1) % len(s.windows)
            await to_front(s, s.windows[at])

    async def see_windows(self, tabs: list[dict[str, Any]]) -> None:
        """Follow a window that the page opened for the person, such as a sign-in.

        agent-browser follows one only after the agent's own click, and goes back
        by itself when the window closes.
        """
        s = sessions.get(self.name)
        if s is None:
            return
        before, s.windows = s.windows, [str(t.get("tabId")) for t in tabs]
        s.front = next((str(t.get("tabId")) for t in tabs if t.get("active") is True), "")
        new = [w for w in s.windows if w not in before]
        if before and new and s.held and new[-1] != s.front:
            await to_front(s, new[-1])
        if len(tabs) > 1 or "windows" in self.sent:
            await self.tell("windows", count=len(tabs))

    async def deliver(self) -> None:
        while True:
            message = await self.post.get()
            kind = message.pop("type")
            if kind != "held":
                self.sent.pop(kind, None)  # the same place twice is two clicks
                await self.tell(kind, **message)
                continue
            s = sessions.get(self.name)
            if s is None:
                continue
            if self.stream is not None:
                fps = MAX_FPS_HELD if s.held else MAX_FPS
                with contextlib.suppress(WebSocketException):
                    await self.stream.send(json.dumps({"type": "config", "maxFps": fps}))
            await self.tell_held(s)

    async def show(self) -> None:
        while True:
            s = sessions.get(self.name)
            if s is None or not s.url:
                self.sent.pop("page", None)
                await self.tell("closed")
                await asyncio.sleep(0.5)
                continue
            self.sent.pop("closed", None)
            await self.tell_held(s)
            with contextlib.suppress(OSError, TimeoutError, WebSocketException, BrowserError):
                await self.follow(stream_port(s), MAX_FPS_HELD if s.held else MAX_FPS)
            await asyncio.sleep(0.5)

    async def follow(self, port: int, fps: int) -> None:
        """Pass on one browser's stream until it ends.

        Only pictures and the address.  The stream also repeats every command,
        typed text included; that stays here.
        """
        address = f"ws://127.0.0.1:{port}/?pacing=ack&maxFps={fps}"
        async with connect(address, max_size=MAX_FRAME * 2, proxy=None) as stream:
            # The page may have moved while nobody watched.  The stream begins with
            # what it last knew, so whatever it said before the question is old.
            asked = time.time() * 1000
            now = await asyncio.wait_for(run(self.name, "get", "url"), ASK_SECONDS)
            self.url = str(now.get("url") or "")
            await self.tell_page()
            self.stream = stream
            self.linked.set()
            try:
                while True:
                    try:
                        raw = await asyncio.wait_for(stream.recv(), 1)
                    except TimeoutError:
                        await self.tell_page()  # the title comes from the next look
                        continue
                    message = json.loads(raw)
                    kind = message.get("type") if isinstance(message, dict) else None
                    if kind == "tabs":
                        await self.see_windows(message.get("tabs") or [])
                    if kind in ("url", "tabs"):
                        at = message.get("timestamp")
                        if isinstance(at, int | float) and at < asked:
                            continue
                    if kind == "frame":
                        await self.tell_page()  # never a picture under an old address
                        await self.frame(message)
                        await stream.send(json.dumps({"type": "ack", "seq": message.get("seq")}))
                    elif kind == "url":
                        self.url = str(message.get("url") or "")
                        note_visit(self.name, self.url)
                        await self.tell_page()
                    elif kind == "tabs":  # all there is when a click opens a new tab
                        for tab in message.get("tabs") or []:
                            if tab.get("active") is True:
                                self.url = str(tab.get("url") or "")
                        await self.tell_page()
            finally:
                self.stream = None
                self.linked.clear()

    async def frame(self, message: dict[str, Any]) -> None:
        try:
            jpeg = base64.b64decode(message.get("data") or "", validate=True)
        except (binascii.Error, TypeError, ValueError):
            return
        if not jpeg.startswith(b"\xff\xd8\xff") or len(jpeg) > MAX_FRAME:
            return
        meta = message.get("metadata") or {}
        await self.tell(
            "size", width=number(meta.get("deviceWidth")), height=number(meta.get("deviceHeight"))
        )
        self.drawn.clear()
        await self.ws.send_bytes(jpeg)
        await self.drawn.wait()


async def to_front(s: Session, window: str) -> None:
    if re.fullmatch(r"t\d{1,6}", window):
        with contextlib.suppress(BrowserError):
            await run(s.name, "tab", window)


async def ask_for_windows() -> None:
    """The stream lists the windows only when a command runs."""
    while True:
        await asyncio.sleep(1)
        for s in list(sessions.values()):
            if s.held and s.ready and time.monotonic() - s.held_at < 30:
                with contextlib.suppress(BrowserError):
                    await run(s.name, "get", "url")


def tell_viewers(s: Session, kind: str, **fields: Any) -> None:
    for w in Watcher.all:
        if w.name == s.name:
            with contextlib.suppress(asyncio.QueueFull):
                w.post.put_nowait({"type": kind, **fields})


async def point_at(s: Session, ref: str) -> None:
    """Tell the viewers which element the agent is about to use."""
    if not any(w.name == s.name for w in Watcher.all):
        return
    with contextlib.suppress(BrowserError):
        await run(s.name, "scrollintoview", f"@{ref}")
        box = await run(s.name, "get", "box", f"@{ref}")
        x, y, w, h = (number(box.get(k)) for k in ("x", "y", "width", "height"))
        tell_viewers(s, "pointer", x=x + w / 2, y=y + h / 2)


_background: set[asyncio.Task[None]] = set()


def in_background(work: Coroutine[Any, Any, None]) -> None:
    task = asyncio.create_task(work)
    _background.add(task)
    task.add_done_callback(_background.discard)


def held_state(s: Session) -> dict[str, bool]:
    # `private`: it shows the owner's own accounts, so only the owner may watch.
    return {"on": s.held, "ready": s.ready, "private": s.logins is not None}


def note_visit(name: str, url: str) -> None:
    s = sessions.get(name)
    if s is not None and s.held and (host := host_of(url)):
        s.visited.add(host)


def take(s: Session) -> None:
    """A person takes over, once the agent's running action is through."""
    if s.held:
        return
    s.held, s.ready, s.held_at = True, False, time.monotonic()
    s.visited, s.logging_in = set(), False
    s.free.clear()
    tell_viewers(s, "held")

    async def when_quiet() -> None:
        async with s.lock:
            if s.held:
                s.ready = True
                note_visit(s.name, s.url)
                tell_viewers(s, "held")

    in_background(when_quiet())


async def hand_back(s: Session) -> None:
    """Save what the person logged in to, then let go."""
    turn = s.turn
    s.ready = False
    if s.logins and s.logging_in:
        s.logging_in = False
        with contextlib.suppress(BrowserError, TimeoutError):
            now = await asyncio.wait_for(run(s.name, "get", "url"), ASK_SECONDS)
            note_visit(s.name, str(now.get("url", "")))
        await keep_logins(s, s.visited)
    if s.held and s.turn == turn:  # not pressed twice
        release(s)


def release(s: Session) -> None:
    s.typed.end()
    s.held = s.ready = False
    s.used = time.monotonic()
    s.turn += 1
    s.unseen = True
    s.refs = {}
    s.free.set()
    tell_viewers(s, "held")


_MOUSE = {
    "down": "mousePressed",
    "up": "mouseReleased",
    "move": "mouseMoved",
    "wheel": "mouseWheel",
}
_BUTTONS = {"left": 1, "right": 2, "middle": 4}
_KEY_NAME = re.compile(r"[ -~]|[A-Z][A-Za-z0-9]{1,24}")


def to_input(message: dict[str, Any]) -> list[dict[str, Any]]:
    """A person's action as agent-browser's input events; [] if it is none.

    ``mouse`` (event, x, y, button, clicks, dx, dy, mods), ``key`` (event, key,
    code, mods) and ``text`` (text).
    """
    kind, event = message.get("type"), message.get("event")
    mods = int(number(message.get("mods"))) & 15
    if kind == "mouse" and event in _MOUSE:
        out: dict[str, Any] = {
            "type": "input_mouse",
            "eventType": _MOUSE[event],
            "x": number(message.get("x")),
            "y": number(message.get("y")),
            "modifiers": mods,
        }
        if event == "wheel":
            out.update(deltaX=number(message.get("dx")), deltaY=number(message.get("dy")))
        elif event == "move":
            if message.get("button") in _BUTTONS:  # dragging
                out["button"] = message["button"]
                out["buttons"] = _BUTTONS[message["button"]]
        else:
            button = message.get("button")
            out["button"] = button if button in ("right", "middle") else "left"
            out["clickCount"] = min(3, max(1, int(number(message.get("clicks")))))
        return [out]
    if kind == "key" and event in ("down", "up"):
        key, code = message.get("key"), message.get("code")
        if not isinstance(key, str) or not _KEY_NAME.fullmatch(key):
            return []
        if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9]{1,24}", code):
            code = key
        return [_key_event(event == "down", key, code, mods, "\r" if key == "Enter" else "")]
    if kind == "text" and isinstance(message.get("text"), str):
        events: list[dict[str, Any]] = []
        for char in message["text"][:2000].replace("\r\n", "\n"):
            if char == "\n":
                events += [_key_event(d, "Enter", "Enter", 0, "\r") for d in (True, False)]
            elif " " <= char <= "~":
                # As key presses, for pages that listen to those.
                events += [_key_event(d, char, "", 0, char) for d in (True, False)]
            elif char.isprintable():
                events.append({"type": "input_keyboard", "eventType": "char", "text": char})
        return events
    return []


def _key_event(down: bool, key: str, code: str, mods: int, text: str) -> dict[str, Any]:
    out: dict[str, Any] = {
        "type": "input_keyboard",
        "eventType": "keyDown" if down else "keyUp",
        "key": key,
        "modifiers": mods,
    }
    if code:
        out["code"] = code
    if text and down:
        out["text"] = text
    return out


def note_typing(typed: Typed, message: dict[str, Any]) -> None:
    kind = message.get("type")
    if kind == "text" and isinstance(message.get("text"), str):
        for i, line in enumerate(message["text"][:2000].splitlines() or [""]):
            if i:
                typed.end()
            typed.add(line)
    elif message.get("event") == "down":
        if kind == "key" and message.get("key") == "Backspace" and not message.get("mods"):
            typed.backspace()
        else:
            typed.end()


def stream_port(s: Session) -> int:
    """Where agent-browser streams.  Its own command for this is not in policy.json."""
    try:
        return int(state_file(s.name, "stream").read_text())
    except ValueError as e:
        raise OSError("no stream") from e


async def watch(ws: WebSocket) -> None:
    """WS /v1/{session}/watch.  Watching does not keep a browser open."""
    name = ws.path_params["session"]
    # Who waits at a closed browser takes nobody else's place.
    busy = sum(w.name in sessions for w in Watcher.all)
    same = sum(w.name == name for w in Watcher.all)
    if not _SESSION.fullmatch(name) or busy >= MAX_WATCHERS or same >= MAX_WATCHERS_PER_SESSION:
        await ws.close(1008)
        return
    watcher = Watcher(ws, name)
    Watcher.all.add(watcher)
    tasks: list[asyncio.Task[None]] = []
    try:
        await ws.accept()
        parts = (watcher.listen, watcher.show, watcher.deliver, watcher.work)
        tasks = [asyncio.create_task(part()) for part in parts]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        await asyncio.wait(tasks[:1], timeout=1)  # what they typed last still counts
    finally:
        Watcher.all.discard(watcher)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks)


async def reap() -> None:
    while True:
        await asyncio.sleep(30)
        for s in list(sessions.values()):
            if s.held:
                if time.monotonic() - s.held_at > HOLD_SECONDS:
                    await hand_back(s)
            elif not s.lock.locked() and time.monotonic() - s.used > IDLE_SECONDS:
                await close(s)


@contextlib.asynccontextmanager
async def lifespan(_app: Starlette) -> AsyncIterator[None]:
    tasks = [asyncio.create_task(reap()), asyncio.create_task(ask_for_windows())]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        for s in list(sessions.values()):
            await close(s)


async def logins_api(request: Request) -> JSONResponse:
    """POST /logins/{action}: a user's saved logins.  ``status``, ``on``, ``off``, ``forget``."""
    action = request.path_params["action"]
    try:
        body = await request.json()
        logins = Logins(str(body.get("profile") or ""), str(body.get("key") or ""))
    except (ValueError, AttributeError):
        return JSONResponse({"error": "bad request"}, status_code=400)
    if action in ("off", "forget"):
        # An open browser still has them, and would save them again.
        for s in [s for s in sessions.values() if s.logins and s.logins.profile == logins.profile]:
            s.logins = None
            await close(s)
            s.held = False
            s.free.set()
    try:
        if action == "on" and not logins.on:
            logins.save()
        elif action == "off":
            logins.delete()
        elif action == "forget":
            logins.forget(str(body.get("site") or ""))
        elif action not in ("status", "on"):
            return JSONResponse({"error": "unknown action"}, status_code=404)
    except OSError:
        return JSONResponse({"error": "there is no place to keep logins"}, status_code=503)
    sites = [{"site": k, "saved": v} for k, v in sorted(logins.sites.items())]
    return JSONResponse({"on": logins.on, "sites": sites})


async def health(_request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "sessions": len(sessions)})


class TokenCheck:
    """Lets in only who has the token, if one is set."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket") and TOKEN and scope["path"] != "/health":
            given = dict(scope["headers"]).get(b"authorization", b"")
            if not hmac.compare_digest(given, f"Bearer {TOKEN}".encode()):
                if scope["type"] == "websocket":
                    await WebSocket(scope, receive, send).close(1008)
                else:
                    text = (
                        "PEBBLE_BROWSER_TOKEN is missing on this node "
                        "or not the same as the browser container's"
                    )
                    await JSONResponse({"error": text}, status_code=401)(scope, receive, send)
                return
        await self.app(scope, receive, send)


app = Starlette(
    middleware=[Middleware(TokenCheck)],
    routes=[
        Route("/health", health),
        Route("/logins/{action}", logins_api, methods=["POST"]),
        Route("/v1/{session}/{action}", handle, methods=["POST"]),
        WebSocketRoute("/v1/{session}/watch", watch),
    ],
    lifespan=lifespan,
)

if __name__ == "__main__":
    import uvicorn

    if not TOKEN:
        print(
            "WARNING: PEBBLE_BROWSER_TOKEN is not set. Every program that reaches the "
            "gateway can use this browser, and taking over is switched off.",
            flush=True,
        )
    uvicorn.run(app, host="0.0.0.0", port=8000, log_level="warning")
