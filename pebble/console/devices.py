"""Devices: the owner's Mac or iPhone, connected to pebble over a WebSocket.

The app on the device opens the connection (``docs/devices.md``) and logs in
with its console cookie.  A device belongs to that user.  Nodes reach it through
the console, naming a chat: the console looks up who owns the chat, so a node
cannot ask for somebody else's device.  Everything here lives in memory and on
the event loop; a device that lost its connection simply connects again.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections import deque
from typing import TYPE_CHECKING, Any

from starlette.responses import JSONResponse, Response
from starlette.websockets import WebSocketDisconnect

from pebble.core import approval_mode, computer, full_access
from pebble.core.audit import record_audit
from pebble.core.auth import (
    AUTH_COOKIE_CONSOLE,
    JWT_AUD_CONSOLE,
    authenticate_websocket,
    login_user_ids,
)
from pebble.core.devices import (
    AUTO_ACTIONS,
    CAPABILITIES,
    GRANT_SECONDS,
    LOCATION_ACTIONS,
    LOCATION_SECONDS,
    LOOK_ACTIONS,
    PROTOCOL,
    DeviceError,
    step_hash,
)
from pebble.core.log import get_logger
from pebble.core.web_helpers import auth_user_id, read_json_or_400

if TYPE_CHECKING:
    from starlette.requests import Request
    from starlette.websockets import WebSocket

log = get_logger(__name__)

MAX_DEVICES = 5  # per user
MAX_WAITING = 8  # requests queued for one device
MAX_VIEWS = 50
MAX_CHECKED = 100
# Actions that are answered with a window.
_WINDOWS = ("observe", "open", *computer.STEP_ACTIONS)
# Looks that show what is the owner's own.  Written to the audit log.
_READS = ("observe", "calendar_list", "calendar_events", "reminder_lists", "reminder_items")
MAX_FRAME = 8 * 1024 * 1024  # a screenshot with its elements
MAX_TIMEOUT_MS = 180_000
HELLO_SECONDS = 10.0
LOGIN_CHECK_SECONDS = 30.0
SEND_SECONDS = 10.0

# Close codes the apps act on, see docs/devices.md.
CLOSE_REPLACED = 4000
CLOSE_LOGIN = 4001
CLOSE_DISCONNECTED = 4003
CLOSE_LIMIT = 4008


def _clean(value: Any, limit: int = 100) -> str:
    """One printable line of *value*; device text ends up in approvals."""
    text = value if isinstance(value, str) else ""
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())[:limit]


class Device:
    """One live connection."""

    def __init__(self, websocket: WebSocket, user_id: str, hello: dict[str, Any]) -> None:
        self.websocket = websocket
        self.user_id = user_id
        self.id = _clean(hello.get("device_id"))
        self.name = _clean(hello.get("name")) or "Unnamed device"
        self.platform = _clean(hello.get("platform"), 20)
        self.last_active = time.time()
        self.enabled = False
        self.approves = False
        self.permissions: dict[str, bool] = {}
        # chat -> the window as last sent to it, for steps that name their target
        self._views: dict[str, dict[str, Any]] = {}
        # Steps the app itself just called routine: (chat, step) -> its answer.
        self.checked: dict[tuple[str, str], dict[str, Any]] = {}
        self.capabilities: list[str] = []
        self.status(hello)
        # Requests run one at a time, in order.
        self._turn = asyncio.Lock()
        self._waiting = 0
        # request id -> (chat, answer)
        self._open: dict[str, tuple[str, asyncio.Future[dict[str, Any]]]] = {}

    def status(self, message: dict[str, Any]) -> None:
        offered = message.get("capabilities")
        self.enabled = message.get("enabled") is True
        self.approves = message.get("approves") is True
        given = message.get("permissions")
        self.permissions = {
            _clean(k, 30): v
            for k, v in list(given.items() if isinstance(given, dict) else [])[:10]
            if isinstance(v, bool)
        }
        self.capabilities = [
            c for c in CAPABILITIES if isinstance(offered, list) and c in offered and self.enabled
        ]

    def describe(self) -> dict[str, Any]:
        return {
            "device_id": self.id,
            "name": self.name,
            "platform": self.platform,
            "enabled": self.enabled,
            "capabilities": self.capabilities,
            "approves": self.approves,
            "permissions": self.permissions,
            "last_active": self.last_active,
            "connected": True,
        }

    def login_ok(self) -> bool:
        """Whether the login this connection was opened with still holds.

        Blocking (storage).  Any doubt is a no: the app connects again with the
        cookie it has now.
        """
        try:
            if not authenticate_websocket(
                self.websocket, audience=JWT_AUD_CONSOLE, cookie_name=AUTH_COOKIE_CONSOLE
            ):
                return False
            storage = self.websocket.app.state.auth_storage
            # Empty for a deleted user too; a refresh is refused the same way.
            return bool(storage.get_user_permissions(self.user_id))
        except Exception:
            log.warning("devices.login_check_failed", exc_info=True)
            return False

    async def send(self, message: dict[str, Any]) -> None:
        async with asyncio.timeout(SEND_SECONDS):
            await self.websocket.send_text(json.dumps(message))

    async def close(self, code: int) -> None:
        self.fail_open("disconnected", "the device was disconnected")
        with contextlib.suppress(Exception):
            async with asyncio.timeout(SEND_SECONDS):
                await self.websocket.close(code)

    async def request(
        self,
        request_id: str,
        session: dict[str, str],
        action: str,
        params: dict[str, Any],
        deadline: float,
    ) -> dict[str, Any]:
        """Send one request and return its data, or raise :class:`DeviceError`.

        *deadline* is loop time.  A request still waiting for its turn by then is
        never sent, and the device gets only the time that is left.
        """
        if self._waiting >= MAX_WAITING:
            raise DeviceError("busy", "too many requests are waiting for this device", undone=True)
        if request_id in self._open:
            raise DeviceError("failed", "this request is already running")
        sent = False
        loop = asyncio.get_running_loop()
        answer: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._open[request_id] = (session["id"], answer)
        self._waiting += 1
        try:
            try:
                async with asyncio.timeout_at(deadline):
                    await self._turn.acquire()
            except TimeoutError:
                self._fail(answer, "busy", "")
                return self._data(answer.result())
            try:
                if not answer.done() and not await asyncio.to_thread(self.login_ok):
                    await self.close(CLOSE_LOGIN)
                left = deadline - loop.time()
                if left <= 0:
                    self._fail(answer, "busy", "")
                if not answer.done():
                    self.last_active = time.time()
                    sent = True
                    try:
                        await self.send(
                            {
                                "type": "request",
                                "id": request_id,
                                "session": session,
                                "action": action,
                                "params": params,
                                "timeout_ms": max(1, int(left * 1000)),
                            }
                        )
                        # The device answers "timeout" itself; this is for one that cannot.
                        await asyncio.wait({answer}, timeout=left + 3)
                        if not answer.done():
                            await self.cancel(request_id)
                            raise DeviceError("timeout", "the device did not answer in time")
                    except (TimeoutError, RuntimeError, WebSocketDisconnect):
                        await self.close(1011)
                return self._data(answer.result())
            finally:
                self._turn.release()
        except DeviceError as e:
            e.undone = not sent
            raise
        finally:
            self._waiting -= 1
            self._open.pop(request_id, None)

    @staticmethod
    def _data(result: dict[str, Any]) -> dict[str, Any]:
        if result.get("ok") is True:
            data = result.get("data")
            return data if isinstance(data, dict) else {}
        error = result.get("error")
        error = error if isinstance(error, dict) else {}
        raise DeviceError(
            _clean(error.get("code"), 30) or "failed", _clean(error.get("message"), 300)
        )

    def view(self, ws_id: str) -> dict[str, Any] | None:
        return self._views.get(ws_id)

    def keep_view(self, ws_id: str, data: dict[str, Any] | None) -> None:
        """Remember a window for the next step, or forget the one before."""
        self._views.pop(ws_id, None)
        if data and data.get("capture_id"):
            if len(self._views) >= MAX_VIEWS:
                self._views.pop(next(iter(self._views)))
            self._views[ws_id] = {k: v for k, v in data.items() if k != "screenshot"}

    async def cancel(self, request_id: str) -> None:
        with contextlib.suppress(TimeoutError, RuntimeError, WebSocketDisconnect):
            await self.send({"type": "cancel", "id": request_id})

    async def give_up(self, ws_id: str, request_id: str) -> None:
        """The chat no longer waits for this one."""
        session_id, answer = self._open.get(request_id, ("", None))
        if answer is not None and session_id == ws_id and not answer.done():
            self._fail(answer, "cancelled", "the chat was stopped")
            await self.cancel(request_id)

    def fail_open(self, code: str, message: str, session_id: str | None = None) -> None:
        for owner, answer in self._open.values():
            if session_id in (None, owner):
                self._fail(answer, code, message)

    @staticmethod
    def _fail(answer: asyncio.Future[dict[str, Any]], code: str, message: str) -> None:
        if not answer.done():
            answer.set_result({"ok": False, "error": {"code": code, "message": message}})

    def receive(self, message: dict[str, Any]) -> None:
        kind = message.get("type")
        if kind == "status":
            self.status(message)
        elif kind == "result":
            _, answer = self._open.get(str(message.get("id")), ("", None))
            if answer is not None and not answer.done():
                self.last_active = time.time()
                answer.set_result(message)
        elif kind == "stopped":
            self.fail_open("stopped", "", str(message.get("session")))


class DeviceRegistry:
    def __init__(self) -> None:
        self._devices: dict[tuple[str, str], Device] = {}
        # Sent away by their owner, by name, until allowed again.
        self._blocked: dict[tuple[str, str], str] = {}
        # (owner, chat, device) that may see where the owner is, and until when.
        self.location: dict[tuple[str, str, str], float] = {}
        # Requests given up, by chat: a cancel can arrive before its request.
        self.given_up: deque[tuple[str, str]] = deque(maxlen=200)

    def of(self, user_id: str) -> list[Device]:
        """The user's devices, the most recently active first."""
        mine = [d for d in self._devices.values() if user_id and d.user_id == user_id]
        return sorted(mine, key=lambda d: d.last_active, reverse=True)

    def get(self, user_id: str, device_id: str) -> Device | None:
        return self._devices.get((user_id, device_id))

    def overview(self, user_id: str) -> list[dict[str, Any]]:
        blocked = [
            {"device_id": device_id, "name": name, "connected": False}
            for (owner, device_id), name in self._blocked.items()
            if owner == user_id
        ]
        return [d.describe() for d in self.of(user_id)] + blocked

    def refusal(self, device: Device) -> int | None:
        """The code to close the device with, or None when it may stay."""
        key = (device.user_id, device.id)
        if key in self._blocked:
            return CLOSE_DISCONNECTED
        if key not in self._devices and len(self.of(device.user_id)) >= MAX_DEVICES:
            return CLOSE_LIMIT
        return None

    async def add(self, device: Device) -> int | None:
        """Take the device in, in place of its older connection."""
        refused = self.refusal(device)
        if refused is not None:
            return refused
        key = (device.user_id, device.id)
        old = self._devices.get(key)
        self._devices[key] = device
        if old is not None:
            await old.close(CLOSE_REPLACED)
        return None

    def remove(self, device: Device) -> None:
        device.fail_open("disconnected", "the device lost its connection")
        key = (device.user_id, device.id)
        if self._devices.get(key) is device:
            del self._devices[key]

    async def block(self, user_id: str, device_id: str) -> bool:
        device = self.get(user_id, device_id)
        if device is None:
            return False
        self._blocked[(user_id, device_id)] = device.name
        self._forget_location(user_id, device_id)
        self.remove(device)
        await device.close(CLOSE_DISCONNECTED)
        return True

    def _forget_location(self, user_id: str, device_id: str = "") -> None:
        for key in list(self.location):
            if key[0] == user_id and device_id in ("", key[2]):
                self.location.pop(key, None)

    def allow(self, user_id: str, device_id: str) -> bool:
        return self._blocked.pop((user_id, device_id), None) is not None

    async def logged_out(self, user_id: str) -> None:
        """A login cannot be revoked one by one, so every device proves its own again."""
        self._forget_location(user_id)
        for device in self.of(user_id):
            self.remove(device)
            await device.close(CLOSE_LOGIN)


