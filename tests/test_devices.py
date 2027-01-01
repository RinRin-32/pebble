"""Devices end to end: a fake Mac, a real console server, and the node's client."""

from __future__ import annotations

import contextlib
import json
import threading
import time
import types
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import httpx
import jwt
import pytest
import uvicorn
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.routing import Mount, Route, WebSocketRoute
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import connect

from pebble.console import devices as console
from pebble.console.server import auth_login, auth_logout
from pebble.core import devices as node
from pebble.core.auth import (
    AUTH_COOKIE_CONSOLE,
    JWT_AUD_CONSOLE,
    AuthMiddleware,
    create_jwt,
)
from pebble.core.computer import plan_steps
from pebble.core.devices import LOCATION_SECONDS, DeviceClient, DeviceError, step_hash
from tests._fake_device import HELLO, STATUS_OFF, VIEW, ok, refused
from tests.conftest import serve_until_exit

if TYPE_CHECKING:
    from collections.abc import Iterator

_SECRET = "devices-test-secret-0123456789abcdef0123"


class _Storage:
    """Two people, one chat of each."""

    def __init__(self) -> None:
        self.permissions = {"ann": {"write"}, "bob": {"write"}}
        self.chats = {
            "ws-ann": {"user_id": "ann", "title": "Shopping"},
            "ws-bob": {"user_id": "bob"},
            "ws-nobody": {"user_id": None},
        }

        self.grants: dict[tuple[str, str, str], str] = {}
        self.config: dict[str, str] = {}
        self.audit: list[tuple[str, str, dict[str, Any]]] = []

    def take_device_grant(self, ws_id: str, call_id: str, step: str, max_age: float) -> str:
        return self.grants.pop((ws_id, call_id, step), "")

    def record_audit_event(self, **row: Any) -> None:
        self.audit.append((row["user_id"], row["action"], json.loads(row["detail"])))

    def get_user_permissions(self, user_id: str) -> set[str]:
        return self.permissions.get(user_id, set())

    def get_workstream(self, ws_id: str) -> dict[str, Any] | None:
        return self.chats.get(ws_id)

    def load_workstream_config(self, ws_id: str) -> dict[str, str]:
        return self.config

    def list_user_capabilities(self, user_id: str) -> list[str]:
        return ["full_access"] if user_id == "ann" else []


def _token(user: str = "ann", scopes: str = "read write") -> str:
    return create_jwt(
        user_id=user,
        scopes=frozenset(scopes.split()),
        source="test",
        secret=_SECRET,
        audience=JWT_AUD_CONSOLE,
    )


def _expired() -> str:
    claims = jwt.decode(_token(), options={"verify_signature": False})
    return jwt.encode({**claims, "exp": int(time.time()) - 60}, _SECRET, algorithm="HS256")


class _Console:
    def __init__(self, url: str, storage: _Storage) -> None:
        self.url = url
        self.storage = storage

    def http(self, method: str, path: str, user: str = "ann", **kw: Any) -> httpx.Response:
        cookies = {"Cookie": f"{AUTH_COOKIE_CONSOLE}={_token(user)}"}
        return httpx.request(method, self.url + "/v1/api" + path, headers=cookies, **kw)

    def socket(self, token: str | None = None, **headers: str) -> Any:
        headers["Cookie"] = f"{AUTH_COOKIE_CONSOLE}={token or _token()}"
        return connect(
            "ws" + self.url[4:] + "/v1/api/devices/connect",
            additional_headers=headers,
            proxy=None,
            close_timeout=1,
        )


class _Mac:
    """Says hello and answers requests with *answer* on its own thread."""

    def __init__(self, server: _Console, answer: Any = None, user: str = "ann", **hello: Any):
        self.sock = server.socket(_token(user)).__enter__()
        self.sock.send(json.dumps({**HELLO, **hello}))
        assert json.loads(self.sock.recv(5)) == {"type": "welcome", "protocol": 1}
        self.seen: list[dict[str, Any]] = []
        self.answer = answer or (lambda request: ok(request, {}))
        self.closed: int | None = None
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        _until(lambda: self._listed(server, user))

    def _listed(self, server: _Console, user: str) -> bool:
        listed = server.http("GET", "/devices", user).json()["devices"]
        return bool(listed) or self.closed is not None

    def _run(self) -> None:
        try:
            for frame in self.sock:
                message = json.loads(frame)
                self.seen.append(message)
                if message["type"] == "request" and (reply := self.answer(message)):
                    self.sock.send(json.dumps(reply))
        except ConnectionClosed:
            pass
        self.closed = self.sock.close_code

    def requests(self) -> list[dict[str, Any]]:
        return [m for m in self.seen if m["type"] == "request"]


def _until(check: Any, seconds: float = 5) -> None:
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end, "did not happen in time"
        time.sleep(0.01)


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Console]:
    storage = _Storage()
    app = Starlette(
        routes=[
            Mount(
                "/v1",
                routes=[
                    Route("/api/auth/login", auth_login, methods=["POST"]),
                    Route("/api/auth/logout", auth_logout, methods=["POST"]),
                    Route("/api/devices", console.list_mine),
                    WebSocketRoute("/api/devices/connect", console.connect),
                    Route(
                        "/api/devices/{device_id}/disconnect", console.disconnect, methods=["POST"]
                    ),
                    Route("/api/devices/{device_id}/allow", console.allow, methods=["POST"]),
                    Route("/api/_internal/devices", console.for_node, methods=["POST"]),
                ],
            )
        ],
        middleware=[
            Middleware(
                AuthMiddleware, jwt_audience=JWT_AUD_CONSOLE, cookie_name=AUTH_COOKIE_CONSOLE
            )
        ],
    )
    app.state.jwt_secret = _SECRET
    app.state.auth_storage = storage
    uv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error"))
    thread = threading.Thread(target=serve_until_exit, args=(uv,), daemon=True)
    thread.start()
    _until(lambda: uv.started)
    url = f"http://127.0.0.1:{uv.servers[0].sockets[0].getsockname()[1]}"
    monkeypatch.setenv("PEBBLE_CONSOLE_URL", url)
    monkeypatch.setenv("PEBBLE_JWT_SECRET", _SECRET)
    monkeypatch.setattr(node, "_token_manager", None)
    yield _Console(url, storage)
    uv.should_exit = uv.force_exit = True
    thread.join(10)


def _device_id() -> str:
    return str(HELLO["device_id"])


