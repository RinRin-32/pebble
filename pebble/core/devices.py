"""A chat's way to its owner's devices, through the console.

The console holds the connections (``pebble/console/devices.py``).  A node names
the chat and who is writing in it; the console answers only for the chat's owner.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import uuid
from typing import TYPE_CHECKING, Any

import httpx

from pebble.core.log import get_logger

if TYPE_CHECKING:
    from pebble.core.auth import ServiceTokenManager

log = get_logger(__name__)

# A name of its own, because DeviceClient has a method called list.
Devices = list[dict[str, Any]]

PROTOCOL = 1
CAPABILITIES = ("computer", "calendar", "reminders", "location")

# These change nothing.  Any other action needs a grant, also one added later.
LOOK_ACTIONS = (
    *("list_apps", "observe", "scroll", "end", "check"),
    *("calendar_list", "calendar_events", "reminder_lists", "reminder_items"),
)
# Adding something new to the calendar may run in a chat on Auto.
AUTO_ACTIONS = ("calendar_create", "reminder_create")
# Where the owner is.  After one yes a chat may look again for a while.
LOCATION_ACTIONS = ("location_get", "places_search")
LOCATION_SECONDS = 24 * 3600
GRANT_SECONDS = 600

_LIST_SECONDS = 15.0
_SETTINGS = {"accessibility": "Accessibility", "screen": "Screen Recording"}
_REASONS = {
    "off": "it is switched off in the app on the device",
    "stopped": "the person pressed Stop on the device. Do not try again until they say so",
    "locked": "the screen of the device is locked",
    "permission": "the app on the device is missing a system permission, which the person has to grant",
    "blocked": "this app can never be used",
    "denied": "the person did not allow this on the device. Ask them before you try again",
    "stale": "it changed in the meantime. Look again",
    "timeout": "the device did not answer in time",
    "busy": "the device was busy with something else and nothing was done",
    "not_approved": "nobody approved this step, so nothing was done",
    "unsupported": "the app on the device cannot do this",
    "failed": "the device could not do it",
}


class DeviceError(Exception):
    """A device refused, or could not be reached; ``str()`` is for the model.

    *undone*: certainly nothing happened, because the device never got the request.
    """

    def __init__(self, code: str, detail: str = "", *, undone: bool = False) -> None:
        reason = _REASONS.get(code, "")
        super().__init__(f"{reason} ({detail})" if reason and detail else reason or detail or code)
        self.code = code
        self.detail = detail
        self.undone = undone

    @property
    def unclear(self) -> bool:
        """Whether an action may have happened all the same.

        The Mac may act and then not be able to look at the window again; the code
        is that of the look.  Only "denied" always means that it did nothing.
        """
        lost = self.code in ("timeout", "disconnected", "cancelled")
        return not self.undone and (lost or self.answered)

    @property
    def maybe_saved(self) -> bool:
        """The same for a calendar app, which refuses only before it changes anything.

        Stop may come while it saves.
        """
        return self.unclear and (self.code == "stopped" or not self.answered)

    @property
    def not_now(self) -> bool:
        """The device cannot be read at the moment, and nobody said no: another one may."""
        if self.detail.startswith("Stopped"):
            # The apps say "off" too when the person takes access away during a look.
            return False
        return self.code in ("locked", "off", "permission") or (
            self.code == "disconnected" and self.undone
        )

    @property
    def answered(self) -> bool:
        """The device itself said that it did not work out."""
        return self.code in (
            *("failed", "stale", "stopped"),
            *("off", "locked", "permission", "blocked"),
        )


def step_hash(device_id: str, action: str, params: dict[str, Any]) -> str:
    """Names one step exactly: another click, text or window is another step."""
    step = json.dumps([device_id, action, params], sort_keys=True)
    return hashlib.sha256(step.encode()).hexdigest()


def _grants(items: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """Call id and hash of every step in *items*; one call may hold several."""
    return [
        (item["call_id"], step)
        for item in items
        for step in ([item["grant"]] if isinstance(item["grant"], str) else item["grant"])
    ]


def grant_steps(ws_id: str, items: list[dict[str, Any]], approver: str) -> None:
    """Note that *approver* said yes to these steps, for the console to look up."""
    from pebble.core.storage._registry import get_storage

    for call_id, step in _grants(items):
        get_storage().add_device_grant(ws_id, call_id, step, approver)


def drop_grants(ws_id: str, items: list[dict[str, Any]]) -> None:
    from pebble.core.storage._registry import get_storage

    for call_id, step in _grants(items):
        get_storage().take_device_grant(ws_id, call_id, step, GRANT_SECONDS)


_token_manager: ServiceTokenManager | None = None
_token_lock = threading.Lock()


def _headers() -> dict[str, str]:
    global _token_manager
    from pebble.core.auth import JWT_AUD_CONSOLE, ServiceTokenManager, load_jwt_secret

    with _token_lock:
        if _token_manager is None:
            _token_manager = ServiceTokenManager(
                user_id="system",
                scopes=frozenset({"service"}),
                source="service",
                secret=load_jwt_secret(),
                audience=JWT_AUD_CONSOLE,
            )
    return _token_manager.bearer_header


def _console_url() -> str:
    from pebble.core.storage._registry import get_storage

    url = os.environ.get("PEBBLE_CONSOLE_URL", "").strip()
    if not url:
        storage = get_storage()
        services = storage.list_services("console", max_age_seconds=120) if storage else []
        url = services[0]["url"] if services else ""
    return url.rstrip("/")


class DeviceClient:
    """The devices of one chat's owner."""

    def __init__(self, ws_id: str, owner: str) -> None:
        self.ws_id = ws_id
        self._owner = owner
        self._listed: list[dict[str, Any]] = []
        self._listed_at = float("-inf")
        self._list_failed = False

    def _post(self, op: str, timeout: float, **body: Any) -> dict[str, Any]:
        try:
            url = _console_url()
            if not url:
                raise DeviceError("disconnected", "no console is running", undone=True)
            resp = httpx.post(
                f"{url}/v1/api/_internal/devices",
                json={"op": op, "ws_id": self.ws_id, "user_id": self._owner, **body},
                headers=_headers(),
                timeout=httpx.Timeout(timeout, connect=3),
            )
            data = resp.json()
        except (httpx.HTTPError, ValueError, SystemExit) as e:
            raise DeviceError(
                "disconnected",
                f"pebble's console is not reachable ({type(e).__name__})",
                undone=isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout)),
            ) from e
        if not isinstance(data, dict) or resp.status_code != 200:
            raise DeviceError("disconnected", f"pebble's console said HTTP {resp.status_code}")
        if data.get("ok") is not True:
            error = data.get("error") or {}
            raise DeviceError(
                str(error.get("code") or "failed"),
                str(error.get("message") or ""),
                undone=error.get("undone") is True,
            )
        return data

    def list(self, *, fresh: bool = False) -> list[dict[str, Any]]:
        """Connected devices, most recently active first; empty on any trouble.

        Asked before every model call, hence kept for a few seconds.
        """
        if fresh or time.monotonic() - self._listed_at > _LIST_SECONDS:
            try:
                self._listed = list(self._post("list", 5).get("devices") or [])
                self._list_failed = False
            except Exception as e:
                # Once per outage: this is asked before every model call.
                note = log.debug if self._list_failed else log.warning
                note("devices.list_failed", ws_id=self.ws_id, error=str(e))
                self._list_failed = True
                self._listed = []
            self._listed_at = time.monotonic()
        return self._listed

    def having(self, capability: str, *, fresh: bool = False) -> Devices:
        """The connected devices with *capability*, most recently active first."""
        return [d for d in self.list(fresh=fresh) if capability in (d.get("capabilities") or [])]

    def find(self, capability: str, device_id: str = "") -> dict[str, Any] | None:
        """The device to use for *capability*, or None.  *device_id*: that one only."""
        for fresh in (False, True):
            for device in self.having(capability, fresh=fresh):
                if not device_id or device.get("device_id") == device_id:
                    return device
        return None

    def offers(self, capability: str) -> bool:
        """Whether the chat gets the tool.  ``computer`` also for a Mac that is not
        ready: calling it then says what is missing."""
        return any(
            capability in (d.get("capabilities") or [])
            or (capability == "computer" and d.get("platform") == "macos")
            for d in self.list()
        )

    def approves(self, device_id: str) -> bool:
        """Whether this device asks its owner itself, with Touch ID."""
        return any(d.get("device_id") == device_id and d.get("approves") for d in self.list())

    def why_not_computer(self) -> str:
        """What the owner has to do before their Mac can be used, for the model."""
        mac = next((d for d in self.list() if d.get("platform") == "macos"), None)
        if mac is None:
            return "no Mac is connected. Tell the user to open the pebble app on it"
        name, permissions = mac.get("name"), mac.get("permissions") or {}
        if not mac.get("enabled"):
            why = "computer use is switched off. The user can switch it on in the pebble app there"
        elif missing := [_SETTINGS[k] for k in _SETTINGS if permissions.get(k) is False]:
            why = (
                f"macOS does not let the pebble app use {' and '.join(missing)}. The user can"
                " allow it in System Settings, Privacy & Security. If pebble is on there"
                ' already, they have to remove it with "-" and add it again'
            )
        else:
            why = (
                "computer use is switched off or stopped there. The user can switch it on in"
                " the pebble app"
            )
        return f"{name} is connected, but {why}. Tell the user this"

    def request(
        self,
        device_id: str,
        action: str,
        params: dict[str, Any],
        *,
        timeout: float = 30,
        call_id: str = "",
        cancelled: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Run one action, within *timeout* seconds including any wait for its turn.

        Whenever this gives up, the console is told, so nothing happens later.
        """
        request_id = str(uuid.uuid4())
        outcome: dict[str, Any] = {}

        def _give_up() -> None:
            try:
                self._post("cancel", 5, request_id=request_id)
            except DeviceError as e:
                log.warning("devices.cancel_failed", error=str(e))

        def _run() -> None:
            try:
                outcome["data"] = self._post(
                    "request",
                    timeout + 10,  # the console answers in time itself
                    request_id=request_id,
                    call_id=call_id,
                    device_id=device_id,
                    action=action,
                    params=params,
                    timeout_ms=int(timeout * 1000),
                ).get("data")
            except DeviceError as e:
                outcome["error"] = e
            except Exception as e:
                outcome["error"] = DeviceError("disconnected", type(e).__name__)

        thread = threading.Thread(target=_run, name="device-request", daemon=True)
        thread.start()
        while thread.is_alive():
            thread.join(0.1)
            if cancelled is not None and cancelled.is_set() and thread.is_alive():
                _give_up()
                raise DeviceError("cancelled", "the chat was stopped")
        if "error" in outcome:
            if outcome["error"].code == "disconnected":
                _give_up()  # the console may not have heard of it yet
            raise outcome["error"]
        data = outcome.get("data")
        return data if isinstance(data, dict) else {}
