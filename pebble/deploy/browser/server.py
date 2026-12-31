"""HTTP front of the browser container: one agent-browser session per chat.

Nodes reach it through ``gateway.py``.  Every request names a session.  Elements
are addressed by the refs of the last snapshot (``e12``), and an action carries
the page and label its approval was given for, so a page that changed in the
meantime cannot swap what gets clicked.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import glob
import json
import os
import re
import signal
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from starlette.requests import Request

MAX_SESSIONS = max(1, int(os.environ.get("BROWSER_MAX_SESSIONS", "1")))
IDLE_SECONDS = float(os.environ.get("BROWSER_IDLE_SECONDS", "600"))
# A chat that asks for a browser may take over one unused for this long.
YIELD_SECONDS = float(os.environ.get("BROWSER_YIELD_SECONDS", "120"))
COMMAND_TIMEOUT = 45.0
MAX_CHARS = 60_000
MAX_WATCHERS = 64
MAX_WATCHERS_PER_SESSION = 16  # more than the node allows one user
MAX_FPS = 5
MAX_FRAME = 4 * 1024 * 1024

_SESSION = re.compile(r"[A-Za-z0-9_-]{1,64}")
_REF = re.compile(r"e\d{1,6}")
_KEY = re.compile(r"((Control|Shift|Alt|Meta)\+){0,3}([A-Za-z0-9]|[A-Z][A-Za-z]{1,15}|F\d{1,2})")
_DIRECTIONS = {"up", "down", "left", "right"}
ACTS = {"click", "fill", "select", "press"}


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
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        raise BrowserError("the page took too long", 504) from None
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


async def close(session: Session) -> None:
    sessions.pop(session.name, None)
    await end_browser(session.name)


async def acquire(name: str) -> Session:
    async with _slots:
        if name in sessions:
            return sessions[name]
        while len(sessions) >= MAX_SESSIONS:
            oldest = min(sessions.values(), key=lambda s: s.used)
            if oldest.lock.locked() or time.monotonic() - oldest.used < YIELD_SECONDS:
                raise BrowserError("another chat is using the browser, try again in a minute", 409)
            await close(oldest)
        sessions[name] = Session(name)
        return sessions[name]


async def look(s: Session) -> dict[str, Any]:
    data = await run(s.name, "snapshot", "-c", "-i")
    refs = data.get("refs") or {}
    s.refs = {
        k: {"role": str(v.get("role", "")), "name": str(v.get("name", ""))[:200]}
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
    return {
        "url": s.url,
        "title": s.title,
        "text": text[:MAX_CHARS],
        "elements": str(data.get("snapshot", ""))[:MAX_CHARS],
    }


async def check_target(s: Session, body: dict[str, Any]) -> None:
    """The page and element are still what the approval showed."""
    now = str((await run(s.name, "get", "url")).get("url", ""))
    if now != s.url or body.get("url") != s.url:
        raise BrowserError("the page changed since you last looked, look again", 409)
    ref = body.get("ref")
    if ref is None:
        return
    if not isinstance(ref, str) or not _REF.fullmatch(ref) or ref not in s.refs:
        raise BrowserError(f"no element {ref!r} here, look again", 409)
    if body.get("expect") != s.refs[ref]:
        raise BrowserError("that element changed since you last looked, look again", 409)


async def act(s: Session, action: str, body: dict[str, Any]) -> None:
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
        if action != "open" and name not in sessions:
            raise BrowserError("no page is open, open one first", 409)
        s = await acquire(name)
        async with s.lock:
            s.used = time.monotonic()
            try:
                return JSONResponse(await dispatch(s, action, body))
            finally:
                s.used = time.monotonic()
    except BrowserError as e:
        return JSONResponse({"error": str(e)}, status_code=e.status)


async def dispatch(s: Session, action: str, body: dict[str, Any]) -> dict[str, Any]:
    if action == "state":
        return {"url": s.url, "title": s.title, "refs": s.refs}
    if action == "close":
        await close(s)
        return {"closed": True}
    if action == "open":
        url = body.get("url")
        if not isinstance(url, str) or not re.match(r"https?://[^\s]+$", url):
            raise BrowserError("url must start with http:// or https://")
        try:
            await run(s.name, "open", url)
        except BrowserError:
            if not s.url:
                await close(s)
            raise
        if unsandboxed():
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
    of the page), ``closed``, and JPEG frames as binary messages.  The viewer
    answers each frame with ``{"type": "ack"}`` once it is drawn, and only then
    is the next one asked for, so a slow connection skips frames.
    """

    all: set[Watcher] = set()

    def __init__(self, ws: WebSocket, name: str) -> None:
        self.ws, self.name = ws, name
        self.drawn = asyncio.Event()
        self.pointed = asyncio.Event()
        self.spot = (0.0, 0.0)
        self.url = ""  # from the stream, if that is newer than the last look
        self.sent: dict[str, Any] = {}

    async def tell(self, kind: str, **fields: Any) -> None:
        """Send a message unless it says the same as the last of its kind."""
        if self.sent.get(kind) != fields:
            self.sent[kind] = fields
            await self.ws.send_json({"type": kind, **fields})

    async def tell_page(self) -> None:
        s = sessions.get(self.name)
        if s is None:
            return
        url = self.url or s.url
        await self.tell("page", url=url[:2000], title=s.title[:300] if url == s.url else "")

    async def listen(self) -> None:
        """Until the viewer leaves.  Nothing but ``ack`` is understood."""
        with contextlib.suppress(WebSocketDisconnect):
            while True:
                with contextlib.suppress(ValueError, AttributeError, KeyError):
                    if json.loads(await self.ws.receive_text()).get("type") == "ack":
                        self.drawn.set()

    async def point(self) -> None:
        """Show where the agent acts.  Its own task, so nobody waits for a viewer."""
        while True:
            await self.pointed.wait()
            self.pointed.clear()
            x, y = self.spot
            await self.ws.send_json({"type": "pointer", "x": x, "y": y})

    async def show(self) -> None:
        while True:
            s = sessions.get(self.name)
            if s is None or not s.url:
                self.sent.pop("page", None)
                await self.tell("closed")
                await asyncio.sleep(0.5)
                continue
            self.sent.pop("closed", None)
            self.url = ""
            await self.tell_page()
            with contextlib.suppress(OSError, TimeoutError, WebSocketException):
                await self.follow(stream_port(s))
            await asyncio.sleep(0.5)

    async def follow(self, port: int) -> None:
        """Pass on one browser's stream until it ends.

        Only pictures and the address.  The stream also repeats every command,
        typed text included; that stays here.
        """
        address = f"ws://127.0.0.1:{port}/?pacing=ack&maxFps={MAX_FPS}"
        async with connect(address, max_size=MAX_FRAME * 2, proxy=None) as stream:
            while True:
                try:
                    raw = await asyncio.wait_for(stream.recv(), 1)
                except TimeoutError:
                    await self.tell_page()  # the title comes from the next look
                    continue
                message = json.loads(raw)
                kind = message.get("type") if isinstance(message, dict) else None
                if kind == "frame":
                    await self.tell_page()  # never a picture under an old address
                    await self.frame(message)
                    await stream.send(json.dumps({"type": "ack", "seq": message.get("seq")}))
                elif kind == "url":
                    self.url = str(message.get("url") or "")
                    await self.tell_page()
                elif kind == "tabs":  # all there is when a click opens a new tab
                    for tab in message.get("tabs") or []:
                        if tab.get("active") is True:
                            self.url = str(tab.get("url") or "")
                    await self.tell_page()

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