def _observe(ws_id: str = "ws-ann", user: str = "ann", **kw: Any) -> dict[str, Any]:
    params = {"app": "com.apple.Calculator", "screenshot": True}
    return DeviceClient(ws_id, user).request(_device_id(), "observe", params, **kw)


# -- connecting ----------------------------------------------------------------


@pytest.mark.parametrize("case", ["no login", "expired", "read only", "service", "web page"])
def test_who_may_not_connect(server: _Console, case: str) -> None:
    token = {
        "no login": "nonsense",
        "expired": _expired(),
        "read only": _token(scopes="read"),
        "service": _token("system", "service"),
    }.get(case)
    headers = {"Origin": server.url} if case == "web page" else {}
    with pytest.raises(InvalidStatus) as e, server.socket(token, **headers):
        pass
    assert e.value.response.status_code == 403


@pytest.mark.parametrize(
    "first",
    ["not json", "[]", json.dumps(STATUS_OFF), json.dumps({**HELLO, "protocol": 2}), b"\x00"],
)
def test_a_connection_starts_with_hello(server: _Console, first: Any) -> None:
    with server.socket() as sock:
        sock.send(first)
        with pytest.raises(ConnectionClosed):
            sock.recv(5)
        assert sock.close_code == 1002


def test_silence_is_not_waited_for(server: _Console, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(console, "HELLO_SECONDS", 0.1)
    with server.socket() as sock, pytest.raises(ConnectionClosed):
        sock.recv(5)


def test_the_same_device_replaces_its_old_connection(server: _Console) -> None:
    old = _Mac(server)
    _Mac(server)
    _until(lambda: old.closed == console.CLOSE_REPLACED)
    assert len(server.http("GET", "/devices").json()["devices"]) == 1


def test_there_is_a_limit_per_person(server: _Console, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(console, "MAX_DEVICES", 1)
    _Mac(server)
    with server.socket() as sock:
        sock.send(json.dumps({**HELLO, "device_id": "another"}))
        with pytest.raises(ConnectionClosed):
            sock.recv(5)
        assert sock.close_code == console.CLOSE_LIMIT


def test_a_huge_message_ends_the_connection(
    server: _Console, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(console, "MAX_FRAME", 1000)
    mac = _Mac(server, lambda r: ok(r, {"x": "y" * 2000}))
    with pytest.raises(DeviceError) as e:
        _observe()
    assert e.value.code == "disconnected"
    _until(lambda: mac.closed is not None)


# -- the login -----------------------------------------------------------------


def test_a_login_that_ends_takes_the_device_with_it(
    server: _Console, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(console, "LOGIN_CHECK_SECONDS", 0.05)
    mac = _Mac(server)
    server.storage.permissions["ann"] = set()  # what a deleted user has
    _until(lambda: mac.closed == console.CLOSE_LOGIN)


def test_the_login_is_checked_before_every_request(server: _Console) -> None:
    mac = _Mac(server)
    server.storage.permissions["ann"] = set()
    with pytest.raises(DeviceError):
        _observe()
    assert not mac.requests()
    _until(lambda: mac.closed == console.CLOSE_LOGIN)


def _log_out(server: _Console, **logins: str) -> None:
    """As the web page does it (``cookie``), or as the apps do (``header``)."""
    headers = {}
    if "cookie" in logins:
        headers["Cookie"] = f"{AUTH_COOKIE_CONSOLE}={logins['cookie']}"
    if "header" in logins:
        headers["Authorization"] = f"Bearer {logins['header']}"
    answer = httpx.post(server.url + "/v1/api/auth/logout", headers=headers)
    assert answer.status_code == 200


@pytest.mark.parametrize("way", ["cookie", "header"])
def test_logging_out_disconnects_only_ones_own_devices(server: _Console, way: str) -> None:
    mac, bobs = _Mac(server), _Mac(server, user="bob")
    _log_out(server, **{way: _token()})
    _until(lambda: mac.closed == console.CLOSE_LOGIN)
    assert bobs.closed is None


def test_logging_out_with_two_logins_ends_both(server: _Console) -> None:
    mac, bobs = _Mac(server), _Mac(server, user="bob")
    _log_out(server, header=_token(), cookie=_token("bob"))
    _until(lambda: mac.closed == bobs.closed == console.CLOSE_LOGIN)


@pytest.mark.parametrize("way", ["cookie", "header"])
def test_an_api_token_logs_nobody_out(
    server: _Console, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    row = {"user_id": "ann", "scopes": "read,write"}
    monkeypatch.setattr(server.storage, "get_api_token_by_hash", lambda _hash: row, raising=False)
    mac = _Mac(server)
    _log_out(server, **{way: "ts_of-a-script"})
    assert _observe() == {} and mac.closed is None
    # The login page takes an API token too.  What it gives back is a login.
    made = httpx.post(server.url + "/v1/api/auth/login", json={"token": "ts_of-a-script"})
    _log_out(server, **{way: made.json()["jwt"]})
    _until(lambda: mac.closed == console.CLOSE_LOGIN)


@pytest.mark.parametrize("way", ["cookie", "header"])
def test_a_login_that_does_not_count_logs_nobody_out(server: _Console, way: str) -> None:
    mac = _Mac(server)
    for token in ("nonsense", _expired()):
        _log_out(server, **{way: token})
    _log_out(server)
    assert _observe() == {} and mac.closed is None


def test_disconnect_holds_until_allowed_again(server: _Console) -> None:
    mac = _Mac(server)
    path = f"/devices/{_device_id()}"
    assert server.http("POST", path + "/disconnect", "bob").status_code == 404
    assert server.http("POST", path + "/disconnect").status_code == 200
    _until(lambda: mac.closed == console.CLOSE_DISCONNECTED)
    with server.socket() as sock:
        sock.send(json.dumps(HELLO))
        with pytest.raises(ConnectionClosed):
            sock.recv(5)
        assert sock.close_code == console.CLOSE_DISCONNECTED
    listed = server.http("GET", "/devices").json()["devices"]
    assert [(d["name"], d["connected"]) for d in listed] == [("My Mac", False)]
    assert server.http("POST", path + "/allow").status_code == 200
    _Mac(server)


# -- requests ------------------------------------------------------------------


def test_a_request_reaches_the_owners_device(server: _Console) -> None:
    mac = _Mac(server, lambda r: ok(r, VIEW))
    assert _observe() == VIEW
    (request,) = mac.requests()
    assert request["session"] == {"id": "ws-ann", "title": "Shopping"}
    assert request["action"] == "observe"
    assert request["params"] == {"app": "com.apple.Calculator", "screenshot": True}
    assert 29000 < request["timeout_ms"] <= 30000


@pytest.mark.parametrize(
    ("ws_id", "user"),
    [("ws-bob", "ann"), ("ws-ann", "bob"), ("ws-bob", "bob"), ("ws-nobody", ""), ("gone", "ann")],
)
def test_nobody_elses_device_is_ever_used(server: _Console, ws_id: str, user: str) -> None:
    mac = _Mac(server)
    client = DeviceClient(ws_id, user)
    assert client.find("computer") is None
    with pytest.raises(DeviceError):
        _observe(ws_id, user)
    assert not mac.requests()


def test_only_nodes_may_ask(server: _Console) -> None:
    mac = _Mac(server)
    body = {"op": "list", "ws_id": "ws-ann", "user_id": "ann"}
    assert server.http("POST", "/_internal/devices", json=body).status_code == 403
    assert not mac.requests()


@pytest.mark.parametrize(
    ("code", "says"), [("stopped", "pressed Stop"), ("stale", "Look again"), ("odd", "hm")]
)
def test_a_refusal_is_explained(server: _Console, code: str, says: str) -> None:
    _Mac(server, lambda r: refused(r, code, "hm"))
    with pytest.raises(DeviceError, match=says) as e:
        _observe()
    assert e.value.code == code


def test_a_device_switched_off_is_not_asked(server: _Console) -> None:
    mac = _Mac(server)
    client = DeviceClient("ws-ann", "ann")
    assert client.offers("computer") and not client.offers("calendar")
    mac.sock.send(json.dumps(STATUS_OFF))
    _until(lambda: not client.list(fresh=True)[0]["enabled"])
    assert client.find("computer") is None
    with pytest.raises(DeviceError, match="switched off"):
        _observe()
    assert not mac.requests()


def test_stop_on_the_mac_ends_what_is_open(server: _Console) -> None:
    _Mac(server, lambda r: {"type": "stopped", "session": r["session"]["id"]})
    with pytest.raises(DeviceError, match="pressed Stop"):
        _observe()


def test_stopping_the_chat_cancels_on_the_device(server: _Console) -> None:
    mac = _Mac(server, lambda r: None)
    cancelled = threading.Event()
    threading.Timer(0.3, cancelled.set).start()
    with pytest.raises(DeviceError) as e:
        _observe(cancelled=cancelled)
    assert e.value.code == "cancelled"
    _until(lambda: {"type": "cancel", "id": mac.requests()[0]["id"]} in mac.seen)


def test_a_lost_connection_ends_the_request(server: _Console) -> None:
    mac = _Mac(server, lambda r: mac.sock.close())
    with pytest.raises(DeviceError) as e:
        _observe()
    assert e.value.code == "disconnected"


def test_one_request_at_a_time(server: _Console) -> None:
    running, most = 0, 0
    lock = threading.Lock()

    def slow(request: dict[str, Any]) -> None:
        def later() -> None:
            nonlocal running
            time.sleep(0.05)
            with lock:
                running -= 1
            mac.sock.send(json.dumps(ok(request, {})))

        nonlocal running, most
        with lock:
            running += 1
            most = max(most, running)
        threading.Thread(target=later, daemon=True).start()

    mac = _Mac(server, slow)
    threads = [threading.Thread(target=_observe) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert len(mac.requests()) == 4 and most == 1


def test_the_most_recently_active_device_is_preferred(server: _Console) -> None:
    _Mac(server)
    _Mac(server, device_id="second", name="Other Mac")
    client = DeviceClient("ws-ann", "ann")
    _observe()
    assert (client.find("computer") or {})["name"] == "My Mac"
    client.request("second", "list_apps", {})
    client.list(fresh=True)
    assert (client.find("computer") or {})["name"] == "Other Mac"


def test_the_socket_takes_nothing_but_results(server: _Console) -> None:
    """Above all no approvals: anything else is ignored."""
    mac = _Mac(server, lambda r: ok(r, VIEW))
    for message in (
        {"type": "approve", "approved": True, "ws_id": "ws-ann"},
        {"type": "request", "id": "1", "action": "observe"},
        {"type": "result", "id": "unknown", "ok": True, "data": {}},
        {"type": "stopped", "session": "ws-bob"},
    ):
        mac.sock.send(json.dumps(message))
    assert _observe() == VIEW
    assert all(m["type"] == "request" for m in mac.seen) and len(mac.seen) == 1


def _internal(server: _Console, **body: Any) -> httpx.Response:
    """What a node, or anybody else with the service secret, can send."""
    body = {"op": "request", "ws_id": "ws-ann", "user_id": "ann", **body}
    return httpx.post(
        server.url + "/v1/api/_internal/devices", json=body, headers=node._headers(), timeout=10
    )


# -- only what was approved ----------------------------------------------------

CLICK = {"capture_id": "cap-1", "ref": "e2"}


def _click(call_id: str = "c1", **params: Any) -> Any:
    client = DeviceClient("ws-ann", "ann")
    return client.request(_device_id(), "click", {**CLICK, **params}, call_id=call_id)


def _grant(server: _Console, approver: str = "ann", action: str = "click") -> None:
    server.storage.grants[("ws-ann", "c1", step_hash(_device_id(), action, CLICK))] = approver


def test_an_approved_step_runs_once_and_is_written_down(server: _Console) -> None:
    mac = _Mac(server)
    _grant(server)
    _click()
    assert len(mac.requests()) == 1
    with pytest.raises(DeviceError, match="nobody approved"):
        _click()
    assert len(mac.requests()) == 1
    assert [(who, what) for who, what, _ in server.storage.audit] == [
        ("ann", "device.act"),
        ("ann", "device.refused"),
    ]
    assert server.storage.audit[0][2] == {
        "device": "My Mac",
        "device_id": _device_id(),
        "action": "click",
        "call_id": "c1",
        "approved": "chat",
    }


def _step(server: _Console, level: str, **extra: Any) -> str:
    """Send a click without a grant; "" when it ran, else the error code."""
    params = {**CLICK, "level": level, **extra}
    body = {"device_id": _device_id(), "action": "click", "params": params, "timeout_ms": 1000}
    answer = _internal(server, **body, request_id=str(time.monotonic_ns())).json()
    return "" if answer["ok"] else str(answer["error"]["code"])


def _check(level: str = "routine") -> None:
    params = {"action": "click", "params": CLICK, "level": level}
    DeviceClient("ws-ann", "ann").request(_device_id(), "check", params)


def test_a_sensitive_step_needs_no_grant_where_the_mac_asks(server: _Console) -> None:
    mac = _Mac(server, approves=True)
    assert _step(server, "sensitive") == ""
    assert mac.requests()[0]["params"]["level"] == "sensitive"
    assert server.storage.audit[0][2]["approved"] == "device"
    assert _step(server, "routine") == "not_approved"
    mac.sock.send(json.dumps({**STATUS_OFF, "enabled": True, "capabilities": ["computer"]}))
    _until(lambda: not DeviceClient("ws-ann", "ann").approves(_device_id()))
    assert _step(server, "sensitive") == "not_approved"  # it no longer asks


def test_on_its_own_is_good_for_the_checked_step_once(server: _Console) -> None:
    said = {"level": "routine", "label": "7", "on_its_own": True}
    _Mac(server, lambda r: ok(r, said if r["action"] == "check" else {}), approves=True)
    assert _step(server, "routine") == "not_approved"
    _check()
    assert _step(server, "routine", ref="e3") == "not_approved"
    assert _step(server, "routine") == ""
    assert server.storage.audit[-1][2]["approved"] == "on its own"
    assert _step(server, "routine") == "not_approved"


def test_a_yes_in_the_chat_uses_up_what_the_check_allowed(server: _Console) -> None:
    said = {"level": "routine", "on_its_own": True}
    _Mac(server, lambda r: ok(r, said if r["action"] == "check" else {}), approves=True)
    _check()
    step = step_hash(_device_id(), "click", {**CLICK, "level": "routine"})
    server.storage.grants[("ws-ann", "", step)] = "ann"
    assert _step(server, "routine") == ""
    assert server.storage.audit[-1][2]["approved"] == "chat"
    assert _step(server, "routine") == "not_approved"


@pytest.mark.parametrize(
    ("asked", "said", "approves"),
    [
        ("routine", {"level": "routine", "on_its_own": False}, True),
        ("routine", {"level": "sensitive", "on_its_own": True}, True),
        ("sensitive", {"level": "routine", "on_its_own": True}, True),
        ("routine", {"level": "routine", "on_its_own": True}, False),
        ("routine", {}, True),
    ],
)
def test_only_the_app_can_let_a_step_through(
    server: _Console, asked: str, said: dict[str, Any], approves: bool
) -> None:
    _Mac(server, lambda r: ok(r, said), approves=approves)
    _check(asked)
    assert _step(server, "routine") == "not_approved"


@pytest.mark.parametrize(
    "case", ["none", "other call", "other element", "bob", "type", "key", "brand_new"]
)
def test_a_step_nobody_approved_never_reaches_the_device(server: _Console, case: str) -> None:
    mac = _Mac(server)
    if case != "none":
        _grant(server, approver="bob" if case == "bob" else "ann")
    action = case if case in ("type", "key", "brand_new") else "click"
    params = {**CLICK, "ref": "e3"} if case == "other element" else CLICK
    call_id = "c2" if case == "other call" else "c1"
    body = {"device_id": _device_id(), "action": action, "params": params, "call_id": call_id}
    answer = _internal(server, **body, request_id="r1", timeout_ms=1000).json()
    assert answer["error"]["code"] == "not_approved"
    assert not mac.requests()


# -- nothing happens later -----------------------------------------------------


def _observe_quietly(timeout: float) -> None:
    with contextlib.suppress(DeviceError):
        _observe(timeout=timeout)


def _busy_mac(server: _Console) -> tuple[_Mac, threading.Thread]:
    """A Mac that takes its first request and does not answer it."""
    mac = _Mac(server, lambda r: None)
    first = threading.Thread(target=_observe_quietly, args=(2,))
    first.start()
    _until(lambda: len(mac.requests()) == 1)
    return mac, first


def test_waiting_for_a_turn_counts_against_the_time(server: _Console) -> None:
    mac, first = _busy_mac(server)
    began = time.monotonic()
    with pytest.raises(DeviceError, match="nothing was done") as e:
        _observe(timeout=0.3)
    assert e.value.code == "busy" and time.monotonic() - began < 1.5
    first.join(10)
    time.sleep(0.2)
    assert len(mac.requests()) == 1


def test_a_device_gets_only_the_time_that_is_left(server: _Console) -> None:
    mac, first = _busy_mac(server)
    second = threading.Thread(target=_observe_quietly, args=(3,))
    second.start()
    time.sleep(0.5)
    mac.sock.send(json.dumps(ok(mac.requests()[0], {})))
    _until(lambda: len(mac.requests()) == 2)
    assert mac.requests()[1]["timeout_ms"] < 2700
    mac.sock.send(json.dumps(refused(mac.requests()[1], "failed")))
    first.join(10)
    second.join(10)


def _calculator(request: dict[str, Any]) -> dict[str, Any]:
    """A Mac whose refs change with every look."""
    _calculator.count += 1  # type: ignore[attr-defined]
    n = _calculator.count  # type: ignore[attr-defined]
    buttons = [{"ref": f"r{n}-{b}", "role": "button", "name": b} for b in ("1", "2")]
    return ok(request, {**VIEW, "capture_id": f"cap{n}", "elements": buttons})


def _approved(server: _Console, *names: str) -> list[dict[str, Any]]:
    """Look, and approve a click on each of *names*."""
    _calculator.count = 0  # type: ignore[attr-defined]
    _observe()
    view = _calculator({"id": "x"})["data"]
    _calculator.count = 1  # type: ignore[attr-defined]
    raw = [{"action": "click", "ref": f"r2-{name}"} for name in names]
    steps = [{"step": s.params} for s in plan_steps(raw, view, vision=False)]
    for step in steps:
        server.storage.grants[("ws-ann", "c1", step_hash(_device_id(), "click", step))] = "ann"
    return steps


def _do(step: dict[str, Any]) -> dict[str, Any]:
    return DeviceClient("ws-ann", "ann").request(_device_id(), "click", step, call_id="c1")


def test_approved_steps_find_their_target_in_each_new_window(server: _Console) -> None:
    mac = _Mac(server, _calculator, approves=True)
    for step in _approved(server, "1", "1", "2"):
        _do(step)
    clicks = [r["params"] for r in mac.requests()[1:]]
    assert [(c["capture_id"], c["ref"]) for c in clicks] == [
        ("cap1", "r1-1"),
        ("cap2", "r2-1"),
        ("cap3", "r3-2"),
    ]
    # The Mac gets a plain click, as in the protocol.
    assert set(clicks[0]) == {"capture_id", "ref", "button", "count", "screenshot", "level"}


def test_pebbles_own_judgement_of_a_step_reaches_the_mac(server: _Console) -> None:
    def pay(request: dict[str, Any]) -> dict[str, Any]:
        buttons = [{"ref": "r", "role": "button", "name": "Pay now"}, VIEW["elements"][0]]
        return ok(request, {**VIEW, "elements": buttons})

    mac = _Mac(server, pay, approves=True)
    _observe()
    raw = [{"action": "click", "ref": "r"}, {"action": "key", "keys": "tab"}]
    step = {"step": plan_steps(raw, pay({"id": "x"})["data"], vision=False)[0].params}
    server.storage.grants[("ws-ann", "c1", step_hash(_device_id(), "click", step))] = "ann"
    _do(step)
    sent = mac.requests()[-1]["params"]
    assert sent["level"] == "sensitive" and "Pay now" in sent["reason"]


def test_claiming_to_be_sensitive_opens_nothing(server: _Console) -> None:
    """Only a single step goes to the Mac on that word, which then asks itself."""
    mac = _Mac(server, _calculator, approves=True)
    step = _approved(server, "1", "1")[0]
    server.storage.grants.clear()
    for claim in ({**step, "level": "sensitive"}, {"step": {**step["step"], "level": "sensitive"}}):
        with pytest.raises(DeviceError, match="nobody approved"):
            _do(claim)
    for action in ("calendar_delete", "reminder_complete"):
        with pytest.raises(DeviceError, match="nobody approved"):
            params = {"id": "e", "level": "sensitive"}
            DeviceClient("ws-ann", "ann").request(_device_id(), action, params, call_id="c1")
    assert len(mac.requests()) == 1


def test_steps_need_a_mac_that_judges_them(server: _Console) -> None:
    mac = _Mac(server, _calculator)
    step = _approved(server, "1", "1")[0]
    with pytest.raises(DeviceError, match="does not judge"):
        _do(step)
    assert len(mac.requests()) == 1


def test_only_steps_go_the_way_of_steps(server: _Console) -> None:
    mac = _Mac(server, _calculator, approves=True)
    step = _approved(server, "1", "1")[0]
    for action in ("open", "observe", "calendar_delete", "end"):
        server.storage.grants[("ws-ann", "c1", step_hash(_device_id(), action, step))] = "ann"
        with pytest.raises(DeviceError, match="not a step"):
            DeviceClient("ws-ann", "ann").request(_device_id(), action, step, call_id="c1")
    assert len(mac.requests()) == 1


def test_a_window_is_good_for_one_step(server: _Console) -> None:
    mac = _Mac(server, _calculator, approves=True)
    steps = _approved(server, "1", "1", "2")
    mac.answer = lambda r: refused(r, "failed")
    with pytest.raises(DeviceError):
        _do(steps[0])
    with pytest.raises(DeviceError, match="not known"):
        _do(steps[1])
    assert len(mac.requests()) == 2


def test_the_console_remembers_only_so_many_windows() -> None:
    device = console.Device(MagicMock(), "ann", HELLO)
    for n in range(console.MAX_VIEWS + 5):
        device.keep_view(f"ws-{n}", {**VIEW, "capture_id": str(n)})
    assert device.view("ws-4") is None and len(device._views) == console.MAX_VIEWS
    kept = device.view("ws-5")
    assert kept and kept["capture_id"] == "5" and "screenshot" not in kept


def test_touch_id_is_asked_about_for_the_right_device(monkeypatch: pytest.MonkeyPatch) -> None:
    client = DeviceClient("ws-ann", "ann")
    rows = [{"device_id": "a", "approves": True}, {"device_id": "b", "approves": False}]
    monkeypatch.setattr(client, "list", lambda fresh=False: rows)
    assert client.approves("a") and not client.approves("b") and not client.approves("c")


def test_the_log_names_the_app_and_the_step(server: _Console) -> None:
    _Mac(server, _calculator, approves=True)
    for step in _approved(server, "1", "2"):
        _do(step)
    rows = [d for _, what, d in server.storage.audit if what == "device.act"]
    assert [(d["app"], d["step"], d["steps"]) for d in rows] == [
        (VIEW["app"], n, 2) for n in (1, 2)
    ]
    params = {"app": "com.apple.Notes", "text": "secret"}
    server.storage.grants[("ws-ann", "c1", step_hash(_device_id(), "open", params))] = "ann"
    DeviceClient("ws-ann", "ann").request(_device_id(), "open", params, call_id="c1")
    detail = server.storage.audit[-1][2]
    assert detail["app"] == "com.apple.Notes" and "secret" not in str(detail)


def test_an_approved_step_is_good_for_nothing_else(server: _Console) -> None:
    mac = _Mac(server, _calculator, approves=True)
    step = _approved(server, "1", "1")[0]
    other = {"step": {**step["step"], "name": "2"}}
    for wrong in (other, {"step": {**step["step"], "n": 3}}):
        with pytest.raises(DeviceError, match="nobody approved"):
            _do(wrong)
    _do(step)
    with pytest.raises(DeviceError, match="nobody approved"):
        _do(step)
    assert len(mac.requests()) == 2


def test_a_step_that_fits_nowhere_is_not_sent(server: _Console) -> None:
    mac = _Mac(server, _calculator, approves=True)
    steps = _approved(server, "1", "2")
    mac.answer = lambda r: ok(r, {**VIEW, "window": "Save?", "capture_id": "x"})
    _do(steps[0])
    with pytest.raises(DeviceError, match="another window") as e:
        _do(steps[1])
    assert e.value.undone and len(mac.requests()) == 2
    for bad in ({"step": 5}, {"step": {}}):
        with pytest.raises(DeviceError):
            _do(bad)
    assert len(mac.requests()) == 2


def test_a_step_needs_the_window_of_its_own_chat(server: _Console) -> None:
    server.storage.chats["ws-2"] = {"user_id": "ann"}
    _Mac(server, _calculator, approves=True)
    step = _approved(server, "1", "1")[0]
    with pytest.raises(DeviceError, match="not known"):
        DeviceClient("ws-2", "ann").request(_device_id(), "click", step, call_id="c1")


def test_the_model_learns_what_a_mac_is_missing(server: _Console) -> None:
    client = DeviceClient("ws-ann", "ann")
    assert not client.offers("computer") and "no Mac is connected" in client.why_not_computer()
    mac = _Mac(server)

    def after(**status: Any) -> str:
        mac.sock.send(json.dumps({**STATUS_OFF, **status}))
        time.sleep(0.1)
        assert client.find("computer") is None and client.offers("computer")
        return client.why_not_computer()

    assert "My Mac is connected, but computer use is switched off" in after()
    said = after(enabled=True, permissions={"screen": True, "accessibility": False})
    assert "Accessibility" in said and "Screen Recording" not in said and 'with "-"' in said
    said = after(enabled=True, permissions={"screen": False, "accessibility": False})
    assert "Accessibility and Screen Recording" in said
    # Both permissions are there, and the calendar is on without computer use.
    said = after(enabled=True, capabilities=["calendar"])
    assert "computer use is switched off or stopped there" in said
    assert client.list(fresh=True)[0]["permissions"] == {"screen": True, "accessibility": True}


def test_a_phone_does_not_bring_the_computer_tool(server: _Console) -> None:
    _Mac(server, platform="ios", capabilities=["calendar"])
    assert not DeviceClient("ws-ann", "ann").offers("computer")


def test_a_lost_device_list_is_a_warning_once(monkeypatch: pytest.MonkeyPatch) -> None:
    from pebble.core import devices

    said: list[str] = []
    monkeypatch.setattr(devices.log, "warning", lambda *a, **k: said.append(k["error"]))
    monkeypatch.setattr(devices, "_console_url", lambda: "")
    client = DeviceClient("ws-ann", "ann")
    client.list(fresh=True)
    client.list(fresh=True)
    assert len(said) == 1 and "no console is running" in said[0]


def test_a_grant_names_the_device(server: _Console) -> None:
    mac = _Mac(server)
    server.storage.grants[("ws-ann", "c1", step_hash("another Mac", "click", CLICK))] = "ann"
    with pytest.raises(DeviceError, match="nobody approved"):
        _click()
    assert not mac.requests()


def test_looking_is_written_down(server: _Console) -> None:
    _Mac(server)
    _observe()
    who, what, detail = server.storage.audit[0]
    assert (who, what, detail["app"]) == ("ann", "device.look", "com.apple.Calculator")


@pytest.mark.parametrize(
    "action", ["calendar_list", "calendar_events", "reminder_lists", "reminder_items"]
)
def test_reading_the_calendar_is_written_down(server: _Console, action: str) -> None:
    _Mac(server)
    DeviceClient("ws-ann", "ann").request(_device_id(), action, {"query": "secret"})
    who, what, detail = server.storage.audit[0]
    assert (who, what, detail["action"]) == ("ann", "device.look", action)
    assert "secret" not in str(detail)


def test_the_client_finds_only_the_device_it_was_asked_for(
    server: _Console, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = DeviceClient("ws-ann", "ann")
    rows = [
        {"device_id": "mac", "capabilities": ["computer", "calendar"]},
        {"device_id": "phone", "capabilities": ["calendar"]},
    ]
    monkeypatch.setattr(client, "list", lambda fresh=False: rows)
    assert (client.find("calendar") or {})["device_id"] == "mac"
    assert (client.find("calendar", "phone") or {})["device_id"] == "phone"
    assert client.find("calendar", "gone") is None
    assert client.find("computer", "phone") is None


def test_an_error_says_whether_the_device_got_the_request(server: _Console) -> None:
    def undone(device_id: str, timeout: float = 5) -> bool:
        with pytest.raises(DeviceError) as e:
            DeviceClient("ws-ann", "ann").request(device_id, "observe", {}, timeout=timeout)
        return e.value.undone

    assert undone("never connected")
    mac = _Mac(server, lambda r: refused(r, "failed"))
    assert not undone(_device_id())
    mac.sock.close()
    _until(lambda: not DeviceClient("ws-ann", "ann").list())
    mac, first = _busy_mac(server)
    assert undone(_device_id(), timeout=0.3)  # still waiting for its turn
    first.join(10)
    assert not undone(_device_id(), timeout=0.3)  # sent, and no answer


def test_a_device_that_is_off_was_not_asked(server: _Console) -> None:
    mac = _Mac(server, enabled=False, capabilities=[])
    with pytest.raises(DeviceError) as e:
        _click()
    assert e.value.code == "off" and e.value.undone and not mac.requests()


def test_nothing_is_sent_when_the_time_is_up(
    server: _Console, monkeypatch: pytest.MonkeyPatch
) -> None:
    mac = _Mac(server)
    device_id = _device_id()

    def slow(self: Any) -> bool:
        time.sleep(0.4)
        return True

    monkeypatch.setattr(console.Device, "login_ok", slow)
    with pytest.raises(DeviceError) as e:
        DeviceClient("ws-ann", "ann").request(device_id, "observe", {}, timeout=0.2)
    assert e.value.code == "busy" and e.value.undone and not mac.requests()


def test_one_chat_cannot_call_off_anothers_request(server: _Console) -> None:
    server.storage.chats["ws-2"] = {"user_id": "ann"}
    mac, first = _busy_mac(server)
    request_id = mac.requests()[0]["id"]
    _internal(server, op="cancel", ws_id="ws-2", request_id=request_id)
    time.sleep(0.1)
    assert first.is_alive() and not any(m["type"] == "cancel" for m in mac.seen)
    _internal(server, op="cancel", request_id=request_id)
    first.join(5)
    # The answer can be back before the Mac has read this.
    _until(lambda: {"type": "cancel", "id": request_id} in mac.seen)


def test_a_request_id_runs_only_once_at_a_time(server: _Console) -> None:
    mac, first = _busy_mac(server)
    body = {"device_id": _device_id(), "action": "observe", "params": {}, "timeout_ms": 1000}
    answer = _internal(server, **body, request_id=mac.requests()[0]["id"]).json()
    assert answer["error"]["message"] == "this request is already running"
    mac.sock.send(json.dumps(ok(mac.requests()[0], {})))
    first.join(5)
    assert len(mac.requests()) == 1


def test_a_silent_device_is_given_up_and_told(server: _Console) -> None:
    mac = _Mac(server, lambda r: None)
    body = {"device_id": _device_id(), "action": "observe", "params": {}}
    began = time.monotonic()
    answer = _internal(server, **body, request_id="r1", timeout_ms=100).json()
    assert answer["error"]["code"] == "timeout" and time.monotonic() - began < 6
    _until(lambda: {"type": "cancel", "id": "r1"} in mac.seen)


def test_a_stopped_request_in_the_queue_is_never_sent(server: _Console) -> None:
    mac, first = _busy_mac(server)
    cancelled = threading.Event()
    threading.Timer(0.2, cancelled.set).start()
    with pytest.raises(DeviceError) as e:
        _observe(cancelled=cancelled)
    assert e.value.code == "cancelled"
    mac.sock.send(json.dumps(ok(mac.requests()[0], {})))
    first.join(10)
    time.sleep(0.2)
    assert len(mac.requests()) == 1


def test_a_cancel_that_overtakes_its_request_still_counts(server: _Console) -> None:
    mac = _Mac(server)
    assert _internal(server, op="cancel", request_id="r1").json() == {"ok": True}
    body = {"device_id": _device_id(), "action": "observe", "params": {}, "timeout_ms": 1000}
    assert _internal(server, **body, request_id="r1").json()["error"]["code"] == "cancelled"
    assert _internal(server, **body, request_id="r2").json()["ok"] is True
    assert len(mac.requests()) == 1


def test_a_node_that_gets_no_answer_calls_it_off(
    server: _Console, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[tuple[str, Any]] = []

    def post(self: Any, op: str, timeout: float, **body: Any) -> dict[str, Any]:
        sent.append((op, body.get("request_id")))
        if op == "request":
            raise DeviceError("disconnected", "ReadTimeout")
        return {}

    monkeypatch.setattr(DeviceClient, "_post", post)
    with pytest.raises(DeviceError):
        _observe()
    assert [op for op, _ in sent] == ["request", "cancel"] and sent[0][1] == sent[1][1]


def test_only_so_many_requests_wait(server: _Console, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(console, "MAX_WAITING", 1)
    mac, first = _busy_mac(server)
    with pytest.raises(DeviceError, match="too many requests") as e:
        _observe()
    assert e.value.code == "busy"
    mac.sock.send(json.dumps(ok(mac.requests()[0], {})))
    first.join(10)


@pytest.mark.parametrize("timeout_ms", [0, -1, 180_001, "5", None, 1.5])
def test_the_time_a_node_may_ask_for_is_bounded(server: _Console, timeout_ms: Any) -> None:
    mac = _Mac(server)
    body = {"device_id": _device_id(), "action": "observe", "params": {}, "request_id": "r"}
    assert _internal(server, **body, timeout_ms=timeout_ms).status_code == 400
    assert not mac.requests()


def test_the_real_console_has_the_routes(storage: Any) -> None:
    from unittest.mock import MagicMock

    from starlette.testclient import TestClient

    from pebble.console.server import create_app

    app = create_app(collector=MagicMock(), jwt_secret=_SECRET)
    app.state.auth_storage = storage
    storage.register_workstream("ws-ann", user_id="ann")

    def ask(user: str, scopes: str) -> Any:
        token = {"Authorization": f"Bearer {_token(user, scopes)}"}
        body = {"op": "list", "ws_id": "ws-ann", "user_id": "ann"}
        return client.post("/v1/api/_internal/devices", json=body, headers=token)

    client = TestClient(app, raise_server_exceptions=False)
    assert ask("system", "service").json() == {"ok": True, "devices": []}
    assert ask("ann", "read write approve").status_code == 403
    assert client.post("/v1/api/_internal/devices", json={}).status_code == 401
    mine = {"Authorization": f"Bearer {_token()}"}
    assert client.get("/v1/api/devices", headers=mine).json() == {"devices": []}
    storage.create_user("ann", "ann", "Ann", "x")
    storage.create_role("r", "r", "R", "read,write", False)
    storage.assign_role("ann", "r", "test")
    cookie = {"Cookie": f"{AUTH_COOKIE_CONSOLE}={_token()}"}
    with client.websocket_connect("/v1/api/devices/connect", headers=cookie) as sock:
        sock.send_json(HELLO)
        assert sock.receive_json() == {"type": "welcome", "protocol": 1}
        assert [d["name"] for d in client.get("/v1/api/devices", headers=mine).json()["devices"]]


def test_a_grant_is_good_once_and_not_for_long(storage: Any) -> None:
    storage.add_device_grant("ws", "c", "step", "ann")
    storage.add_device_grant("ws", "c", "step", "ann")  # approved again
    assert storage.take_device_grant("ws", "c", "other", 60) == ""
    assert storage.take_device_grant("ws", "c", "step", 60) == "ann"
    assert storage.take_device_grant("ws", "c", "step", 60) == ""
    storage.add_device_grant("ws", "c", "step", "ann")
    assert storage.take_device_grant("ws", "c", "step", -1) == ""


def test_no_console_means_no_devices(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(node, "_console_url", lambda: "")
    client = DeviceClient("ws-ann", "ann")
    assert client.list() == []
    with pytest.raises(DeviceError, match="no console"):
        client.request("x", "observe", {})


@pytest.mark.parametrize(
    ("error", "undone"),
    [
        (httpx.ReadTimeout("x"), False),
        (httpx.ReadError("x"), False),
        (httpx.ConnectError("x"), True),
    ],
)
def test_a_lost_answer_does_not_mean_nothing_was_done(
    monkeypatch: pytest.MonkeyPatch, error: Exception, undone: bool
) -> None:
    def post(*a: Any, **k: Any) -> Any:
        raise error

    monkeypatch.setattr(node, "_console_url", lambda: "http://console")
    monkeypatch.setattr(node, "_headers", dict)
    monkeypatch.setattr(node.httpx, "post", post)
    with pytest.raises(DeviceError) as e:
        DeviceClient("ws-ann", "ann").request("x", "click", {})
    assert e.value.undone is undone


# -- steps that run without a card ----------------------------------------------


def _mode(server: _Console, mode: str) -> None:
    armed = {"full_access": "1", "full_access_by": "ann"}
    server.storage.config = armed if mode == "full" else {"approval_mode": mode}


@pytest.mark.parametrize("mode", ["", "ask", "auto", "full"])
@pytest.mark.parametrize(
    "said", [{}, {"auto": True}, {"on_its_own": True}, {"level": "sensitive", "auto": True}]
)
def test_the_console_knows_the_table_itself(
    server: _Console, mode: str, said: dict[str, Any]
) -> None:
    """Whatever the node claims, the app's own answer and the chat's mode count."""
    says = {"level": "routine", **said}
    _Mac(server, lambda r: ok(r, says if r["action"] == "check" else {}), approves=True)
    _mode(server, mode)
    routine = says["level"] == "routine"
    _check()
    plain = _step(server, "routine") == ""
    assert plain is (routine and (mode == "full" or "on_its_own" in said))
    _check()
    claimed = _step(server, "routine", auto=True) == ""
    assert claimed is (routine and mode == "auto" and "auto" in said)
    if claimed:
        assert server.storage.audit[-1][2]["approved"] == "auto"
        assert _step(server, "routine", auto=True) == "not_approved"  # once


def test_auto_ends_when_the_chat_is_switched_back(server: _Console) -> None:
    says = {"level": "routine", "auto": True}
    _Mac(server, lambda r: ok(r, says if r["action"] == "check" else {}), approves=True)
    _mode(server, "auto")
    _check()
    _mode(server, "ask")
    assert _step(server, "routine", auto=True) == "not_approved"


def test_a_check_ends_when_the_mac_stops_asking(server: _Console) -> None:
    says = {"level": "routine", "on_its_own": True}
    mac = _Mac(server, lambda r: ok(r, says if r["action"] == "check" else {}), approves=True)
    _check()
    mac.sock.send(json.dumps({**STATUS_OFF, "enabled": True, "capabilities": ["computer"]}))
    _until(lambda: not DeviceClient("ws-ann", "ann").approves(_device_id()))
    assert _step(server, "routine") == "not_approved"


def test_a_check_does_not_count_for_ever(server: _Console, monkeypatch: pytest.MonkeyPatch) -> None:
    says = {"level": "routine", "on_its_own": True}
    _Mac(server, lambda r: ok(r, says if r["action"] == "check" else {}), approves=True)
    monkeypatch.setattr(console, "GRANT_SECONDS", -1)
    _check()
    assert _step(server, "routine") == "not_approved"


def test_a_list_runs_without_a_card_only_with_full_access(server: _Console) -> None:
    mac = _Mac(server, _calculator, approves=True)
    steps = _approved(server, "1", "1")
    server.storage.grants.clear()
    for mode in ("", "ask", "auto"):
        _mode(server, mode)
        with pytest.raises(DeviceError, match="nobody approved"):
            _do(steps[0])
    _mode(server, "full")
    _do(steps[0])
    assert server.storage.audit[-1][2]["approved"] == "full access"
    assert len(mac.requests()) == 2


@pytest.mark.parametrize(
    ("action", "auto"),
    [
        ("calendar_create", True),
        ("reminder_create", True),
        ("calendar_update", False),
        ("calendar_delete", False),
        ("reminder_complete", False),
    ],
)
def test_only_new_entries_run_in_auto(server: _Console, action: str, auto: bool) -> None:
    _Mac(server, lambda r: ok(r, {}), approves=True)
    body = {"device_id": _device_id(), "action": action, "params": {}, "timeout_ms": 1000}
    for mode in ("", "ask", "full", "auto"):
        _mode(server, mode)
        answer = _internal(server, **body, request_id=mode or "none").json()
        assert answer["ok"] is (auto and mode == "auto"), (mode, answer)


# -- where the owner is --------------------------------------------------------

LOCATION = ("location_get", "places_search")


def _locate(call_id: str = "c1", action: str = "location_get", ws_id: str = "ws-ann") -> Any:
    client = DeviceClient(ws_id, "ann")
    return client.request(_device_id(), action, {"query": "secret"}, call_id=call_id)


def _yes(server: _Console, ws_id: str = "ws-ann") -> None:
    step = step_hash(_device_id(), "location_get", {"query": "secret"})
    server.storage.grants[(ws_id, "c1", step)] = "ann"


def _asked(ws_id: str = "ws-ann", action: str = "location_get") -> bool:
    """Whether the console wants a yes first."""
    try:
        _locate("another", action, ws_id)
    except DeviceError as e:
        assert e.code == "not_approved" and e.undone
        return True
    return False


def test_one_yes_lets_the_chat_look_at_the_location_for_a_day(
    server: _Console, monkeypatch: pytest.MonkeyPatch
) -> None:
    server.storage.chats["ws-ann2"] = {"user_id": "ann"}
    phone = _Mac(server)
    assert all(_asked(action=a) for a in LOCATION) and not phone.requests()
    _yes(server)
    _locate()
    assert not any(_asked(action=a) for a in LOCATION)
    assert _asked("ws-ann2")
    how = [detail["approved"] for _, _, detail in server.storage.audit]
    assert how == ["", "", "chat", *["earlier in this chat"] * 2, ""]
    assert "secret" not in str(server.storage.audit)
    now = time.monotonic()
    later = types.SimpleNamespace(monotonic=lambda: now + LOCATION_SECONDS + 1, time=time.time)
    monkeypatch.setattr(console, "time", later)
    assert _asked()


def test_a_yes_for_something_else_is_none_for_the_location(server: _Console) -> None:
    _Mac(server)
    _grant(server)
    _click()
    assert _asked()


def test_sending_the_phone_away_or_logging_out_takes_the_yes_back(server: _Console) -> None:
    def disconnect() -> None:
        server.http("POST", f"/devices/{_device_id()}/disconnect")

    ways = {
        "disconnect": disconnect,
        "cookie": lambda: _log_out(server, cookie=_token()),
        "header": lambda: _log_out(server, header=_token()),
    }
    for how, go in ways.items():
        phone = _Mac(server)
        _yes(server)
        _locate()
        assert not _asked()
        go()
        _until(lambda phone=phone: phone.closed is not None)
        server.http("POST", f"/devices/{_device_id()}/allow")
        _Mac(server)
        assert _asked(), how
        server.http("POST", f"/devices/{_device_id()}/disconnect")
        server.http("POST", f"/devices/{_device_id()}/allow")


def test_only_full_access_answers_for_the_location(server: _Console) -> None:
    _Mac(server)
    for mode in ("", "ask", "auto", "full", "ask"):
        _mode(server, mode)
        assert _asked() is (mode != "full"), mode


def test_the_phone_can_offer_its_location(server: _Console) -> None:
    _Mac(server, capabilities=["location", "teleport"])
    assert DeviceClient("ws-ann", "ann").list()[0]["capabilities"] == ["location"]
