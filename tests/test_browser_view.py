"""The live view of a chat's browser: container, node, console and page."""

from __future__ import annotations

import asyncio
import base64
import json
import shutil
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
JPEG = b"\xff\xd8\xff\xe0picture"
SECRET = "test-secret-key-at-least-32-characters-long"


def serve_ws(handler: Callable[[Any], Any]) -> tuple[int, Callable[[], None]]:
    """Run a WebSocket server on a real port in a thread."""
    from websockets.asyncio.server import serve

    loop, stop = asyncio.new_event_loop(), asyncio.Event()
    ready, port = threading.Event(), [0]

    async def run() -> None:
        async with serve(handler, "127.0.0.1", 0, close_timeout=0.5) as listening:
            port[0] = next(iter(listening.sockets)).getsockname()[1]
            ready.set()
            await stop.wait()
            for sock in listening.connections:
                sock.transport.abort()

    thread = threading.Thread(target=lambda: loop.run_until_complete(run()), daemon=True)
    thread.start()
    assert ready.wait(5)

    def close() -> None:
        loop.call_soon_threadsafe(stop.set)
        thread.join(5)

    return port[0], close


# -- container ----------------------------------------------------------------


@pytest.fixture
def box(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """The container's server over a fake agent-browser and a fake stream."""
    seen: dict[str, Any] = {"acks": [], "input": [], "connections": 0}

    async def stream(sock: Any) -> None:
        seen["connections"] += 1
        seen["path"] = sock.request.path

        async def frame(seq: int, data: bytes = JPEG) -> None:
            meta = {"deviceWidth": 1280, "deviceHeight": 633}
            text = base64.b64encode(data).decode()
            await sock.send(
                json.dumps({"type": "frame", "seq": seq, "data": text, "metadata": meta})
            )

        await sock.send(json.dumps({"type": "command", "params": {"value": "hunter2"}}))
        await sock.send(json.dumps({"type": "console", "text": "hunter2"}))
        await frame(1, b"<html>not a picture</html>")
        await frame(2)
        try:
            async for raw in sock:
                message = json.loads(raw)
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
        if args[:2] == ("get", "box"):
            return {"x": 100, "y": 50, "width": 40, "height": 20}
        return await fake.run(session, *args)

    monkeypatch.setattr(server, "run", run)
    monkeypatch.setattr(server, "unsandboxed", lambda: False)
    monkeypatch.setattr(server, "stream_port", lambda s: port)
    monkeypatch.setattr(server, "_slots", asyncio.Lock())
    server.sessions.clear()
    server.Watcher.all.clear()
    with TestClient(server.app) as client:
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


@pytest.mark.parametrize("name", ["a.b", "x" * 65, "%2e%2e"])
def test_bad_names_are_refused(box: Any, name: str) -> None:
    with (
        pytest.raises(WebSocketDisconnect),
        box.client.websocket_connect(f"/v1/{name}/watch"),
    ):
        pass


def test_the_number_of_viewers_is_limited(box: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "MAX_WATCHERS", 1)
    with box.client.websocket_connect("/v1/one/watch") as sock:
        sock.receive_json()
        with (
            pytest.raises(WebSocketDisconnect),
            box.client.websocket_connect("/v1/one/watch"),
        ):
            pass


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
        assert sock.receive_json() == {**FREE, "on": True}
        assert sock.receive_json() == {**FREE, "on": True, "ready": True}
        box.sock = sock
        yield box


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


def test_after_handing_back_the_agent_must_look_again(held: Any) -> None:
    held.sock.send_json({"type": "release"})
    assert held.sock.receive_json() == FREE
    assert held.client.post("/v1/one/click", json=BUY).status_code == 409
    held.client.post("/v1/one/look", json={})
    assert held.client.post("/v1/one/click", json=BUY).status_code == 200


def test_input_reaches_the_page_only_while_held(held: Any) -> None:
    click = {"type": "mouse", "event": "down", "x": 5, "y": 6, "button": "left", "clicks": 1}
    held.sock.send_json(click)
    _wait(lambda: any(m["type"] == "input_mouse" for m in held.seen["input"]))
    held.sock.send_json({"type": "release"})
    assert held.sock.receive_json() == FREE
    held.seen["input"].clear()
    held.sock.send_json(click)
    held.sock.send_json({"type": "take"})
    assert held.sock.receive_json()["on"]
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
    assert held.sock.receive_json() == FREE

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
    body = {"url": state["url"], "ref": "e2", "expect": state["refs"]["e2"]}
    assert held.client.post("/v1/one/click", json=body).status_code == 200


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
        ({"type": "mouse", "event": "explode"}, []),
        ({"type": "screencast_start"}, []),
    ],
)
def test_only_known_input_is_translated(message: Any, expected: Any) -> None:
    events = server.to_input(message)
    assert [(e["eventType"], e.get("text")) for e in events] == expected