def registry(app: Any) -> DeviceRegistry:
    devices = getattr(app.state, "devices", None)
    if devices is None:
        devices = app.state.devices = DeviceRegistry()
    return devices


# -- the device's side ---------------------------------------------------------


async def _read(websocket: WebSocket) -> dict[str, Any]:
    """The next JSON object; raises ValueError for anything else."""
    message = await websocket.receive()
    if message["type"] == "websocket.disconnect":
        raise WebSocketDisconnect(message.get("code") or 1000)
    text = message.get("text")
    if not isinstance(text, str) or len(text) > MAX_FRAME:
        raise ValueError("not a text frame, or too large")
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("not an object")
    return data


async def connect(websocket: WebSocket) -> None:
    """``/v1/api/devices/connect``: a device for as long as it stays connected."""
    # Browsers always send Origin and the apps never do.  A web page, also one
    # of ours, has no business posing as a device.
    if websocket.headers.get("origin") or not await asyncio.to_thread(
        authenticate_websocket,
        websocket,
        audience=JWT_AUD_CONSOLE,
        cookie_name=AUTH_COOKIE_CONSOLE,
    ):
        await websocket.close(1008)
        return
    auth = websocket.state.auth_result
    if not auth.user_id or auth.has_scope("service"):
        await websocket.close(1008)
        return
    await websocket.accept()
    try:
        async with asyncio.timeout(HELLO_SECONDS):
            hello = await _read(websocket)
        if hello.get("type") != "hello" or hello.get("protocol") != PROTOCOL:
            raise ValueError("no hello for this protocol")
        device = Device(websocket, auth.user_id, hello)
        if not device.id:
            raise ValueError("no device_id")
    except WebSocketDisconnect:
        return
    except (ValueError, TimeoutError):
        await websocket.close(1002)
        return

    if not await asyncio.to_thread(device.login_ok):
        await device.close(CLOSE_LOGIN)
        return
    devices = registry(websocket.app)
    refused = devices.refusal(device)
    if refused is None:
        # Before add(): from then on a chat may send its first request.
        with contextlib.suppress(TimeoutError, RuntimeError, WebSocketDisconnect):
            await device.send({"type": "welcome", "protocol": PROTOCOL})
        refused = await devices.add(device)
    if refused is not None:
        await device.close(refused)
        return
    log.info("devices.connected", platform=device.platform)

    async def _listen() -> int:
        try:
            while True:
                device.receive(await _read(websocket))
        except WebSocketDisconnect:
            return 0
        except ValueError:
            return 1002
        except RuntimeError:  # closed from our side meanwhile
            return 0

    async def _watch_login() -> int:
        while True:
            await asyncio.sleep(LOGIN_CHECK_SECONDS)
            if not await asyncio.to_thread(device.login_ok):
                return CLOSE_LOGIN

    # Dead connections end _listen: uvicorn pings every 20 s and closes them.
    tasks = [asyncio.create_task(_listen()), asyncio.create_task(_watch_login())]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        code = done.pop().result()
        devices.remove(device)
        if code:
            await device.close(code)
    finally:
        for task in tasks:
            task.cancel()
        devices.remove(device)
        log.info("devices.disconnected", platform=device.platform)


