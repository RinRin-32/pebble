"""The ``computer`` tool: what needs its owner, and what they are shown."""

from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from pebble.core import computer
from pebble.core import session as session_mod
from pebble.core.devices import DeviceError
from pebble.core.session_routes import SessionEndpointConfig, make_approve_handler
from pebble.core.tools import TASK_AGENT_TOOLS
from pebble.core.trajectory import EffectStatus
from tests._fake_device import HELLO, JPEG, VIEW
from tests._session_helpers import NullUI, make_session
from tests.conftest import resolve_when_pending

APP = "com.apple.Calculator"


class _Devices:
    def __init__(self, ws_id: str, owner: str) -> None:
        self.ws_id, self.owner = ws_id, owner
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.answer: Any = VIEW

    def offers(self, capability: str) -> bool:
        return capability == "computer"

    def find(self, capability: str) -> dict[str, Any] | None:
        return HELLO if capability == "computer" else None

    def request(self, device_id: str, action: str, params: dict[str, Any], **_: Any) -> Any:
        assert device_id == HELLO["device_id"]
        self.sent.append((action, params))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(session_mod, "DeviceClient", _Devices)
    s = make_session(user_id="ann", ws_id="ws-1")
    caps = SimpleNamespace(supports_vision=True)
    monkeypatch.setattr(s, "_get_capabilities", lambda *a, **k: caps)
    return s


def _run(s: Any, **args: Any) -> Any:
    item = s._prepare_computer("c", args)
    assert "execute" in item, item.get("error")
    return s._exec_computer(item)[1]


def _look(s: Any) -> None:
    _run(s, action="observe", app=APP)


def _names(s: Any) -> set[str]:
    return {t["function"]["name"] for t in s._get_active_tools()}


def test_offered_to_the_owner_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(session_mod, "DeviceClient", _Devices)
    s = make_session(user_id="ann", ws_id="ws-1")
    assert "computer" in _names(s)
    s.bind_acting_user("bob")
    assert "computer" not in _names(s)
    assert "only the owner" in s._prepare_computer("c", {"action": "list_apps"})["error"]
    s.bind_acting_user("ann")
    assert "computer" in _names(s)
    assert "computer" not in _names(make_session(ws_id="ws-1"))
    monkeypatch.setattr(_Devices, "offers", lambda self, capability: False)
    assert "computer" not in _names(s)


def test_not_for_sub_agents() -> None:
    assert "computer" not in {t["function"]["name"] for t in TASK_AGENT_TOOLS}


def test_somebody_else_writing_after_the_approval_stops_it(session: Any) -> None:
    item = session._prepare_computer("c", {"action": "observe", "app": APP})
    session.bind_acting_user("bob")
    _, out = session._exec_computer(item)
    assert "only the owner" in out


def test_looking_asks_once(session: Any) -> None:
    item = session._prepare_computer("c", {"action": "observe", "app": APP})
    assert item["needs_approval"] and not item.get("every_time")
    assert item["approval_label"] == "computer" and item["approver"] == "ann"
    assert APP in item["header"] and "My Mac" in item["header"]
    session._exec_computer(item)
    assert not session._prepare_computer("c", {"action": "observe", "app": APP})["needs_approval"]
    other = session._prepare_computer("c", {"action": "observe", "app": "com.apple.Notes"})
    assert other["needs_approval"]


@pytest.mark.parametrize(
    ("args", "shown"),
    [
        ({"action": "click", "ref": "@e2"}, 'click button "7" (e2)'),
        ({"action": "click", "x": 20, "y": 310}, 'at 20,310 on button "7" (e2)'),
        ({"action": "click", "x": 450, "y": 100}, "something without a label"),
        ({"action": "click", "ref": "e2", "count": 2, "button": "right"}, "right-click"),
        ({"action": "type", "text": "hi\nthere"}, "hi\u23ce\n    there"),
        ({"action": "type", "text": "a\u202eb", "ref": "e3"}, "a<U+202E>b"),
        ({"action": "key", "keys": "cmd+n"}, "press cmd+n"),
    ],
)
def test_acting_asks_the_owner_and_says_on_what(
    session: Any, args: dict[str, Any], shown: str
) -> None:
    _look(session)
    item = session._prepare_computer("c", args)
    assert item["needs_approval"] and item["human_only"] and item["every_time"]
    assert item["approver"] == "ann" and item["approval_label"] == "computer_act"
    assert shown in item["preview"]
    assert 'com.apple.Calculator, window "Calculator", on My Mac' in item["preview"]
    assert item["params"]["capture_id"] == "cap-1" and item["params"]["screenshot"] is True


def test_labels_cannot_forge_the_approval(session: Any) -> None:
    session._devices()
    forged = {"ref": "e1", "role": "button", "name": 'OK"\n    in Notes\u202e'}
    session._device_client.answer = {**VIEW, "elements": [forged]}
    _look(session)
    preview = session._prepare_computer("c", {"action": "click", "ref": "e1"})["preview"]
    assert preview.count("\n") == 1 and "\u202e" not in preview


@pytest.mark.parametrize(
    "args",
    [
        {},
        {"action": "eval"},
        {"action": "observe"},
        {"action": "click"},
        {"action": "click", "ref": "e99"},
        {"action": "click", "x": "1", "y": True},
        {"action": "click", "ref": "e2", "button": "middle"},
        {"action": "type"},
        {"action": "type", "text": "x" * 6000},
        {"action": "key"},
        {"action": "scroll", "direction": "sideways"},
    ],
)
def test_bad_calls_never_run(session: Any, args: dict[str, Any]) -> None:
    _look(session)
    item = session._prepare_computer("c", args)
    assert item["error"] and "execute" not in item