async def point_at(s: Session, ref: str) -> None:
    """Tell the viewers which element the agent is about to use."""
    watchers = [w for w in Watcher.all if w.name == s.name]
    if not watchers:
        return
    with contextlib.suppress(BrowserError):
        await run(s.name, "scrollintoview", f"@{ref}")
        box = await run(s.name, "get", "box", f"@{ref}")
        for w in watchers:
            w.spot = (
                number(box.get("x")) + number(box.get("width")) / 2,
                number(box.get("y")) + number(box.get("height")) / 2,
            )
            w.pointed.set()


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
        tasks = [asyncio.create_task(t()) for t in (watcher.listen, watcher.show, watcher.point)]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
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
            if not s.lock.locked() and time.monotonic() - s.used > IDLE_SECONDS:
                await close(s)


@contextlib.asynccontextmanager
async def lifespan(_app: Starlette) -> AsyncIterator[None]:
    task = asyncio.create_task(reap())
    try:
        yield
    finally:
        task.cancel()


async def health(_request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "sessions": len(sessions)})


app = Starlette(
    routes=[
        Route("/health", health),
        Route("/v1/{session}/{action}", handle, methods=["POST"]),
        WebSocketRoute("/v1/{session}/watch", watch),
    ],
    lifespan=lifespan,
)

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000, log_level="warning")