# -- the owner's side ----------------------------------------------------------


async def list_mine(request: Request) -> Response:
    """GET /v1/api/devices"""
    return JSONResponse({"devices": registry(request.app).overview(auth_user_id(request))})


async def disconnect(request: Request) -> Response:
    """POST /v1/api/devices/{device_id}/disconnect"""
    ok = await registry(request.app).block(auth_user_id(request), request.path_params["device_id"])
    return JSONResponse({"status": "ok"} if ok else {"error": "no such device"}, 200 if ok else 404)


async def allow(request: Request) -> Response:
    """POST /v1/api/devices/{device_id}/allow"""
    ok = registry(request.app).allow(auth_user_id(request), request.path_params["device_id"])
    return JSONResponse({"status": "ok"} if ok else {"error": "no such device"}, 200 if ok else 404)


async def logged_out(request: Request) -> None:
    """Called by the logout handler, which has no login checked for it."""
    for user_id in login_user_ids(
        request, audience=JWT_AUD_CONSOLE, cookie_name=AUTH_COOKIE_CONSOLE
    ):
        await registry(request.app).logged_out(user_id)


# -- the nodes' side -----------------------------------------------------------


async def for_node(request: Request) -> Response:
    """POST /v1/api/_internal/devices: list, use or cancel, for one chat.

    ``user_id`` is who is writing in the chat.  Only its owner gets anywhere.
    A step that changes something also needs the grant its approval left behind.
    """
    arrived = asyncio.get_running_loop().time()
    auth = getattr(request.state, "auth_result", None)
    if auth is None or not auth.has_scope("service"):
        return JSONResponse({"error": "service scope required"}, 403)
    body = await read_json_or_400(request)
    if isinstance(body, JSONResponse):
        return body
    ws_id, writer, op = (str(body.get(k) or "") for k in ("ws_id", "user_id", "op"))
    workstream = await asyncio.to_thread(request.app.state.auth_storage.get_workstream, ws_id)
    owner = str((workstream or {}).get("user_id") or "")
    if not owner or writer != owner:
        return _refused(DeviceError("not_owner", "only the owner of a chat can use their devices"))
    devices = registry(request.app)
    if op == "list":
        return JSONResponse({"ok": True, "devices": [d.describe() for d in devices.of(owner)]})
    request_id, call_id = str(body.get("request_id") or ""), str(body.get("call_id") or "")
    if op == "cancel":
        devices.given_up.append((ws_id, request_id))
        for device in devices.of(owner):
            await device.give_up(ws_id, request_id)
        return JSONResponse({"ok": True})

    target = devices.get(owner, str(body.get("device_id") or ""))
    action, params = body.get("action"), body.get("params")
    timeout_ms = body.get("timeout_ms")
    if (
        op != "request"
        or not request_id
        or not isinstance(action, str)
        or not isinstance(params, dict)
    ):
        return JSONResponse({"error": "bad request"}, 400)
    if not isinstance(timeout_ms, int) or not 0 < timeout_ms <= MAX_TIMEOUT_MS:
        return JSONResponse({"error": "bad timeout_ms"}, 400)
    if target is None:
        return _refused(DeviceError("disconnected", "the device is not connected", undone=True))
    if not target.enabled:
        return _refused(DeviceError("off", undone=True))
    send = params
    if "step" in params:
        # One of several approved together.  Its target is found here, in what the
        # device itself sent last, so an approval cannot be used for anything else.
        try:
            if action not in computer.STEP_ACTIONS or not isinstance(params["step"], dict):
                raise ValueError("this is not a step")
            if not target.approves:
                raise ValueError("this Mac does not judge steps itself")
            send = computer.resolve(action, params["step"], target.view(ws_id))
        except ValueError as e:
            return _refused(DeviceError("stale", str(e), undone=True))
    title = _clean((workstream or {}).get("title")) or _clean((workstream or {}).get("name"))
    if action not in LOOK_ACTIONS and not await asyncio.to_thread(
        _may_run,
        request.app.state.auth_storage,
        owner,
        ws_id,
        call_id,
        target,
        action,
        params,
        devices.location,
    ):
        return _refused(DeviceError("not_approved", undone=True))
    if (ws_id, request_id) in devices.given_up:
        return _refused(DeviceError("cancelled", "the chat was stopped", undone=True))
    if action in _READS:
        await asyncio.to_thread(
            record_audit,
            request.app.state.auth_storage,
            owner,
            "device.look",
            "workstream",
            ws_id,
            {"device": target.name, "device_id": target.id, "action": action}
            | ({"app": _clean(params.get("app"))} if action == "observe" else {}),
        )
    if action in _WINDOWS:
        target.keep_view(ws_id, None)  # good for one action, whatever comes of it
    try:
        data = await target.request(
            request_id,
            {"id": ws_id, "title": title},
            action,
            send,
            arrived + timeout_ms / 1000,
        )
    except DeviceError as e:
        return _refused(e)
    if action in _WINDOWS:
        target.keep_view(ws_id, data)
    if action == "check" and target.approves:
        _remember_check(target, ws_id, params, data)
    return JSONResponse({"ok": True, "data": data})