# -- node ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (JPEG, JPEG),
        (b"<svg onload=x>", None),
        ("not json", None),
        ("[1]", None),
        ('{"type":"command","params":{"value":"hunter2"}}', None),
        ('{"type":"closed","extra":1}', {"type": "closed"}),
        ('{"type":"pointer","x":1,"y":"2"}', {"type": "pointer", "x": 1.0, "y": 0.0}),
        ('{"type":"size","width":1e9,"height":5}', {"type": "size", "width": 0.0, "height": 5.0}),
        ('{"type":"page","url":"u","html":"x"}', {"type": "page", "url": "u", "title": ""}),
    ],
)
def test_the_node_passes_on_only_what_it_knows(raw: Any, expected: Any) -> None:
    assert browser_view.clean(raw) == expected


def _bearer(aud: str = JWT_AUD_SERVER) -> str:
    return create_jwt("u1", frozenset({"read", "write", "approve"}), "test", SECRET, audience=aud)


@pytest.fixture
def container() -> Iterator[Any]:
    seen: dict[str, Any] = {"got": [], "first": [JPEG], "reply": '{"type":"closed"}'}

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
        assert sock.receive_bytes() == JPEG
        for kind in ("take", "mouse", "text", "input_mouse", "config"):
            sock.send_json({"type": kind})
        sock.send_text("x" * 20_000)
        sock.send_text('{"type":"ack","more":1}')
        assert sock.receive_json() == {"type": "closed"}
    assert container["got"] == ['{"type":"ack"}']
    assert container["path"] == "/v1/ws-A/watch"
    assert "Authorization" not in container["headers"]


def test_the_owner_can_take_over(node: Any, container: Any) -> None:
    node.chat.user_id = "u1"
    with node.http.websocket_connect(PATH, headers=_auth()) as sock:
        assert sock.receive_json() == {"type": "owner"}
        assert sock.receive_bytes() == JPEG
        sock.send_json({"type": "take"})
        assert sock.receive_json() == {"type": "closed"}
        sock.send_json({"type": "screencast_start"})
    assert container["got"] == ['{"type": "take"}']


def test_nobody_owns_a_chat_without_an_owner(node: Any) -> None:
    node.chat.user_id = ""
    with node.http.websocket_connect(PATH, headers=_auth()) as sock:
        assert sock.receive_bytes() == JPEG  # no "owner" before it


@pytest.mark.parametrize("why", ['"on":true,"ready":true', '"on":false,"private":true'])
def test_others_do_not_see_what_is_the_owners(node: Any, container: Any, why: str) -> None:
    page = '{"type":"page","url":"https://bank.example/","title":"Bank"}'
    pointer = '{"type":"pointer","x":1,"y":1}'
    held = f'{{"type":"held",{why}}}'
    container["first"] = [held, page, JPEG, pointer, json.dumps(FREE)]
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


def test_a_view_ends_so_access_is_checked_again(node: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browser_view, "WATCH_SECONDS", 0.2)
    with node.http.websocket_connect(PATH, headers=_auth()) as sock:
        assert sock.receive_bytes() == JPEG
        with pytest.raises(WebSocketDisconnect):
            sock.receive_json()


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
        sock.receive_text()
        assert sock.receive_bytes() == JPEG
    assert container["path"] == PATH and "Cookie" not in container["headers"]
    with pytest.raises(WebSocketDisconnect), console.websocket_connect("/node/n1" + PATH):
        pass


# -- page ---------------------------------------------------------------------


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_marks_land_on_the_picture_or_nowhere(tmp_path: Path) -> None:
    for name in ("browser_view", "browser_input", "redact_credentials"):
        shutil.copy(SHARED / f"{name}.js", tmp_path / f"{name}.js")
    (tmp_path / "package.json").write_text('{"type":"module"}')
    code = f"""
import {{ markAt, hostOf }} from {json.dumps((tmp_path / "browser_view.js").as_uri())};
const size = {{ width: 1280, height: 640 }};
console.log(JSON.stringify([
  markAt({{ x: 640, y: 64 }}, size),
  markAt({{ x: 640, y: 900 }}, size),
  markAt({{ x: 1, y: 1 }}, null),
  hostOf("https://user:pw@shop.example/cart"),
  hostOf("nonsense"),
]));"""
    out = subprocess.run(
        ["node", "--input-type=module", "-e", code],
        capture_output=True, text=True, timeout=30, check=True,
    ).stdout  # fmt: skip
    assert json.loads(out) == [{"left": 50, "top": 10}, None, None, "shop.example", ""]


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
]));"""
    out = subprocess.run(
        ["node", "--input-type=module", "-e", code],
        capture_output=True, text=True, timeout=30, check=True,
    ).stdout  # fmt: skip
    assert json.loads(out) == [
        None, {"key": "Backspace", "code": "", "mods": 0}, None,
        {"key": "a", "code": "", "mods": 2}, None,
        None, None,
        {"x": 600, "y": 300}, None, None,
    ]  # fmt: skip


def test_both_pages_load_the_stylesheet() -> None:
    root = SHARED.parent
    for page in ("ui/static/index.html", "console/static/index.html"):
        assert "/shared/browser_view.css" in (root / page).read_text(encoding="utf-8")
