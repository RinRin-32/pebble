"""The live view of a chat's browser: container, node, console and page."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import shutil
import signal
import struct
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import WebSocketRoute
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from websockets.exceptions import ConnectionClosed

from pebble import server as node_mod
from pebble.core import browser_view
from pebble.core.auth import AUTH_COOKIE_CONSOLE, JWT_AUD_CONSOLE, JWT_AUD_SERVER, create_jwt
from tests.test_browser_container import BUY, _Fake, _open, server

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

SHARED = Path(__file__).resolve().parent.parent / "pebble/shared_static"


def jpeg(width: int, height: int) -> bytes:
    size = struct.pack(">HH", height, width)
    return (
        b"\xff\xd8\xff\xe0\x00\x04hi\xff\xff\xc0\x00\x0b\x08" + size + b"\x01\x01\x11\x00\xff\xd9"
    )


def _with_markers(picture: bytes) -> bytes:
    """With markers that have no length in front."""
    return picture[:2] + b"\xff\x01\xff\xd0\xff\xd7" + picture[2:]


JPEG = jpeg(1280, 633)
SECRET = "test-secret-key-at-least-32-characters-long"


def serve_ws(handler: Callable[[Any], Any]) -> tuple[int, Callable[[], None]]:
    """Run a WebSocket server on a real port in a thread."""
    from websockets.asyncio.server import serve

    ready = threading.Event()
    box: dict[str, Any] = {}

    async def run() -> None:
        box["loop"], box["stop"] = asyncio.get_running_loop(), asyncio.Event()
        server = await serve(handler, "127.0.0.1", 0, close_timeout=0.5)
        box["port"] = next(iter(server.sockets)).getsockname()[1]
        ready.set()
        await box["stop"].wait()
        # Not waiting for connections: asyncio.run cancels what is left of them.
        server.server.close()

    thread = threading.Thread(target=lambda: asyncio.run(run()), daemon=True)
    thread.start()
    assert ready.wait(5)

    def close() -> None:
        box["loop"].call_soon_threadsafe(box["stop"].set)
        thread.join(5)

    return box["port"], close


def _tabs(*urls: str) -> dict[str, Any]:
    """The stream's tab list; the last one is in front."""
    return {
        "type": "tabs",
        "tabs": [
            {"url": u, "active": u == urls[-1], "title": "x", "tabId": f"t{i}"}
            for i, u in enumerate(urls, 1)
        ],
    }


# -- container ----------------------------------------------------------------