def _what(params: dict[str, Any], view: dict[str, Any] | None) -> dict[str, Any]:
    """For the audit log: which app, and which step of how many.  Never any text."""
    step = params.get("step")
    step = step if isinstance(step, dict) else {}
    app = _clean(step.get("app") or params.get("app") or (view or {}).get("app"))
    counts = {k: step[n] for k, n in (("step", "n"), ("steps", "of")) if type(step.get(n)) is int}
    return ({"app": app} if app else {}) | counts


def _remember_check(
    device: Device, ws_id: str, params: dict[str, Any], data: dict[str, Any]
) -> None:
    step = params.get("params")
    routine = params.get("level") == "routine" and data.get("level") == "routine"
    if routine and isinstance(step, dict):
        key = (ws_id, step_hash(device.id, str(params.get("action")), {**step, "level": "routine"}))
        device.checked.pop(key, None)
        while len(device.checked) >= MAX_CHECKED:
            device.checked.pop(next(iter(device.checked)))
        device.checked[key] = {
            "on_its_own": data.get("on_its_own") is True,
            "auto": data.get("auto") is True,
            "until": time.monotonic() + GRANT_SECONDS,
        }


def _without_asking(
    storage: Any, ws_id: str, device: Device, action: str, params: dict[str, Any]
) -> str:
    """Why this may run although nobody approved it in the chat, or "".

    The node only says that the judge agreed.  What the app said about the step and
    how the chat is set are looked up here.
    """
    if action in AUTO_ACTIONS:
        return "auto" if approval_mode.chosen(storage, ws_id) == approval_mode.AUTO else ""
    if action in LOCATION_ACTIONS:
        return "full access" if full_access.is_armed(storage, ws_id) else ""
    if not device.approves or action not in computer.ACT_ACTIONS:
        return ""
    if "step" in params:  # one of a list; the app judges each when it arrives
        return "full access" if full_access.is_armed(storage, ws_id) else ""
    plain = {k: v for k, v in params.items() if k != "auto"}
    said = device.checked.pop((ws_id, step_hash(device.id, action, plain)), None)
    if said is None or time.monotonic() > said["until"]:
        return ""
    if "auto" in params:
        auto = params["auto"] is True and said["auto"]
        return "auto" if auto and approval_mode.chosen(storage, ws_id) == approval_mode.AUTO else ""
    if said["on_its_own"]:
        return "on its own"
    return "full access" if full_access.is_armed(storage, ws_id) else ""