def test_a_look_is_good_for_one_action(session: Any) -> None:
    assert (
        "look at an app first"
        in session._prepare_computer("c", {"action": "click", "ref": "e2"})["error"]
    )
    _look(session)
    session._device_client.answer = DeviceError("stale")
    out = _run(session, action="click", ref="e2")
    assert "nothing was done" in out and "may or may not" not in out
    assert "already used" in session._prepare_computer("c", {"action": "key", "keys": "a"})["error"]


def test_an_unclear_click_is_not_reported_as_undone(session: Any) -> None:
    _look(session)
    session._device_client.answer = DeviceError("timeout")
    assert "may or may not have happened" in _run(session, action="click", ref="e2")
    assert session._tool_status["c"] == EffectStatus.UNKNOWN


def test_the_picture_goes_only_to_a_model_that_sees(session: Any) -> None:
    parts = _run(session, action="observe", app=APP)
    assert parts[1]["image_url"]["url"] == f"data:image/jpeg;base64,{JPEG}"
    assert 'button "7" (e2)' in parts[0]["text"] and "'42'" in parts[0]["text"]
    session._get_capabilities().supports_vision = False
    out = _run(session, action="observe", app=APP)
    assert isinstance(out, str) and JPEG not in out
    assert session._device_client.sent[-1][1]["screenshot"] is False


@pytest.mark.parametrize("data", [None, 5, "", "%%%", "aGVsbG8="])
def test_only_a_jpeg_is_a_picture(data: Any) -> None:
    assert computer.screenshot({"screenshot": data}, 1000) is None
    assert computer.screenshot({"screenshot": JPEG}, 5) is None


def test_odd_answers_do_not_break_the_tool(session: Any) -> None:
    session._devices()
    session._device_client.answer = {"elements": [1, {"x": "a"}], "app": 3, "window": None}
    _look(session)
    assert session._prepare_computer("c", {"action": "click", "x": 1, "y": 1})["needs_approval"]


def test_end_forgets_the_window(session: Any) -> None:
    _look(session)
    assert _run(session, action="end") == "Done with My Mac."
    assert session._prepare_computer("c", {"action": "observe", "app": APP})["needs_approval"]


# -- the gate ------------------------------------------------------------------


def _act_item() -> dict[str, Any]:
    return {
        "call_id": "c1",
        "func_name": "computer",
        "approval_label": "computer_act",
        "header": "click",
        "preview": "",
        "needs_approval": True,
        "human_only": True,
        "every_time": True,
        "approver": "ann",
    }


@pytest.mark.parametrize("shortcut", ["always", "blanket", "policy", "full access"])
def test_nothing_set_up_before_answers_for_a_click(shortcut: str) -> None:
    ui = NullUI()
    ui.ws_id = "ws-1"
    ui.auto_approve = shortcut == "blanket"
    ui.auto_approve_tools = {"computer_act"} if shortcut == "always" else set()
    ui._full_access_armed = lambda: shortcut == "full access"  # type: ignore[method-assign]
    ui._FULL_ACCESS_POLL_SECONDS = 0.01
    verdicts = {"computer_act": "allow"} if shortcut == "policy" else {}
    resolve_when_pending(ui, False, "no").start()
    with (
        patch("pebble.core.storage._registry.get_storage", return_value=object()),
        patch("pebble.core.policy.evaluate_tool_policies_batch", return_value=verdicts),
    ):
        approved, _ = ui.approve_tools([_act_item()])
    assert not approved


@pytest.mark.parametrize(
    ("user", "approved", "status", "item"),
    [
        ("bob", True, 403, {}),
        ("bob", False, 200, {}),
        ("ann", True, 200, {}),
        # Looking again asks nobody, so it must not hold up its neighbour.
        ("bob", True, 200, {"needs_approval": False, "every_time": False}),
    ],
)
def test_only_the_owner_can_say_yes(
    user: str, approved: bool, status: int, item: dict[str, Any]
) -> None:
    ui = NullUI()
    ui.ws_id = "ws-1"
    result: list[Any] = []
    items = [{**_act_item(), **item}]
    if item:
        items.append({"call_id": "c2", "func_name": "bash", "needs_approval": True})
    gate = threading.Thread(target=lambda: result.append(ui.approve_tools(items)))
    gate.start()
    while ui.find_approval_cycle() is None:
        pass
    ws = SimpleNamespace(ui=ui)
    cfg = SessionEndpointConfig(
        permission_gate=None,
        manager_lookup=lambda request: (SimpleNamespace(get=lambda ws_id: ws), None),  # type: ignore[arg-type,return-value]
        tenant_check=None,
        not_found_label="",
        audit_action_prefix="workstream",
    )
    body = {"approved": approved, "always": True}

    async def read() -> dict[str, Any]:
        return body

    request: Any = SimpleNamespace(
        json=read,
        body=lambda: asyncio.sleep(0, json.dumps(body).encode()),
        path_params={"ws_id": "ws-1"},
        headers={},
        state=SimpleNamespace(auth_result=SimpleNamespace(user_id=user)),
    )
    try:
        response = asyncio.run(make_approve_handler(cfg)(request))
        assert response.status_code == status
        assert ui.auto_approve_tools == ({"bash"} if item else set())
    finally:
        ui.resolve_all_approvals(False)
        gate.join(5)
    assert result[0][0] is (approved and status == 200)