@pytest.fixture
def box(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """The container's server over a fake agent-browser and a fake stream."""
    seen: dict[str, Any] = {"acks": [], "input": [], "connections": 0, "asked": 0}

    async def stream(sock: Any) -> None:
        seen["connections"] += 1
        seen["path"] = sock.request.path

        async def frame(seq: int, data: bytes = JPEG) -> None:
            meta = {"deviceWidth": 1280, "deviceHeight": 633}
            text = base64.b64encode(data).decode()
            await sock.send(
                json.dumps({"type": "frame", "seq": seq, "data": text, "metadata": meta})
            )

        # Like the real one, it begins with what it last knew.
        old = _tabs("https://old.example/")
        await sock.send(json.dumps({**old, "timestamp": time.time() * 1000 - 5000}))
        for _ in range(500):
            if seen["asked"]:
                break
            await asyncio.sleep(0.01)
        for message in seen.get("events", []):
            await sock.send(json.dumps({**message, "timestamp": time.time() * 1000 + 1}))
        await sock.send(json.dumps({"type": "command", "params": {"value": "hunter2"}}))
        await sock.send(json.dumps({"type": "console", "text": "hunter2"}))
        await frame(1, seen.get("bad", b"<html>not a picture</html>"))
        await frame(2)
        try:
            async for raw in sock:
                message = json.loads(raw)
                if message.get("text") == "tabs":  # a test wants the tab list
                    tabs = seen["tabs"]
                    await sock.send(json.dumps({**tabs, "timestamp": time.time() * 1000 + 1}))
                    continue
                if message["type"] != "ack":
                    seen["input"].append(message)
                    continue
                seen["acks"].append(message["seq"])
                if message["seq"] == 2:
                    await frame(3)
        except ConnectionClosed:
            pass
        finally:
            seen["closed"] = True

    port, close = serve_ws(stream)
    fake = _Fake()

    async def run(session: str, *args: str) -> dict[str, Any]:
        # Not `connections`: the question can come before the stream's side has begun.
        if args == ("get", "url") and server.Watcher.all:
            seen["asked"] += 1
        if args[:2] == ("get", "box"):
            return {"x": 100, "y": 50, "width": 40, "height": 20}
        return await fake.run(session, *args)

    monkeypatch.setattr(server, "run", run)
    monkeypatch.setattr(server, "unsandboxed", lambda: False)
    monkeypatch.setattr(server, "stream_port", lambda s: port)
    monkeypatch.setattr(server, "_slots", asyncio.Lock())
    monkeypatch.setattr(server, "TOKEN", "t0ken")
    server.sessions.clear()
    server.Watcher.all.clear()
    with TestClient(server.app, headers={"Authorization": "Bearer t0ken"}) as client:
        yield SimpleNamespace(client=client, seen=seen, fake=fake)
    close()


FREE = {"type": "held", "on": False, "ready": False, "private": False}


def test_a_viewer_gets_pictures_and_nothing_else(box: Any) -> None:
    _open(box.client)
    with box.client.websocket_connect("/v1/one/watch") as sock:
        assert sock.receive_json() == FREE
        assert sock.receive_json() == {"type": "page", "url": "https://a.example/", "title": "A"}
        # The command with the typed text, the console and the non-picture are gone.
        assert sock.receive_json() == {"type": "size", "width": 1280.0, "height": 633.0}
        assert sock.receive_bytes() == JPEG
        time.sleep(0.2)
        assert box.seen["acks"] == [1]  # nothing more until this one is drawn
        sock.send_text('{"type":"ack"}')
        assert sock.receive_bytes() == JPEG
        assert box.seen["acks"] == [1, 2]
    assert "pacing=ack" in box.seen["path"]


def test_nothing_is_streamed_while_nobody_looks(box: Any) -> None:
    _open(box.client)
    assert box.seen["connections"] == 0
    with box.client.websocket_connect("/v1/one/watch") as sock:
        for _ in ("held", "page", "size"):
            sock.receive_json()
        sock.receive_bytes()
    for _ in range(50):
        if box.seen.get("closed"):
            break
        time.sleep(0.05)
    assert box.seen["closed"] and not server.Watcher.all


def test_the_viewer_sees_where_the_agent_acts(box: Any) -> None:
    _open(box.client)
    with box.client.websocket_connect("/v1/one/watch") as sock:
        for _ in ("held", "page", "size"):
            sock.receive_json()
        sock.receive_bytes()
        # The viewer never drew that picture, and the agent does not wait for it.
        assert box.client.post("/v1/one/click", json=BUY).status_code == 200
        assert sock.receive_json() == {"type": "pointer", "x": 120.0, "y": 60.0}


def test_watching_says_closed_and_opens_nothing(box: Any) -> None:
    with box.client.websocket_connect("/v1/one/watch") as sock:
        assert sock.receive_json() == {"type": "closed"}
        assert not server.sessions
        _open(box.client)
        assert sock.receive_json() == FREE
        assert sock.receive_json()["type"] == "page"


def test_another_chat_sees_nothing(box: Any) -> None:
    _open(box.client)
    with box.client.websocket_connect("/v1/two/watch") as sock:
        assert sock.receive_json() == {"type": "closed"}
    assert box.seen["connections"] == 0


@pytest.mark.parametrize(
    "event",
    [
        {"type": "url", "url": "https://b.example/"},
        _tabs("https://a.example/", "https://b.example/"),
    ],
)
def test_a_picture_never_comes_under_an_old_address(box: Any, event: dict[str, Any]) -> None:
    box.seen["events"] = [event]
    _open(box.client)
    with box.client.websocket_connect("/v1/one/watch") as sock:
        assert sock.receive_json() == FREE
        assert sock.receive_json()["url"] == "https://a.example/"
        # The old page's title does not stay beside the new address either.
        assert _until(sock, "page") == {"type": "page", "url": "https://b.example/", "title": ""}
        assert sock.receive_json()["type"] == "size"
        assert sock.receive_bytes() == JPEG


def test_a_page_that_moved_while_nobody_watched(box: Any) -> None:
    _open(box.client)
    box.fake.url = "https://b.example/"  # by itself
    with box.client.websocket_connect("/v1/one/watch") as sock:
        assert sock.receive_json() == FREE
        assert sock.receive_json() == {"type": "page", "url": "https://b.example/", "title": ""}
        assert sock.receive_json()["type"] == "size"
        assert sock.receive_bytes() == JPEG  # and not back to the stream's old address


def test_no_address_without_an_answer(box: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _open(box.client)
    run = server.run

    async def fail(session: str, *args: str) -> dict[str, Any]:
        if args == ("get", "url") and box.seen["asked"] < 2:
            box.seen["asked"] += 1
            raise server.BrowserError("no")
        return dict(await run(session, *args))

    monkeypatch.setattr(server, "run", fail)
    with box.client.websocket_connect("/v1/one/watch") as sock:
        assert sock.receive_json() == FREE
        assert sock.receive_json()["url"] == "https://a.example/"
    assert box.seen["asked"] == 3  # it tried again


def test_a_newer_look_wins_over_the_stream(box: Any) -> None:
    box.seen["events"] = [{"type": "url", "url": "https://b.example/"}]
    _open(box.client)
    with box.client.websocket_connect("/v1/one/watch") as sock:
        assert sock.receive_json() == FREE
        for _ in range(3):
            sock.receive_json()
        sock.receive_bytes()
        box.fake.url = "https://c.example/"
        assert box.client.post("/v1/one/look", json={}).status_code == 200
        sock.send_text('{"type":"ack"}')
        assert sock.receive_json() == {"type": "page", "url": "https://c.example/", "title": "A"}
        assert sock.receive_bytes() == JPEG


def test_what_the_stream_says_during_a_look_is_newer(
    box: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _open(box.client)
    watcher = SimpleNamespace(name="one", url="")
    monkeypatch.setattr(server.Watcher, "all", {_Hashable(watcher)})
    run = server.run

    async def slow(session: str, *args: str) -> dict[str, Any]:
        if args == ("get", "url"):
            watcher.url = "https://b.example/"
        return dict(await run(session, *args))

    monkeypatch.setattr(server, "run", slow)
    box.client.post("/v1/one/look", json={})
    assert watcher.url == "https://b.example/"


def test_a_new_page_has_no_title_until_it_is_known(
    box: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _open(box.client)
    run, seen = server.run, []

    async def note(session: str, *args: str) -> dict[str, Any]:
        if args == ("get", "title"):
            seen.append((server.sessions["one"].url, server.sessions["one"].title))
        return dict(await run(session, *args))

    monkeypatch.setattr(server, "run", note)
    box.fake.url = "https://b.example/"
    box.client.post("/v1/one/look", json={})
    assert seen == [("https://b.example/", "")]


class _Hashable:
    """A stand-in that can be in a set and passes everything on."""

    def __init__(self, inner: Any) -> None:
        self.__dict__ = inner.__dict__


def test_an_oversized_picture_stays_in_the_container(
    box: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server, "MAX_FRAME", 1000)
    box.seen["bad"] = JPEG + b"x" * 1000
    _open(box.client)
    with box.client.websocket_connect("/v1/one/watch") as sock:
        assert sock.receive_json() == FREE
        assert sock.receive_json()["type"] == "page"
        assert sock.receive_json()["type"] == "size"
        assert sock.receive_bytes() == JPEG  # the second one


@pytest.mark.parametrize("name", ["a.b", "x" * 65, "%2e%2e"])
def test_bad_names_are_refused(box: Any, name: str) -> None:
    with (
        pytest.raises(WebSocketDisconnect),
        box.client.websocket_connect(f"/v1/{name}/watch"),
    ):
        pass


def _refused(box: Any, name: str) -> bool:
    try:
        with box.client.websocket_connect(f"/v1/{name}/watch"):
            return False
    except WebSocketDisconnect:
        return True


def test_viewers_of_closed_browsers_block_nobody(box: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "MAX_WATCHERS", 1)
    watch = box.client.websocket_connect
    with watch("/v1/idle1/watch"), watch("/v1/idle2/watch"):
        _open(box.client)
        with watch("/v1/one/watch") as sock:
            sock.receive_json()
            assert _refused(box, "one")  # the total


def test_viewers_of_one_browser_are_limited(box: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "MAX_WATCHERS_PER_SESSION", 1)
    with box.client.websocket_connect("/v1/one/watch"):
        assert _refused(box, "one") and not _refused(box, "two")
    # One person alone cannot fill a browser they share.
    assert browser_view.MAX_PER_USER < 16


# -- taking over --------------------------------------------------------------


@pytest.fixture
def held(box: Any) -> Iterator[Any]:
    """The box with a page open and a person using it."""
    _open(box.client)
    with box.client.websocket_connect("/v1/one/watch") as sock:
        for _ in ("held", "page", "size"):
            sock.receive_json()
        sock.receive_bytes()
        sock.send_json({"type": "take"})
        while not _until(sock, "held")["ready"]:
            pass
        box.sock = sock
        yield box


@contextlib.contextmanager
def _within(seconds: float) -> Iterator[None]:
    """Fail instead of waiting for ever for a message."""

    def late(*_: Any) -> None:
        raise AssertionError(f"nothing came within {seconds} seconds")

    before = signal.signal(signal.SIGALRM, late)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)


def _until(sock: Any, kind: str) -> dict[str, Any]:
    """The next message of this kind."""
    with _within(10):
        while True:
            message = sock.receive()
            if message.get("text"):
                found = json.loads(message["text"])
                if found["type"] == kind:
                    return dict(found)


def _wait(done: Callable[[], Any]) -> None:
    for _ in range(100):
        if done():
            return
        time.sleep(0.02)
    raise AssertionError("it never happened")


def test_the_agent_waits_while_a_person_uses_the_browser(
    held: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server, "HOLD_WAIT", 0.05)
    held.fake.log.clear()
    for action, body in {"look": {}, "state": {}, "close": {}, "click": BUY}.items():
        reply = held.client.post(f"/v1/one/{action}", json=body)
        assert reply.status_code == 423 and "person is using the browser" in reply.json()["error"]
    assert _open(held.client).status_code == 423
    monkeypatch.setattr(server, "YIELD_SECONDS", 0)
    assert _open(held.client, "two").status_code == 409  # nor does another chat get it
    assert not held.fake.log


def test_handing_back_lets_a_waiting_call_go_on(held: Any) -> None:
    replies: list[Any] = []
    call = threading.Thread(
        target=lambda: replies.append(held.client.post("/v1/one/look", json={}))
    )
    call.start()
    time.sleep(0.1)
    assert not replies
    held.sock.send_json({"type": "release"})
    call.join(5)
    assert replies[0].status_code == 200


ENTER = {"url": "https://a.example/", "value": "Enter"}


@pytest.mark.parametrize(("action", "body"), [("click", BUY), ("press", ENTER)])
def test_what_was_approved_before_a_person_was_there_is_void(
    held: Any, action: str, body: dict[str, Any]
) -> None:
    def act(**more: Any) -> int:
        return int(held.client.post(f"/v1/one/{action}", json={**body, **more}).status_code)

    # One that waits for the hand-back, and one that comes after it.
    waiting: list[int] = []
    call = threading.Thread(target=lambda: waiting.append(act()))
    call.start()
    time.sleep(0.1)
    held.fake.log.clear()
    held.sock.send_json({"type": "release"})
    call.join(5)
    assert _until(held.sock, "held") == FREE
    turn = held.client.post("/v1/one/state", json={}).json()["turn"]
    assert [*waiting, act(), act(turn=turn)] == [409, 409, 409]
    held.client.post("/v1/one/look", json={})
    # A look does not revive the old approval, only a new one counts.
    assert act() == 409
    assert not any(entry[1] == action for entry in held.fake.log)
    assert act(turn=turn) == 200


def test_input_reaches_the_page_only_while_held(held: Any) -> None:
    click = {"type": "mouse", "event": "down", "x": 5, "y": 6, "button": "left", "clicks": 1}
    held.sock.send_json(click)
    _wait(lambda: any(m["type"] == "input_mouse" for m in held.seen["input"]))
    held.sock.send_json({"type": "release"})
    assert _until(held.sock, "held") == FREE
    held.seen["input"].clear()
    held.sock.send_json(click)
    held.sock.send_json({"type": "take"})
    assert _until(held.sock, "held")["on"]
    assert not any(m["type"] == "input_mouse" for m in held.seen["input"])


def test_a_person_who_left_does_not_keep_the_browser(
    held: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = server.sessions["one"]
    monkeypatch.setattr(server, "HOLD_SECONDS", 0)
    real = asyncio.sleep
    monkeypatch.setattr(server.asyncio, "sleep", lambda t: real(min(t, 0.02)))

    async def once() -> None:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(server.reap(), 0.2)

    held.client.portal.call(once)
    assert not s.held and "one" in server.sessions


def test_what_a_person_typed_is_not_shown_to_the_agent(held: Any) -> None:
    for text in ("hunter", "3"):
        held.sock.send_json({"type": "text", "text": text})
    held.sock.send_json({"type": "key", "event": "down", "key": "Backspace", "code": "Backspace"})
    held.sock.send_json({"type": "text", "text": "2 x"})
    held.sock.send_json({"type": "release"})
    assert _until(held.sock, "held") == FREE

    real = held.fake.run

    async def run(session: str, *args: str) -> dict[str, Any]:
        if args[0] == "snapshot":
            return {
                "snapshot": '- textbox "Name" [ref=e1]: hunter2 x\nsecond line\n- button "Go" [ref=e2]',
                "refs": {"e2": {"role": "button", "name": "Search Hunter2 X"}},
            }
        if args[:2] == ("get", "text"):
            return {"text": "Results for hunter2 x"}
        if args[:2] == ("get", "url"):
            return {"url": "https://a.example/?q=hunter2+x&r=hunter2%20x"}
        return await real(session, *args)

    server.run = run
    page = held.client.post("/v1/one/look", json={}).json()
    state = held.client.post("/v1/one/state", json={}).json()
    assert "hunter2" not in json.dumps([page, state]).lower()
    assert "second line" not in page["elements"] and 'button "Go"' in page["elements"]
    # The page is still recognised by the address the agent was shown.
    body = {"url": state["url"], "ref": "e2", "expect": state["refs"]["e2"], "turn": state["turn"]}
    assert held.client.post("/v1/one/click", json=body).status_code == 200


def test_typing_while_the_view_connects_is_not_lost(held: Any) -> None:
    def typed() -> list[str]:
        return [m["text"] for m in held.seen["input"] if m["type"] == "input_keyboard"]

    held.seen["asked"] = 0  # the stream of the next view is slow to begin
    with held.client.websocket_connect("/v1/one/watch") as sock:
        assert sock.receive_json()["ready"] is True
        sock.send_json({"type": "text", "text": "é"})
        sock.send_json({"type": "text", "text": "ü"})
        _wait(lambda: len(typed()) == 2)
    assert typed() == ["é", "ü"]


def test_what_was_typed_just_before_the_hand_back_arrives(
    held: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = server.Watcher.use

    async def slow(*args: Any) -> None:
        await asyncio.sleep(0.1)
        await real(*args)

    monkeypatch.setattr(server.Watcher, "use", slow)
    began = time.monotonic()
    for text in "xy":
        held.sock.send_json({"type": "text", "text": text})
    held.sock.send_json({"type": "release"})
    assert _until(held.sock, "held") == FREE
    assert time.monotonic() - began < server.SETTLE_SECONDS  # and no longer than needed
    _wait(lambda: [m["text"] for m in held.seen["input"] if "text" in m] == ["x", "y"])


def test_a_dead_page_does_not_hold_up_the_hand_back(held: Any) -> None:
    for watcher in server.Watcher.all:
        watcher.linked.clear()
    for _ in range(5):
        held.sock.send_json({"type": "text", "text": "x"})
    held.sock.send_json({"type": "release"})
    with _within(4):  # not 5 seconds for each
        assert _until(held.sock, "held") == FREE


def test_a_slow_viewer_knows_who_uses_the_browser_before_a_picture(
    held: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Nothing reaches this viewer's queue, as if it were full.
    monkeypatch.setattr(server, "tell_viewers", lambda *a, **k: None)
    held.sock.send_json({"type": "release"})
    held.sock.send_text('{"type":"ack"}')
    assert _until(held.sock, "held") == FREE
    # Again, as the node kept them from others.
    assert held.sock.receive_json()["type"] == "page"


def _windows(front: str, *ids: str) -> dict[str, Any]:
    tabs = [{"url": f"https://{i}.example/", "tabId": i, "active": i == front} for i in ids]
    return {"type": "tabs", "tabs": tabs}


def test_a_sign_in_window_comes_to_the_front(held: Any) -> None:
    def tabs(front: str, *ids: str) -> None:
        held.seen["tabs"] = _windows(front, *ids)
        watcher = next(iter(server.Watcher.all))
        held.client.portal.call(watcher.stream.send, '{"text":"tabs"}')

    def switched() -> list[str]:
        return [entry[2] for entry in held.fake.log if entry[1] == "tab"]

    held.sock.send_text('{"type":"ack"}')
    while "bytes" not in held.sock.receive():
        pass
    held.sock.send_text('{"type":"ack"}')  # all pictures are drawn
    tabs("t1", "t1", "t2")
    assert _until(held.sock, "windows") == {"type": "windows", "count": 2}
    assert switched() == ["t2"]
    tabs("t2", "t1", "t2")
    while _until(held.sock, "page")["url"] != "https://t2.example/":
        pass
    held.sock.send_json({"type": "window"})
    _wait(lambda: switched() == ["t2", "t1"])
    tabs("t1", "t1")  # it closed
    assert _until(held.sock, "windows")["count"] == 1
    held.sock.send_json({"type": "release"})
    assert _until(held.sock, "held") == FREE
    tabs("t1", "t1", "t3")  # not while the agent has it: agent-browser decides
    assert _until(held.sock, "windows")["count"] == 2
    held.sock.send_json({"type": "window"})
    held.sock.send_json({"type": "take"})
    assert _until(held.sock, "held")["on"] and switched() == ["t2", "t1"]


def test_the_browser_is_asked_for_windows_only_while_held(
    held: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = asyncio.sleep
    monkeypatch.setattr(server.asyncio, "sleep", lambda t: real(min(t, 0.01)))

    async def once() -> None:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(server.ask_for_windows(), 0.1)

    held.fake.log.clear()
    held.client.portal.call(once)
    assert ("one", "get", "url") in held.fake.log
    s = server.sessions["one"]
    s.held = False
    held.fake.log.clear()
    held.client.portal.call(once)
    assert not held.fake.log


def test_taking_over_needs_a_token(box: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "TOKEN", "")
    _open(box.client)
    with box.client.websocket_connect("/v1/one/watch") as sock:
        sock.send_json({"type": "take"})
        assert _until(sock, "refused") == {"type": "refused"}
    assert not server.sessions["one"].held


@pytest.mark.parametrize("given", ["", "Bearer", "Bearer wrong", "t0ken"])
def test_only_who_has_the_token_gets_in(box: Any, given: str) -> None:
    _open(box.client)
    box.fake.log.clear()
    headers = {"Authorization": given}
    for action in ("open", "look", "state", "click", "close"):
        reply = box.client.post(f"/v1/one/{action}", json=BUY, headers=headers)
        assert reply.status_code == 401 and "PEBBLE_BROWSER_TOKEN" in reply.json()["error"]
    with (
        pytest.raises(WebSocketDisconnect),
        box.client.websocket_connect("/v1/one/watch", headers=headers),
    ):
        pass
    assert not box.fake.log
    assert box.client.get("/health", headers=headers).status_code == 200


def test_the_token_is_not_handed_on(monkeypatch: pytest.MonkeyPatch) -> None:
    from pebble.core.env import command_env
    from tests.test_browser_container import _load

    monkeypatch.setenv("PEBBLE_BROWSER_TOKEN", " s3cret ")
    assert "PEBBLE_BROWSER_TOKEN" not in command_env()
    fresh = _load("server")
    assert fresh.TOKEN == "s3cret" and "PEBBLE_BROWSER_TOKEN" not in os.environ


def test_the_token_is_set_up_with_the_installation(tmp_path: Path) -> None:
    import yaml

    root = SHARED.parent.parent
    services = yaml.safe_load((root / "compose.yaml").read_text(encoding="utf-8"))["services"]
    # The console asks for the saved logins itself.
    need = ("node-1", "console", "browser")
    tokens = [services[n]["environment"]["PEBBLE_BROWSER_TOKEN"] for n in need]
    assert tokens == ["${PEBBLE_BROWSER_TOKEN:-}"] * 3
    script = (root / "run.sh").read_text(encoding="utf-8").replace('\nmain "$@"', "")
    ports = "pick_caddy_port() { echo 1; }; pick_pg_port() { echo 2; }"
    subprocess.run(
        ["bash", "-c", f"{script}\n{ports}\nINSTALL_DIR={tmp_path}\nprepare_env"],
        check=True, capture_output=True, timeout=30,
    )  # fmt: skip
    lines = (tmp_path / ".env").read_text().splitlines()
    env = dict(line.split("=", 1) for line in lines if "=" in line and line[0] != "#")
    assert len(env["PEBBLE_BROWSER_TOKEN"]) == 64
    assert env["PEBBLE_BROWSER_TOKEN"] != env["PEBBLE_JWT_SECRET"]


def test_fields_keep_their_text_when_no_person_typed() -> None:
    text = '- textbox "Name" [ref=e1]: from the agent'
    assert server.Typed().hide_fields(text) == text


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ({"type": "mouse", "event": "wheel", "x": 1, "y": 2, "dy": 30}, [("mouseWheel", None)]),
        ({"type": "key", "event": "down", "key": "Enter"}, [("keyDown", "\r")]),
        ({"type": "key", "event": "down", "key": "a", "mods": 2}, [("keyDown", None)]),
        ({"type": "text", "text": "é日"}, [("char", "é"), ("char", "日")]),
        ({"type": "text", "text": "a"}, [("keyDown", "a"), ("keyUp", None)]),
        ({"type": "text", "text": "\x00\x1b"}, []),
        ({"type": "text", "text": ["a"]}, []),
        ({"type": "key", "event": "down", "key": "<script>"}, []),
        ({"type": "mouse", "event": "move", "button": "left"}, [("mouseMoved", None)]),
        ({"type": "mouse", "event": "explode"}, []),
        ({"type": "screencast_start"}, []),
    ],
)
def test_only_known_input_is_translated(message: Any, expected: Any) -> None:
    events = server.to_input(message)
    assert [(e["eventType"], e.get("text")) for e in events] == expected


def test_a_move_says_which_button_is_down() -> None:
    def move(**more: Any) -> tuple[Any, Any]:
        event = server.to_input({"type": "mouse", "event": "move", **more})[0]
        return event.get("button"), event.get("buttons")

    assert [move(), move(button="left"), move(button="right"), move(button="x")] == [
        (None, None), ("left", 1), ("right", 2), (None, None),
    ]  # fmt: skip


# -- node ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (JPEG, JPEG),
        (b"<svg onload=x>", None),
        (b"\xff\xd8\xff\xe0picture", None),
        (jpeg(4096, 4096), jpeg(4096, 4096)),
        (jpeg(4097, 10), None),
        (_with_markers(jpeg(9, 9)), _with_markers(jpeg(9, 9))),
        (_with_markers(jpeg(4097, 10)), None),
        (jpeg(10, 65535), None),
        (jpeg(0, 10), None),
        ("not json", None),
        ("[1]", None),
        ('{"type":"command","params":{"value":"hunter2"}}', None),
        ('{"type":"closed","extra":1}', {"type": "closed"}),
        ('{"type":"windows","count":2}', {"type": "windows", "count": 2}),
        ('{"type":"offer","sites":["a.example"],"x":1}', {"type": "offer", "sites": ["a.example"]}),
        ('{"type":"offer","sites":"a"}', {"type": "offer", "sites": []}),
        ('{"type":"pointer","x":1,"y":"2"}', {"type": "pointer", "x": 1.0, "y": 0.0}),
        ('{"type":"size","width":1e9,"height":5}', {"type": "size", "width": 0.0, "height": 5.0}),
        ('{"type":"page","url":"u","html":"x"}', {"type": "page", "url": "u", "title": ""}),
    ],
)
def test_the_node_passes_on_only_what_it_knows(raw: Any, expected: Any) -> None:
    assert browser_view.clean(raw) == expected


def _bearer(
    aud: str = JWT_AUD_SERVER,
    source: str = "test",
    scopes: tuple[str, ...] = ("read", "write", "approve"),
) -> str:
    return create_jwt("u1", frozenset(scopes), source, SECRET, audience=aud)


NOBODY = json.dumps({"type": "held", "on": False, "ready": False})


@pytest.fixture
def container() -> Iterator[Any]:
    seen: dict[str, Any] = {"got": [], "first": [NOBODY, JPEG], "reply": '{"type":"closed"}'}

    async def handler(sock: Any) -> None:
        seen["path"] = sock.request.path
        seen["headers"] = sock.request.headers
        await sock.send('{"type":"command","params":{"value":"hunter2"}}')
        for message in seen["first"]:
            await sock.send(message)
        async for data in sock:
            seen["got"].append(data)
            await sock.send(seen["reply"])

    port, close = serve_ws(handler)
    seen["url"] = f"http://127.0.0.1:{port}"
    yield seen
    close()


@pytest.fixture
def node(container: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    state = SimpleNamespace(allowed=True, url=container["url"])
    monkeypatch.setattr(
        node_mod,
        "_require_ws_access",
        lambda *a, **k: ("u1", None) if state.allowed else ("", JSONResponse({"error": "no"}, 403)),
    )
    monkeypatch.setattr("pebble.core.browser.get_browser_url", lambda: state.url)
    chat = SimpleNamespace(user_id="somebody else")
    state.chat = chat
    app = Starlette(
        routes=[WebSocketRoute("/v1/api/workstreams/{ws_id}/browser", node_mod.browser_view_socket)]
    )
    app.state.jwt_secret = SECRET
    app.state.workstreams = SimpleNamespace(get=lambda ws_id: chat)
    state.http = TestClient(app)
    return state


PATH = "/v1/api/workstreams/ws-A/browser"


def _auth(**extra: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {_bearer()}", **extra}


def test_a_viewer_can_only_watch(node: Any, container: Any) -> None:
    with node.http.websocket_connect(PATH, headers=_auth()) as sock:
        assert sock.receive_json() == FREE
        assert sock.receive_bytes() == JPEG
        for kind in ("take", "window", "mouse", "text", "keep", "input_mouse", "config"):
            sock.send_json({"type": kind})
        sock.send_text("x" * 20_000)
        sock.send_text('{"type":"ack","more":1}')
        assert sock.receive_json() == {"type": "closed"}
    assert container["got"] == ['{"type":"ack"}']
    assert container["path"] == "/v1/ws-A/watch"
    assert "Authorization" not in container["headers"]


def test_the_node_shows_its_token(
    node: Any, container: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PEBBLE_BROWSER_TOKEN", "t0ken")
    with node.http.websocket_connect(PATH, headers=_auth()) as sock:
        sock.receive_json()
    assert container["headers"]["Authorization"] == "Bearer t0ken"


@pytest.mark.parametrize(
    ("source", "scopes"),
    [
        ("coordinator", ("read", "write", "approve")),
        ("test", ("read", "write", "approve", "service")),
        ("test", ("read", "write")),
    ],
    ids=["a coordinator", "a service", "a token that may not approve"],
)
def test_only_the_owner_in_person_can_take_over(
    node: Any, container: Any, source: str, scopes: tuple[str, ...]
) -> None:
    node.chat.user_id = "u1"
    headers = {"Authorization": f"Bearer {_bearer(source=source, scopes=scopes)}"}
    with node.http.websocket_connect(PATH, headers=headers) as sock:
        assert sock.receive_json() == FREE  # no "owner" before it
        assert sock.receive_bytes() == JPEG
        sock.send_json({"type": "take"})
        sock.send_json({"type": "ack"})
        assert sock.receive_json() == {"type": "closed"}
    assert container["got"] == ['{"type":"ack"}']


def test_no_picture_until_it_is_known_who_uses_the_browser(node: Any, container: Any) -> None:
    container["first"] = [JPEG, NOBODY]
    with node.http.websocket_connect(PATH, headers=_auth()) as sock:
        assert sock.receive_json() == FREE
        assert sock.receive_json() == {"type": "closed"}  # the skipped one was answered


def test_the_owner_can_take_over(node: Any, container: Any) -> None:
    node.chat.user_id = "u1"
    with node.http.websocket_connect(PATH, headers=_auth()) as sock:
        assert sock.receive_json() == {"type": "owner"}
        assert sock.receive_json() == FREE
        assert sock.receive_bytes() == JPEG
        sock.send_json({"type": "take"})
        assert sock.receive_json() == {"type": "closed"}
        sock.send_json({"type": "screencast_start"})
        sock.send_json({"type": "window"})
        assert sock.receive_json() == {"type": "closed"}
    assert container["got"] == ['{"type": "take"}', '{"type": "window"}']


def test_nobody_owns_a_chat_without_an_owner(node: Any) -> None:
    node.chat.user_id = ""
    with node.http.websocket_connect(PATH, headers=_auth()) as sock:
        assert sock.receive_json() == FREE  # no "owner" before it


@pytest.mark.parametrize("why", ['"on":true,"ready":true', '"on":false,"private":true'])
def test_others_do_not_see_what_is_the_owners(node: Any, container: Any, why: str) -> None:
    page = '{"type":"page","url":"https://bank.example/","title":"Bank"}'
    pointer = '{"type":"pointer","x":1,"y":1}'
    held = f'{{"type":"held",{why}}}'
    offer = '{"type":"offer","sites":["bank.example"]}'
    container["first"] = [held, page, JPEG, pointer, offer, json.dumps(FREE), offer]
    with node.http.websocket_connect(PATH, headers=_auth()) as sock:
        assert sock.receive_json()["type"] == "held"
        assert sock.receive_json() == FREE
        # The skipped frame was answered, so new ones follow.
        assert sock.receive_json() == {"type": "closed"}
    assert container["got"] == ['{"type":"ack"}']


def test_input_is_not_logged_even_at_debug_level() -> None:
    import logging

    from pebble.core import log

    log.configure_logging(level="DEBUG")
    assert not logging.getLogger("websockets.client").isEnabledFor(logging.DEBUG)


@pytest.mark.parametrize("case", ["anonymous", "cross-site", "no access", "no browser"])
def test_the_node_refuses(node: Any, container: Any, case: str) -> None:
    headers = {} if case == "anonymous" else _auth()
    if case == "cross-site":
        headers["Origin"] = "https://evil.example"
    node.allowed = case != "no access"
    if case == "no browser":
        node.url = ""
    with pytest.raises(WebSocketDisconnect), node.http.websocket_connect(PATH, headers=headers):
        pass
    assert "path" not in container


def test_a_dropped_picture_does_not_stop_the_next(node: Any, container: Any) -> None:
    container["first"] = [NOBODY, jpeg(9999, 9999)]
    with node.http.websocket_connect(PATH, headers=_auth()) as sock:
        assert sock.receive_json() == FREE
        assert sock.receive_json() == {"type": "closed"}  # the container got an answer
    assert container["got"] == ['{"type":"ack"}']


def test_a_huge_message_ends_the_view(
    node: Any, container: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert browser_view.MAX_FRAME_BYTES == 4 * 1024 * 1024
    monkeypatch.setattr(browser_view, "MAX_FRAME_BYTES", 1000)
    container["first"] = [NOBODY, JPEG + b"x" * 1000]
    with node.http.websocket_connect(PATH, headers=_auth()) as sock:
        assert sock.receive_json() == FREE
        with pytest.raises(WebSocketDisconnect):
            sock.receive_bytes()


def test_one_person_has_only_so_many_views(node: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browser_view, "MAX_PER_USER", 1)
    watch = node.http.websocket_connect
    other = create_jwt("u2", frozenset({"read"}), "test", SECRET, audience=JWT_AUD_SERVER)
    with watch(PATH, headers=_auth()) as sock:
        assert sock.receive_json() == FREE
        with watch(PATH, headers=_auth()) as second:
            assert second.receive_json() == {"type": "unavailable"}
        with watch(PATH, headers={"Authorization": f"Bearer {other}"}) as theirs:
            assert theirs.receive_json() == FREE
    for _ in range(100):
        if not browser_view._watching:
            break
        time.sleep(0.02)
    assert not browser_view._watching


def test_a_view_ends_so_access_is_checked_again(
    node: Any, container: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(browser_view, "WATCH_SECONDS", 0.2)
    monkeypatch.setattr(browser_view, "RENEW_SECONDS", 0.5)
    node.chat.user_id = "u1"
    with node.http.websocket_connect(PATH, headers=_auth()) as sock:
        for expected in ({"type": "owner"}, FREE):
            assert sock.receive_json() == expected
        assert sock.receive_bytes() == JPEG
        assert sock.receive_json() == {"type": "renew"}
        sock.send_json({"type": "text", "text": "x"})  # typed meanwhile: not lost
        assert sock.receive_json() == {"type": "closed"}
        with pytest.raises(WebSocketDisconnect):
            sock.receive_json()
    assert container["got"] == ['{"type": "text", "text": "x"}']


def test_another_token_than_the_containers_is_said_in_the_log(
    node: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from websockets.asyncio.server import serve

    async def no(connection: Any, _request: Any) -> Any:
        return connection.respond(403, "")

    said: list[str] = []
    monkeypatch.setattr(browser_view.log, "warning", lambda text, *a: said.append(text))

    async def go() -> None:
        async with serve(lambda _s: None, "127.0.0.1", 0, process_request=no) as refusing:
            port = next(iter(refusing.sockets)).getsockname()[1]
            page = SimpleNamespace(send_json=_nothing, close=_nothing)
            await browser_view._relay(page, f"http://127.0.0.1:{port}", "ws", False)  # type: ignore[arg-type]

    asyncio.run(go())
    assert any("PEBBLE_BROWSER_TOKEN" in text for text in said)


async def _nothing(*_a: Any) -> None:
    pass


def test_a_container_without_a_live_view_is_not_an_error(node: Any) -> None:
    node.url = "http://127.0.0.1:9"
    with node.http.websocket_connect(PATH, headers=_auth()) as sock:
        assert sock.receive_json() == {"type": "unavailable"}


# -- console ------------------------------------------------------------------


def test_the_console_relays_as_the_user(container: Any) -> None:
    from pebble.console.server import proxy_browser_view

    app = Starlette(routes=[WebSocketRoute("/node/{node_id}" + PATH.replace("ws-A", "{ws_id}"), proxy_browser_view)])  # fmt: skip
    app.state.jwt_secret = SECRET
    app.state.collector = SimpleNamespace(
        get_node_detail=lambda node_id: {"server_url": container["url"]}
    )
    console = TestClient(app)
    cookie = {"Cookie": f"{AUTH_COOKIE_CONSOLE}={_bearer(JWT_AUD_CONSOLE)}"}
    with console.websocket_connect("/node/n1" + PATH, headers=cookie) as sock:
        for _ in range(2):
            sock.receive_text()
        assert sock.receive_bytes() == JPEG
    assert container["path"] == PATH and "Cookie" not in container["headers"]
    with pytest.raises(WebSocketDisconnect), console.websocket_connect("/node/n1" + PATH):
        pass


# -- page ---------------------------------------------------------------------


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_marks_land_on_the_picture_or_nowhere(tmp_path: Path) -> None:
    for name in ("browser_view", "browser_input", "redact_credentials", "agent_name"):
        shutil.copy(SHARED / f"{name}.js", tmp_path / f"{name}.js")
    (tmp_path / "package.json").write_text('{"type":"module"}')
    code = f"""
import {{ markAt, addressOf }} from {json.dumps((tmp_path / "browser_view.js").as_uri())};
const size = {{ width: 1280, height: 640 }};
console.log(JSON.stringify([
  markAt({{ x: 640, y: 64 }}, size),
  markAt({{ x: 640, y: 900 }}, size),
  markAt({{ x: 1, y: 1 }}, null),
  ...["https://user:pw@shop.example/cart", "http://shop.example:81/", "about:blank",
    "about:blank#x//bank.example", "data:text/html,//bank.example",
    "blob:https://shop.example/1#bank.example", "blob:null/bank.example", "bank.example", ""].map(addressOf),
]));"""
    out = subprocess.run(
        ["node", "--input-type=module", "-e", code],
        capture_output=True, text=True, timeout=30, check=True,
    ).stdout  # fmt: skip
    assert json.loads(out) == [
        {"left": 50, "top": 10}, None, None, "shop.example", "http://shop.example:81",
        "about:blank", "about:", "data:", "shop.example", "blob:", "(no address)", "(no address)",
    ]  # fmt: skip


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_which_keys_are_sent_and_where_a_click_lands(tmp_path: Path) -> None:
    (tmp_path / "input.mjs").write_text((SHARED / "browser_input.js").read_text(encoding="utf-8"))
    code = f"""
import {{ keyToSend, pagePoint }} from {json.dumps((tmp_path / "input.mjs").as_uri())};
const k = (key, more, mac) => keyToSend({{ key, code: "", ...more }}, mac);
const rect = {{ left: 10, top: 20, width: 400, height: 200 }};
const size = {{ width: 1200, height: 600 }};
console.log(JSON.stringify([
  k("a"), k("Backspace"), k("Shift", {{ shiftKey: true }}),
  k("a", {{ metaKey: true }}, true), k("v", {{ metaKey: true }}, true),
  k("Enter", {{ isComposing: true }}), k("@", {{ ctrlKey: true, altKey: true }}),
  pagePoint(rect, size, 210, 120), pagePoint(rect, size, 5, 120), pagePoint(rect, null, 210, 120),
  pagePoint(rect, size, 5, 999, true),
]));"""
    out = subprocess.run(
        ["node", "--input-type=module", "-e", code],
        capture_output=True, text=True, timeout=30, check=True,
    ).stdout  # fmt: skip
    assert json.loads(out) == [
        None, {"key": "Backspace", "code": "", "mods": 0}, None,
        {"key": "a", "code": "", "mods": 2}, None,
        None, None,
        {"x": 600, "y": 300}, None, None, {"x": 0, "y": 600},
    ]  # fmt: skip


def test_both_pages_load_the_stylesheet() -> None:
    root = SHARED.parent
    for page in ("ui/static/index.html", "console/static/index.html"):
        assert "/shared/browser_view.css" in (root / page).read_text(encoding="utf-8")


HARNESS = """
import { installFakeDom, FakeElement } from "%(dom)s";
const doc = installFakeDom();
const onDoc = {};
doc.addEventListener = (type, fn) => { onDoc[type] = fn; };
const onWindow = {};
globalThis.window = { addEventListener: (type, fn) => { onWindow[type] = fn; } };
globalThis.location = { href: "https://pebble.example/" };
const sockets = [], observers = [], drawn = [];
globalThis.WebSocket = class {
  constructor(url) { this.url = String(url); this.readyState = 1; this.sent = []; sockets.push(this); }
  send(m) { this.sent.push(m); }
  close() { this.readyState = 3; }
};
globalThis.IntersectionObserver = class {
  constructor(cb) { this.cb = cb; }
  observe(el) { observers.push(this); }
};
let decode = async (id) => ({ id, width: 4, height: 2, closed: false, close() { this.closed = true; } });
globalThis.Blob = class { constructor(parts) { this.id = parts[0].id; } };
globalThis.createImageBitmap = (blob) => decode(blob.id);
FakeElement.prototype.getContext = function () {
  return { drawImage: (p) => { if (p.closed) throw new Error("drew a closed picture"); drawn.push(p.id); } };
};
FakeElement.prototype.showModal = function () {};
FakeElement.prototype.setSelectionRange = function () {};
const handlers = new Map();
const listenTo = FakeElement.prototype.addEventListener;
FakeElement.prototype.addEventListener = function (name, fn, ...more) {
  const own = handlers.get(this) || handlers.set(this, {}).get(this);
  (own[name] ||= []).push(fn);
  return listenTo.call(this, name, fn, ...more);
};
const V = await import("%(view)s");
const { RightPanel } = await import("%(frame)s");
const see = (i, on = true) => observers[i].cb([{ isIntersecting: on }]);
const get = (view, cls) => view.root.querySelector("." + cls);
const tick = () => new Promise((r) => setTimeout(r, 0));
const page = (socket, url, title = "") => socket.onmessage({ data: JSON.stringify({ type: "page", url, title }) });
const frame = (socket, id) => socket.onmessage({ data: { id } });
const chat = (id) => ({ base: "", wsId: id });
// The owner's view, with the browser taken over; `type` and `point` are events.
async function using(held = true) {
  globalThis.matchMedia = () => ({ matches: false });
  const view = new V.BrowserView(); view.show(chat("a")); see(0);
  const say = (m) => sockets.at(-1).onmessage({ data: JSON.stringify(m) });
  say({ type: "owner" }); say({ type: "page", url: "https://a.example/" });
  if (held) say({ type: "held", on: true, ready: true });
  const fire = (el, name, more) => {
    for (const fn of handlers.get(el)?.[name] || [])
      fn({ stopPropagation() {}, preventDefault() {}, isComposing: false, ...more });
  };
  return { view, say, input: view.input, type: (n, e) => fire(view.input.field, n, e), point: (n, e) => fire(view.stage, n, e),
    sent: (i = 0) => sockets[i].sent.map((m) => JSON.parse(m)).filter((m) => m.type !== "ack") };
}
const ok = (c, m) => { if (!c) throw new Error(m); };
const eq = (a, b, m) => ok(JSON.stringify(a) === JSON.stringify(b), m + ": " + JSON.stringify(a) + " != " + JSON.stringify(b));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
@pytest.mark.parametrize(
    "code",
    [
        pytest.param(
            """
const view = new V.BrowserView(); view.show(chat("a")); see(0);
let finish; decode = (id) => new Promise((r) => { finish = () => r(late); });
const late = { id: "late", width: 4, height: 2, close() { this.closed = true; } };
const first = frame(sockets[0], "x");
see(0, false); see(0); // away and back: a new connection
finish(); await first;
ok(late.closed && !drawn.length, "a picture of the old connection was drawn");
await sockets[0].onmessage({ data: JSON.stringify({ type: "page", url: "https://old.example/" }) });
ok(!get(view, "browser-host").textContent.includes("old"), "the old connection still speaks");
""",
            id="a late frame is not drawn",
        ),
        pytest.param(
            """
const view = new V.BrowserView(); view.show(chat("a")); see(0);
await frame(sockets[0], "A");
eq([view.canvas.width, view.frameEl.hidden], [4, false], "drawn");
view.show(chat("b"));
eq([view.canvas.width, view.frameEl.hidden], [0, true], "the other chat's picture is gone");
ok(sockets[0].readyState === 3 && sockets[1].url.includes("/b/browser"), "watches b only");
""",
            id="another chat starts without the old picture",
        ),
        pytest.param(
            """
const view = new V.BrowserView(); view.show(chat("a")); see(0); page(sockets[0], "https://bank.example/");
await frame(sockets[0], "A"); view.show(chat("b")); await frame(sockets[1], "B");
onWindow["pebble:signed-out"]();
eq([view.canvas.width, view.frameEl.hidden], [0, true], "what is on screen goes");
drawn.length = 0; view.show(chat("a"));
eq([drawn.length, view.canvas.width, view.frameEl.hidden], [0, 0, true], "and the picture of a chat closed before");
ok(!view.root.textContent.includes("bank"), "with its address");
""",
            id="another person signs in",
        ),
        pytest.param(
            """
eq(new V.BrowserView().root.tabIndex, -1, "or focus() does nothing in a real page");
""",
            id="the view can take the focus",
        ),
        pytest.param(
            """
const { input, type, sent } = await using();
type("compositionstart"); eq(input.field.dataset.composing, "true", "shown while composing");
input.field.value += "に"; type("input", { isComposing: true, inputType: "insertCompositionText" });
type("beforeinput", { inputType: "deleteCompositionText" }); // Safari, just before the end
input.field.value += "日"; type("input", { inputType: "insertFromComposition" });
type("compositionend", { data: "日" }); eq(input.field.dataset.composing, "false", "and only then");
type("compositionstart"); input.field.value += "ほ"; // the next one begins at once
await tick(); ok(input.field.value.endsWith("ほ"), "its field is left alone");
type("compositionend", { data: "本" }); input.field.value += " ";
type("input", { inputType: "insertText", data: " " }); await tick();
type("compositionstart"); type("compositionend", { data: "" }); await tick(); // given up
input.field.value += "a"; type("input", { inputType: "insertText", data: "a" });
eq(sent().map((m) => m.text), ["日", "本", " ", "a"], "each text once");
""",
            id="composed text arrives once and whole",
        ),
        pytest.param(
            """
const { point, sent, view } = await using();
view.canvas.getBoundingClientRect = () => ({ left: 0, top: 0, width: 100, height: 100 });
view.input.on.size = () => ({ width: 1000, height: 1000 });
const at = (x, y, more) => ({ clientX: x, clientY: y, button: 0, pointerType: "mouse", preventDefault() {}, ...more });
point("pointermove", at(5, 5)); view.input.lastMove = 0;
point("pointerdown", at(10, 10)); point("pointermove", at(50, 50));
point("pointerup", at(300, 60)); view.input.lastMove = 0; point("pointermove", at(20, 20));
point("pointerup", at(20, 20));
eq(sent().map((m) => [m.event, m.x, m.y, m.button || ""]), [["move", 50, 50, ""], ["down", 100, 100, "left"],
  ["move", 500, 500, "left"], ["up", 1000, 600, "left"], ["move", 200, 200, ""]], "a drag that ends outside");
point("pointerdown", at(10, 10)); point("pointercancel", at(10, 10));
eq(sent().at(-1).event, "up", "also when it is taken away");
""",
            id="dragging",
        ),
        pytest.param(
            """
const { view, sent, say } = await using();
const old = sockets[0];
say({ type: "renew" });
eq([old.readyState, sockets.length], [3, 2], "a new connection at once");
ok(view.input.active, "the keyboard stays");
sockets[1].readyState = 0; view.feed.send({ type: "text", text: "a" });
sockets[1].readyState = 1; view.feed.send({ type: "text", text: "b" });
view.feed.send({ type: "release" });
eq(sockets[1].sent, [], "waits until it is known who has the browser");
say({ type: "held", on: true, ready: true });
eq(sent(1).map((m) => m.text || m.type), ["a", "b", "release"], "then all, in order");
""",
            id="nothing typed is lost when the view is renewed",
        ),
        pytest.param(
            """
const { view, say, sent } = await using();
eq(view.windowBtn.hidden, true, "one window");
const kept = () => !view.noteEl.textContent.includes("Logins are not kept in this browser.");
eq(kept(), false, "says that a login would be lost"); say({ type: "held", on: true, ready: true, private: true });
eq([kept(), view.noteEl.textContent.length > 0], [true, true], "and not where it is saved");
say({ type: "windows", count: 2 }); eq(view.windowBtn.hidden, false, "two");
view.windowBtn.click(); eq(sent(), [{ type: "window" }], "asks for the other");
say({ type: "renew" }); say({ type: "held", on: true, ready: true });
eq(view.windowBtn.hidden, true, "a new connection says it again"); say({ type: "windows", count: 2 });
say({ type: "held", on: false, ready: false }); eq(view.windowBtn.hidden, true, "not while the agent has it");
""",
            id="another window",
        ),
        pytest.param(
            """
const { view, say } = await using(false);
eq(view.noteEl.hidden, true, "no note");
say({ type: "refused" });
ok(!view.noteEl.hidden && view.noteEl.textContent.includes("PEBBLE_BROWSER_TOKEN"), "says what is missing");
""",
            id="taking over that is not set up",
        ),
        pytest.param(
            """
const view = new V.BrowserView(); view.show(chat("a")); see(0);
const held = (m) => { sockets[0].onmessage({ data: JSON.stringify({ type: "held", on: false, ready: false, ...m }) }); return [view.root.dataset.blank, view.noteEl.hidden]; };
eq(held({ private: true }), ["true", false], "not for others while it has the owner's logins");
ok(view.noteEl.textContent.includes("logins"), "and says why");
eq(held({ private: false }), ["false", true], "again when it has not");
sockets[0].onmessage({ data: JSON.stringify({ type: "owner" }) });
eq(held({ private: true }), ["false", true], "the owner watches");
""",
            id="a browser with the owner's logins",
        ),
        pytest.param(
            """
const { view, say, sent } = await using(false);
const offer = view.offerEl;
eq([offer.hidden, view.root.dataset.offer], [true, "false"], "nothing to offer");
say({ type: "offer", sites: ["a.example", "b.example"] });
const boxes = () => offer.children.filter((c) => c.tagName === "LABEL").map((l) => l.children[0]);
eq([offer.hidden, boxes().map((b) => !!b.checked)], [false, [false, false]], "nothing is ticked");
eq(view.root.dataset.offer, "true", "the styles make room for it");
boxes()[1].checked = true; say({ type: "windows", count: 1 });
eq(!!boxes()[1].checked, true, "ticks stay");
offer.children.at(-2).click(); offer.children.at(-1).click();
eq(sent().map((m) => m.sites), [["b.example"], []], "what was ticked, or none");
say({ type: "held", on: true, ready: true }); eq(offer.hidden, true, "not while they use it");
say({ type: "held", on: false, ready: false }); say({ type: "offer", sites: [] }); eq(offer.hidden, true, "answered");
""",
            id="other logins are offered",
        ),
        pytest.param(
            """
const rp = new RightPanel(new FakeElement("div"), { viewport: () => 1600 });
const panel = new V.BrowserPanel(rp, { isWide: () => true, nameOf: (id) => "Chat " + id, view: () => new V.BrowserView() });
panel.follow(chat("a"));
ok(!sockets.length && rp.tabs.size === 0, "nothing before the first use");
panel.open(chat("a"), true); see(0);
const shows = () => [rp.active, get(panel.view, "browser-chat").textContent, sockets.at(-1).url.split("/").at(-2)];
eq(shows(), ["browser", "Chat a", "a"], "opened");
panel.follow(chat("b"));
eq(shows(), ["browser", "Chat b", "b"], "follows the focus");
eq(sockets.map((s) => s.readyState), [3, 1], "one connection");
eq(panel.open(chat("a"), true, 1), "shown", "again");
eq(shows(), ["browser", "Chat a", "a"], "an open panel shows who asks");
rp.close();
eq([panel.open(chat("a"), true, 1), rp.isOpen()], ["closed", false], "a closed panel stays closed");
eq([panel.open(chat("a"), false, 1), rp.isOpen()], ["shown", true], "until it is asked for");
rp.close();
eq([panel.open(chat("a"), true, 2), rp.isOpen()], ["shown", true], "or the next turn");
rp.addTab("preview", "Preview"); rp.show("preview");
eq([panel.open(chat("a"), true, 3), rp.active], ["", "preview"], "another tab is not taken away");
""",
            id="the panel follows the focused chat",
        ),
        pytest.param(
            """
const rp = new RightPanel(new FakeElement("div"), { viewport: () => 1600 });
const panel = new V.BrowserPanel(rp, { isWide: () => true, nameOf: (id) => "Chat " + id, view: () => new V.BrowserView() });
const panes = { "interactive a": { _ctl: { base: "/n" } }, "interactive b": { _ctl: { base: "" } },
  "interactive slow": {}, "coordinator c": { _ctl: {} } };
const paneOf = (type, id) => panes[type + " " + id] || null;
const focus = (type, rawId) => panel.focusOn(type && { type, rawId }, paneOf);
panel.open({ base: "/n", wsId: "a" }, false); see(0);
await frame(sockets[0], "A");
const shows = () => get(panel.view, "browser-chat").textContent || get(panel.view, "browser-empty").textContent;
const none = "This chat has no browser.";
focus("admin"); eq(shows(), "Chat a", "stays beside settings");
focus("interactive", "b"); eq(shows(), "Chat b", "another chat");
focus("interactive", "a"); eq([shows(), sockets.at(-1).url.includes("/n/v1/")], ["Chat a", true], "back");
focus("coordinator", "c"); eq([shows(), panel.view.frameEl.hidden], [none, true], "a coordinator has none");
ok(sockets.every((s) => s.readyState === 3), "and nothing is watched");
focus("interactive", "a"); focus("interactive", "slow"); eq(shows(), none, "not the old one while it loads");
focus("interactive", "a"); delete panes["interactive a"]; focus("admin"); eq(shows(), none, "a closed chat");
focus("interactive", "b"); focus(null); eq(shows(), "Chat b", "its pane is still there");
""",
            id="the panel follows every kind of focus",
        ),
        pytest.param(
            """
const view = new V.BrowserView(); view.show(chat("0")); see(0);
await frame(sockets[0], "zero");
see(0, false); // scrolled away, still in use
const others = [];
for (let i = 1; i < 9; i++) { const v = new V.BrowserView(); v.show(chat(String(i))); others.push(v); }
drawn.length = 0; see(0);
eq(drawn, ["zero"], "its last picture is still there");
eq(sockets.length, 2, "same feed");
const again = new V.BrowserView(); again.show(chat("0"));
ok(again.feed === view.feed, "one feed per chat");
// Nobody uses it any more: it may go, and is not drawn closed.
const old = view.feed; view.release(); again.release();
others.forEach((v, i) => v.show(chat("x" + i)));
ok(old.picture === null, "forgotten");
""",
            id="many chats keep their pictures",
        ),
        pytest.param(
            """
const view = new V.BrowserView(); view.show(chat("a")); see(0);
const host = get(view, "browser-host"), title = get(view, "browser-title");
page(sockets[0], "", "https://bank.example");
eq([host.hidden, host.textContent], [false, "(no address)"], "a title never stands alone");
page(sockets[0], "https://shop.example/?api_key=sk-proj-abcdefghijklmnopqrstuvwxyz123456", "Shop");
eq([host.textContent, title.textContent], ["shop.example", "Shop"], "host");
ok(!host.title.includes("abcdefghij"), "no key in the hint");
host.click();
ok(host.textContent.startsWith("https://shop.example/?"), "a tap shows it in full");
ok(!host.textContent.includes("abcdefghij"), "without the key");
host.click();
eq(host.textContent, "shop.example", "and back");
""",
            id="the address is always there",
        ),
        pytest.param(
            """
const view = new V.BrowserView(); view.show(chat("a")); see(0);
eq(sockets[0].readyState, 1, "connected");
doc.hidden = true; onDoc.visibilitychange();
eq(sockets[0].readyState, 3, "a hidden window does not watch");
doc.hidden = false; onDoc.visibilitychange();
eq(sockets.length, 2, "and does again");
""",
            id="a hidden window does not watch",
        ),
    ],
)
def test_the_view(tmp_path: Path, code: str) -> None:
    script = tmp_path / "view.mjs"
    paths = {
        "dom": (Path(__file__).parent / "_fake_dom.mjs").as_uri(),
        "view": (SHARED / "browser_view.js").as_uri(),
        "frame": (SHARED / "frame.js").as_uri(),
    }
    script.write_text(HARNESS % paths + code + "\nprocess.exit(0);\n", encoding="utf-8")
    done = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr


def test_the_shell_and_chat_drive_the_panel() -> None:
    chat = (SHARED / "interactive.js").read_text(encoding="utf-8")
    # On every focus, and with the approval card rather than after the answer.
    connect = chat[chat.index("    connect() {\n      active = true;") :][:300]
    assert "TS_SHELL.followBrowser({ base: base, wsId: wsId })" in connect
    assert "\n    this._browserStarted(items);\n    if (!autoApproved) {" in chat
    assert "pane._live.release()" in chat[chat.index("    destroy() {") :]
    shell = (SHARED / "shell.js").read_text(encoding="utf-8")
    assert "followBrowser: (ctx) => browserPanel.follow(ctx)" in shell
    assert "browserPanel.focusOn(pm.getActive()," in shell


def test_a_long_host_keeps_its_end() -> None:
    css = (SHARED / "browser_view.css").read_text(encoding="utf-8")
    rule = css[css.index("\n.browser-host {") :]
    rule = rule[: rule.index("}")]
    assert "direction: rtl;" in rule and "text-overflow: ellipsis;" in rule


def test_text_being_composed_is_visible() -> None:
    css = (SHARED / "browser_view.css").read_text(encoding="utf-8")
    rule = css[css.index('.browser-field[data-composing="true"] {') :]
    rule = rule[: rule.index("}")]
    assert "color: #111;" in rule and "background: #fff;" in rule  # also when marked
    assert "opacity: 1;" in rule and "width: auto;" in rule and "position: static;" in rule


def test_the_side_panel_has_a_width_on_phones() -> None:
    css = (SHARED / "frame.css").read_text(encoding="utf-8")
    rule = css[css.index("grid-column: 1 / -1") - 400 : css.index("grid-column: 1 / -1")]
    assert "fullscreen" in rule and ".pb-rightbar" in rule