def _may_run(
    storage: Any,
    owner: str,
    ws_id: str,
    call_id: str,
    device: Device,
    action: str,
    params: dict[str, Any],
    location: dict[tuple[str, str, str], float],
) -> bool:
    """Whether this step may go to the device, written down either way."""
    now = time.monotonic()
    here = (owner, ws_id, device.id)
    step = step_hash(device.id, action, params)
    touch = params.get("level") == "sensitive" and "step" not in params
    if device.approves and action in computer.ACT_ACTIONS and touch:
        how = "device"  # the app never does these without a touch
    elif storage.take_device_grant(ws_id, call_id, step, GRANT_SECONDS) == owner:
        how = "chat"
        device.checked.pop((ws_id, step), None)
        if action in LOCATION_ACTIONS:
            for key in [k for k, until in list(location.items()) if until < now]:
                location.pop(key, None)
            location[here] = now + LOCATION_SECONDS
    elif action in LOCATION_ACTIONS and now < location.get(here, now):
        how = "earlier in this chat"
    else:
        how = _without_asking(storage, ws_id, device, action, params)
    granted = bool(how)
    record_audit(
        storage,
        owner,
        "device.act" if granted else "device.refused",
        "workstream",
        ws_id,
        {
            "device": device.name,
            "device_id": device.id,
            "action": action,
            "call_id": call_id,
            "approved": how,
        }
        | _what(params, device.view(ws_id)),
    )
    return granted


def _refused(error: DeviceError) -> JSONResponse:
    said = {"code": error.code, "message": error.detail, "undone": error.undone}
    return JSONResponse({"ok": False, "error": said})
