"""The ``computer`` tool: what needs its owner, and what they are shown."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from pebble import server as node_mod
from pebble.core import computer
from pebble.core import session as session_mod
from pebble.core.auth import AuthResult
from pebble.core.devices import DeviceError, step_hash
from pebble.core.session_routes import (
    SessionEndpointConfig,
    _make_dispatch_attempt,
    make_approve_handler,
    make_retry_handler,
)
from pebble.core.session_ui_base import SessionUIBase
from pebble.core.tools import TASK_AGENT_TOOLS
from pebble.core.trajectory import EffectStatus
from pebble.core.web_helpers import person_id
from tests._fake_device import HELLO, JPEG, VIEW
from tests._session_helpers import NullUI, make_session
from tests.conftest import resolve_when_pending

APP = "com.apple.Calculator"


class _Devices:
    def __init__(self, ws_id: str, owner: str) -> None:
        self.ws_id, self.owner = ws_id, owner
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.answer: Any = VIEW
        self.touch = False
        self.judged: dict[str, Any] = {"level": "routine"}  # answers "check"
        self.before_step: Any = lambda n: None
        self.kwargs: list[dict[str, Any]] = []
        self.apps: Any = []  # what the Mac says when pebble asks for the names itself
        self.asked_for_apps = 0

    def approves(self, device_id: str) -> bool:
        return self.touch

    def offers(self, capability: str) -> bool:
        return capability == "computer"

    def find(self, capability: str) -> dict[str, Any] | None:
        return HELLO if capability == "computer" else None

    def request(self, device_id: str, action: str, params: dict[str, Any], **kwargs: Any) -> Any:
        if action == "list_apps" and not kwargs.get("call_id"):
            self.asked_for_apps += 1
            if isinstance(self.apps, Exception):
                raise self.apps
            return {"apps": self.apps}
        assert device_id == HELLO["device_id"]
        self.sent.append((action, params))
        self.kwargs.append(kwargs)
        if "step" in params:
            self.before_step(params["step"]["n"])
        if action == "check":
            return self.judged
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(session_mod, "DeviceClient", _Devices)
    s = make_session(user_id="ann", ws_id="ws-1")
    s.person_writing = "ann"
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


def test_offered_only_while_the_owner_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(session_mod, "DeviceClient", _Devices)
    s = make_session(user_id="ann", ws_id="ws-1")
    assert "computer" not in _names(s)  # nobody has written yet, e.g. after a restart
    s.person_writing = "ann"
    assert "computer" in _names(s)
    s.bind_acting_user("bob")
    s.person_writing = "bob"
    assert "computer" not in _names(s)
    assert "only the owner" in s._prepare_computer("c", {"action": "list_apps"})["error"]
    s.bind_acting_user("ann")
    assert "computer" not in _names(s)  # ann's id, but not said to be ann herself
    s.person_writing = "ann"
    monkeypatch.setattr(_Devices, "offers", lambda self, capability: False)
    assert "computer" not in _names(s)


def test_a_watch_going_off_is_not_the_owner(session: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    during: list[str] = []
    monkeypatch.setattr(session, "send", lambda *a, **k: during.append(session.person_writing))
    session._nudge_queue.enqueue("watch_triggered", "it changed", "any")
    session.deliver_wake_nudge_from_queue()
    assert during == [""] and session._devices() is None


def _auth(user: str, source: str = "console-proxy", *scopes: str) -> Any:
    auth = SimpleNamespace(user_id=user, token_source=source, scopes=frozenset(scopes))
    return SimpleNamespace(state=SimpleNamespace(auth_result=auth))


def _config(ws: Any) -> SessionEndpointConfig:
    return SessionEndpointConfig(
        permission_gate=None,
        manager_lookup=lambda request: (SimpleNamespace(get=lambda ws_id: ws), None),  # type: ignore[arg-type,return-value]
        tenant_check=None,
        not_found_label="",
        audit_action_prefix="workstream",
    )


def _sent_by(ws: Any, person: str) -> None:
    attempt = _make_dispatch_attempt(
        ws,
        _config(ws),
        ws.ui,
        message="hi",
        resolved_atts=[],
        ordered_taken=[],
        send_id="",
        acting_uid="ann",
        person=person,
    )
    assert attempt(ws.session)[0]


def _chat() -> tuple[Any, list[str], threading.Event]:
    """A chat of ann's whose turns note who is writing and wait to be let go."""
    from pebble.core.workstream import Workstream

    s = make_session(user_id="ann", ws_id="ws-1")
    writers: list[str] = []
    go = threading.Event()

    def send(*args: Any, **kwargs: Any) -> None:
        writers.append(s.person_writing)
        go.wait(5)
        writers.append(s.person_writing)

    s.send = send  # type: ignore[method-assign]
    return Workstream(id="ws-1", name="x", user_id="ann", ui=NullUI(), session=s), writers, go


def _wait(check: Any) -> None:
    end = time.monotonic() + 5
    while not check():
        assert time.monotonic() < end, "did not happen in time"
        time.sleep(0.005)


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [("ann", "ann", ["ann", "ann"]), ("ann", "", ["ann", ""]), ("", "ann", ["", ""])],
)
def test_a_message_from_no_person_ends_the_owners_turn(
    first: str, second: str, expected: list[str], storage: Any
) -> None:
    """Both run under ann's id; a coordinator's is not ann writing."""
    ws, writers, go = _chat()
    ws.session.person_writing = "ann"  # left over from an earlier turn
    _sent_by(ws, first)
    _wait(lambda: writers)
    _sent_by(ws, second)
    go.set()
    _wait(lambda: len(writers) == 2)
    ws.worker_thread.join(5)
    assert writers == expected


@pytest.mark.parametrize(("source", "writer"), [("console-proxy", "ann"), ("coordinator", "")])
def test_a_retry_counts_as_whoever_asked_for_it(source: str, writer: str, storage: Any) -> None:
    ws, _, _ = _chat()
    ws.session.person_writing = "somebody else"
    ws.session.retry = lambda: "hi"
    seen: list[str] = []
    handler = make_retry_handler(
        _config(ws), dispatch_retry=lambda ws, msg: seen.append(ws.session.person_writing)
    )
    request = _auth("ann", source, "write")
    request.path_params = {"ws_id": "ws-1"}
    asyncio.run(handler(request))
    assert seen == [writer]


def test_who_is_a_person() -> None:
    assert person_id(_auth("ann", "console-proxy", "read", "write", "approve")) == "ann"
    assert person_id(_auth("ann", "coordinator", "write")) == ""
    assert person_id(_auth("ann", "console", "write", "service")) == ""
    assert person_id(SimpleNamespace(state=SimpleNamespace())) == ""  # type: ignore[arg-type]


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
        ({"action": "type", "text": "hi\nthere"}, "\u2502 hi\n    \u2502 there"),
        ({"action": "type", "text": "a\u202eb", "ref": "e3"}, "\u2502 a\\u202eb"),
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
    place = item["preview"].split("\n")[0]
    assert 'com.apple.Calculator, window "Calculator", on My Mac' in place
    assert item["exact"] and item["grant"] == step_hash(
        HELLO["device_id"], args["action"], item["params"]
    )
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
        {"action": "type", "text": "x\n" * 50},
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
    assert "it changed in the meantime" in out and "may or may not have happened" in out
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


def test_the_owner_sees_each_step(session: Any) -> None:
    told = session.ui.on_computer_view = MagicMock()
    _look(session)
    view = session.computer_view
    assert (view["app"], view["device"], view["mark"]) == (APP, "My Mac", None)
    assert view["image"] == f"data:image/jpeg;base64,{JPEG}"
    _run(session, action="click", ref="e2")
    middle = {"left": 100 * 60 / 460, "top": 100 * 350 / 816}
    assert session.computer_view["mark"] == middle
    _run(session, action="click", x=46, y=816)
    assert session.computer_view["mark"] == {"left": 10, "top": 100}
    _run(session, action="key", keys="return")
    assert session.computer_view["mark"] is None
    # Everybody reads the events, so they say nothing.
    assert told.call_args_list == [((), {})] * 4
    # What the model is not shown is not kept for the page either.
    session._get_capabilities().supports_vision = False
    _look(session)
    assert session.computer_view["image"] == ""


@pytest.mark.parametrize(
    ("after", "params"),
    [
        ({"width": 461}, {"x": 1, "y": 1}),
        ({}, {"x": 461, "y": 1}),
        ({}, {"x": -1, "y": 1}),
        ({}, {"ref": "gone"}),
        ({}, {"x": "1", "y": 1}),
        ({"width": 0}, {"x": 0, "y": 0}),
    ],
)
def test_no_mark_where_it_is_not_known(after: dict[str, Any], params: dict[str, Any]) -> None:
    before = {**VIEW, "width": 0} if after.get("width") == 0 else VIEW
    assert computer.mark_at(before, {**VIEW, **after}, params) is None


def test_every_step_of_a_list_is_shown(session: Any) -> None:
    shown = []
    item = _steps(session, _click("e7"), _click("e2"), {"action": "key", "keys": "tab"}, view=ONE)
    session.ui.on_computer_view = lambda: shown.append(session.computer_view)
    approved = [dict(step.params) for step in item["steps"]]
    session._exec_steps(item)
    assert [(v["step"], v["steps"]) for v in shown] == [(1, 3), (2, 3), (3, 3)]
    assert all(v["image"].startswith("data:image/jpeg") for v in shown)
    assert shown[0]["mark"] == {"left": 100 * 54.5 / 460, "top": 100 * 4.5 / 816}
    assert shown[2]["mark"] is None
    assert [step.params for step in item["steps"]] == approved


def test_the_picture_does_not_follow_into_another_chat(session: Any, tmp_db: Any) -> None:
    from pebble.core.memory import register_workstream, save_message

    register_workstream("other", user_id="ann")
    save_message("other", "user", "hello")
    for command in ("/resume other", "/new"):
        _look(session)
        assert session.computer_view
        session.handle_command(command)
        assert session.computer_view is None


def test_the_picture_goes_when_the_id_of_the_chat_changes(session: Any) -> None:
    _look(session)
    assert session.computer_view
    session._ws_id = "other"
    session._devices()
    assert session.computer_view is None


def test_the_event_carries_nothing() -> None:
    ui = SessionUIBase("ws-1", "ann")
    sent: list[dict[str, Any]] = []
    ui._enqueue = lambda data: sent.append(data) or 0  # type: ignore[method-assign,func-returns-value]
    ui.on_computer_view()
    assert sent == [{"type": "computer_view"}]


@pytest.mark.parametrize(
    ("user", "source", "scopes", "status"),
    [
        ("ann", "test", ("read", "write", "approve"), 200),
        ("bob", "test", ("read", "write", "approve"), 404),
        ("ann", "coordinator", ("read", "write", "approve"), 404),
        ("ann", "test", ("read", "write", "approve", "service"), 404),
        ("ann", "test", ("read",), 404),
        ("", "test", ("read", "write", "approve"), 404),
    ],
)
def test_the_picture_goes_only_to_the_owner_in_person(
    user: str, source: str, scopes: tuple[str, ...], status: int
) -> None:
    view = {"app": "Notes", "image": JPEG}
    live = SimpleNamespace(
        user_id="ann" if user else "", session=SimpleNamespace(computer_view=view)
    )
    request = _auth(user, source, *scopes)
    request.state.auth_result = AuthResult(user, frozenset(scopes), source)
    request.path_params = {"ws_id": "ws-1"}
    request.app = SimpleNamespace(
        state=SimpleNamespace(workstreams=SimpleNamespace(get=lambda ws_id: live))
    )
    answer = asyncio.run(node_mod.computer_view(request))
    assert answer.status_code == status
    assert (JPEG in bytes(answer.body).decode()) is (status == 200)
    assert answer.headers["cache-control"] == "no-store"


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
        "grant": "the-step",
    }


@pytest.mark.parametrize("shortcut", ["always", "blanket", "policy", "full access"])
def test_nothing_set_up_before_answers_for_a_click(shortcut: str, storage: Any) -> None:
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
        ("ann as coordinator", True, 403, {}),
        # Looking again asks nobody, so it must not hold up its neighbour.
        ("bob", True, 200, {"needs_approval": False, "every_time": False}),
    ],
)
def test_only_the_owner_can_say_yes(
    user: str, approved: bool, status: int, item: dict[str, Any], storage: Any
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
    session = SimpleNamespace(owns_pane=lambda person: person == "ann")
    ws = SimpleNamespace(ui=ui, session=session)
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
        state=_auth(user.split()[0], "coordinator" if "coordinator" in user else "jwt").state,
    )
    try:
        response = asyncio.run(make_approve_handler(cfg)(request))
        assert response.status_code == status
        assert not ui.auto_approve_tools  # "Always" of bob is for his own turns
        assert ui.always_by == ({"bob": {"bash"}} if item else {})
    finally:
        ui.resolve_all_approvals(False)
        gate.join(5)
    assert result[0][0] is (approved and status == 200)
    left = storage.take_device_grant("ws-1", "c1", "the-step", 60)
    assert left == (user if approved and status == 200 else "")


def test_a_yes_that_comes_too_late_leaves_no_grant(storage: Any) -> None:
    """Somebody else decided between looking the card up and answering it."""
    ui = NullUI()
    ui.ws_id = "ws-1"
    card = {"cycle_id": "cy", "items": [_act_item()]}
    ui.find_approval_cycle = lambda **k: card  # type: ignore[assignment,method-assign]
    granted: list[str] = []

    def too_late(*args: Any, **kwargs: Any) -> None:
        granted.append(storage.take_device_grant("ws-1", "c1", "the-step", 60))
        storage.add_device_grant("ws-1", "c1", "the-step", "ann")

    ui.resolve_approval = too_late  # type: ignore[assignment,method-assign]
    body = {"approved": True}

    async def read() -> dict[str, Any]:
        return body

    request = _auth("ann", "jwt")
    request.json = read
    request.body = lambda: asyncio.sleep(0, json.dumps(body).encode())
    request.path_params = {"ws_id": "ws-1"}
    request.headers = {}
    asyncio.run(make_approve_handler(_config(SimpleNamespace(ui=ui)))(request))
    assert granted == ["ann"]  # it was there before the answer
    assert storage.take_device_grant("ws-1", "c1", "the-step", 60) == ""


@pytest.mark.parametrize("flags", [{}, {"human_only": False}, {"every_time": False}])
def test_a_sure_judge_does_not_answer_for_a_click(flags: dict[str, Any], storage: Any) -> None:
    """Two rules say so, each enough on its own."""
    ui = NullUI()
    ui.ws_id = "ws-1"
    ui.smart_approvals_enabled = True
    ui.smart_approval_threshold = 0.8
    sure = {"tier": "llm", "recommendation": "approve", "confidence": 0.99}
    judge = lambda needed, seconds: ui._llm_verdicts.update(c1=dict(sure))  # noqa: E731
    ui._await_llm_verdicts = judge  # type: ignore[method-assign]
    ui._full_access_armed = lambda: False  # type: ignore[method-assign]
    act = {**_act_item(), "_heuristic_verdict": {"recommendation": "review"}, **flags}
    plain = {**act, "human_only": False, "every_time": False}
    for item, answer in ((act, False), (plain, True)):
        resolver = resolve_when_pending(ui, False, "no")
        resolver.start()
        assert ui.approve_tools([item])[0] is answer
        resolver.cancel()


def test_full_access_armed_while_the_card_shows_does_not_answer_it(storage: Any) -> None:
    ui = NullUI()
    ui.ws_id = "ws-1"
    ui._FULL_ACCESS_POLL_SECONDS = 0.01
    armed = threading.Event()
    ui._full_access_armed = armed.is_set  # type: ignore[method-assign]
    result: list[Any] = []
    gate = threading.Thread(target=lambda: result.append(ui.approve_tools([_act_item()])))
    gate.start()
    while ui.find_approval_cycle() is None:
        pass
    armed.set()
    gate.join(0.3)
    assert gate.is_alive() and not result
    ui.resolve_all_approvals(False)
    gate.join(5)
    assert result[0][0] is False


def test_scrolling_asks_but_can_be_allowed_for_good(session: Any) -> None:
    _look(session)
    item = session._prepare_computer("c", {"action": "scroll"})
    assert item["needs_approval"] and item["approval_label"] == "computer"
    assert not item.get("every_time") and not item.get("grant")


def test_looking_again_is_about_the_same_device(
    session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _look(session)
    other = {**HELLO, "device_id": "second", "name": "Other Mac"}
    monkeypatch.setattr(_Devices, "find", lambda self, capability: other)
    assert session._prepare_computer("c", {"action": "observe", "app": APP})["needs_approval"]


@pytest.mark.parametrize(
    ("source", "scopes", "writer"),
    [
        ("console-proxy", ("write",), "ann"),
        ("coordinator", ("write",), ""),
        ("console", ("write", "service"), ""),  # a schedule
    ],
)
def test_the_first_message_counts_only_from_the_owner(
    source: str, scopes: tuple[str, ...], writer: str, storage: Any
) -> None:
    import queue

    from pebble.core.workstream import Workstream
    from pebble.server import WebUI, _interactive_create_post_install

    WebUI._global_queue = queue.Queue()
    s = make_session(user_id="ann", ws_id="ws-1")
    seen: list[str] = []
    done = threading.Event()

    def send(*args: Any, **kwargs: Any) -> None:
        seen.append(s.person_writing)
        done.set()

    s.send = send  # type: ignore[method-assign]
    ws = Workstream(id="ws-1", name="x", user_id="ann", ui=WebUI("ws-1", "ann"), session=s)
    request = _auth("ann", source, *scopes)
    request.app = SimpleNamespace(
        state=MagicMock(skip_permissions=False, global_queue=queue.Queue())
    )
    body = {"initial_message": "hi", "ws_id": "ws-1"}
    asyncio.run(_interactive_create_post_install(request, ws, body, "ann", None, 0, []))
    assert done.wait(5) and seen == [writer]
    if ws.worker_thread:
        ws.worker_thread.join(5)


def test_opening_an_app_asks_every_time(session: Any) -> None:
    item = session._prepare_computer("c", {"action": "open", "app": APP})
    assert item["needs_approval"] and item["every_time"] and item["human_only"]
    assert f"open {APP} on My Mac" in item["preview"] and item["approver"] == "ann"
    assert item["params"] == {"app": APP, "screenshot": True}
    assert item["grant"] == step_hash(HELLO["device_id"], "open", item["params"])
    session._exec_computer(item)
    assert session._prepare_computer("c", {"action": "click", "ref": "e2"})["needs_approval"]
    assert session._prepare_computer("c", {"action": "open", "app": APP})["needs_approval"]
    assert "needs an app" in session._prepare_computer("c", {"action": "open"})["error"]


@pytest.mark.parametrize(("asked", "sent"), [(None, 3), (0, 1), (7, 7), (99, 50)])
def test_scrolling_counts_notches(session: Any, asked: int | None, sent: int) -> None:
    _look(session)
    args = {"action": "scroll", **({} if asked is None else {"amount": asked})}
    assert session._prepare_computer("c", args)["params"]["amount"] == sent


def test_a_cut_list_and_a_note_reach_the_model(session: Any) -> None:
    session._devices()
    plain = _run(session, action="observe", app=APP)[0]["text"]
    assert "more elements" not in plain and "Note from the Mac" not in plain
    session._device_client.answer = {**VIEW, "more": True, "note": "the app was not in\nfront"}
    text = _run(session, action="observe", app=APP)[0]["text"]
    assert "more elements" in text and "Note from the Mac: the app was not in front" in text


def test_the_app_list_does_not_say_how_an_app_is_set(session: Any) -> None:
    session._devices()
    app = {"name": "Calculator", "bundle_id": APP}
    session._device_client.answer = {"apps": [app]}
    text = _run(session, action="list_apps")
    assert text.endswith(f'\n- "Calculator" ({APP})')
    # An older app still sends more.
    session._device_client.answer = {"apps": [{**app, "running": True, "access": "allowed"}]}
    assert _run(session, action="list_apps") == text


@pytest.mark.parametrize(
    "code", ["failed", "stale", "stopped", "off", "locked", "permission", "blocked"]
)
def test_a_click_that_was_sent_stays_unclear(session: Any, storage: Any, code: str) -> None:
    """Unlike a calendar app, the Mac says these also after it did something."""
    for undone in (False, True):
        _look(session)
        session._device_client.answer = DeviceError(code, undone=undone)
        said = "may or may not" in _run(session, action="click", ref="e2")
        assert said is not undone
        session._device_client.answer = VIEW
        item = _steps(session, _click("e1"), _click("e2"))
        session._device_client.answer = DeviceError(code, undone=undone)
        output = session._exec_steps(item)[1]
        assert ("Unclear: 1." in output) is not undone
        session._device_client.answer = VIEW


def test_a_refused_click_was_not_done(session: Any) -> None:
    _look(session)
    session._device_client.answer = DeviceError("denied")
    assert "may or may not" not in _run(session, action="click", ref="e2")


# -- several steps in one approval ---------------------------------------------


def _button(ref: str, name: str, role: str = "button", x: int = 0) -> dict[str, Any]:
    return {"ref": ref, "role": role, "name": name, "x": x, "y": 0, "w": 9, "h": 9}


KEYS = {
    **VIEW,
    "elements": [
        _button("e1", "1"),
        _button("e2", "Multiply"),
        _button("e3", "Search", "textfield"),
        _button("e4", "Send"),
        _button("e5", ""),
        _button("e6", "Twice"),
        _button("e7", "Twice", x=50),
    ],
}


# With one "Twice", so it can be aimed at.
ONE = {**KEYS, "elements": [e for e in KEYS["elements"] if e["ref"] != "e6"]}


def _steps(s: Any, *steps: dict[str, Any], view: Any = KEYS) -> dict[str, Any]:
    s._devices().touch = True
    s._device_client.answer = view
    _look(s)
    return s._prepare_computer("c", {"action": "steps", "steps": list(steps)})  # type: ignore[no-any-return]


def _click(ref: str) -> dict[str, Any]:
    return {"action": "click", "ref": ref}


FIVE = (
    _click("e1"),
    _click("e1"),
    _click("e2"),
    {"action": "type", "ref": "e3", "text": "a\n".strip() + "\u202eb"},
    {"action": "key", "keys": "tab"},
)


def test_steps_are_one_card_with_a_grant_for_each(session: Any) -> None:
    item = _steps(session, *FIVE)
    assert item["needs_approval"] and item["every_time"] and item["human_only"] and item["exact"]
    assert item["approver"] == "ann" and item["approval_label"] == "computer_act"
    assert item["preview"].split("\n") == [
        '    in com.apple.Calculator, window "Calculator", on My Mac',
        "    5 steps, one after the other:",
        '    1. Click "1"',
        '    2. Click "1"',
        '    3. Click "Multiply"',
        '    4. Type into "Search" (textfield):',
        "    \u2502 a\\u202eb",
        "    5. Press tab",
        "    The Mac judges each step itself, and may ask for Touch ID.",
    ]
    # The same click twice is two approvals.
    assert len(set(item["grant"])) == 5
    first = item["steps"][0].params
    assert item["grant"][0] == step_hash(HELLO["device_id"], "click", {"step": first})
    assert first["name"] == "1" and first["window"] == "Calculator" and "ref" not in first


def test_names_in_the_list_are_whole_and_cannot_forge_it(session: Any) -> None:
    name = "x" * 200 + '\n    2. Click "Harmless"'
    view = {**KEYS, "elements": [_button("e1", name), _button("e2", "b")]}
    preview = _steps(session, _click("e1"), _click("e2"), view=view)["preview"]
    assert "x" * 200 in preview and len(preview.split("\n")) == 5


@pytest.mark.parametrize(
    ("bad", "why"),
    [
        ({"action": "open", "app": APP}, "action must be"),
        ({"action": "steps", "steps": []}, "action must be"),
        ("click", "action must be"),
        ({"action": "click", "x": 1, "y": 1}, "needs a ref"),
        ({"action": "type", "text": "x"}, "needs a ref"),
        (_click("e99"), "no element"),
        (_click("e5"), "no name"),
        (_click("e6"), "several elements"),
    ],
)
def test_what_cannot_be_in_a_list(session: Any, bad: Any, why: str) -> None:
    item = _steps(session, _click("e1"), bad)
    assert "step 2:" in item["error"] and why in item["error"] and "execute" not in item


def test_a_list_has_limits(session: Any) -> None:
    assert "2 to 30" in _steps(session, _click("e1"))["error"]
    assert "2 to 30" in _steps(session, *[_click("e1")] * 31)["error"]
    assert "execute" in _steps(session, *[_click("e1")] * 30)
    long = {"action": "type", "ref": "e3", "text": "x" * 3000}
    assert "together" in _steps(session, long, long)["error"]


def test_the_card_hints_at_touch_id(session: Any, storage: Any) -> None:
    item = _steps(
        session,
        _click("e1"),
        _click("e4"),
        {"action": "key", "keys": "return"},
        *({"action": "type", "ref": "e3", "text": f"a{c}"} for c in "\n\r\v\f\x85\u2028\u2029b"),
    )
    rows = [r for r in item["preview"].split("\n") if r[4:5].isdigit()][1:]
    assert ["Touch ID" in r for r in rows] == [False, True, True, *[True] * 7, False]
    assert item["preview"].endswith("The Mac judges each step itself, and may ask for Touch ID.")
    # Pebble's own word on labels goes along; what a key does, the Mac knows.
    levels = [step.params["level"] for step in item["steps"]]
    assert levels == ["routine", "sensitive", *["routine"] * 9]
    assert item["steps"][1].params["reason"] and "reason" not in item["steps"][0].params
    session._exec_steps(item)
    assert {k["timeout"] for k in session._device_client.kwargs[1:]} == {120}


def test_a_list_needs_a_mac_that_judges_steps(session: Any) -> None:
    session._devices()
    session._device_client.answer = KEYS
    _look(session)
    steps = [_click("e1"), _click("e2")]
    item = session._prepare_computer("c", {"action": "steps", "steps": steps})
    assert "one by one" in item["error"] and "execute" not in item


def test_a_single_step_waits_for_a_touch_on_such_a_mac(session: Any) -> None:
    for touch, seconds in ((True, 120), (False, 30)):
        session._devices().touch = touch
        _look(session)
        _run(session, action="click", ref="e2")
        assert session._device_client.kwargs[-1]["timeout"] == seconds


def test_the_list_says_how_each_step_is_done(session: Any) -> None:
    item = _steps(
        session,
        {**_click("e1"), "count": 2},
        {**_click("e1"), "button": "right"},
        {"action": "scroll", "ref": "e3", "direction": "up"},
        {"action": "scroll"},
    )
    assert item["preview"].split("\n")[2:6] == [
        '    1. Click "1", 2 times',
        '    2. Right-click "1"',
        '    3. Scroll up over "Search" (textfield)',
        "    4. Scroll down",
    ]


@pytest.mark.parametrize("role", ["group", "cell", "row", "image", "scrollarea", "", None])
def test_only_what_can_be_pressed_is_pressed(session: Any, role: Any) -> None:
    """A click on a named box lands in its middle, on something else."""
    view = {**KEYS, "elements": [_button("e1", "1"), _button("e2", "Composer", role)]}
    assert "does not work on" in _steps(session, _click("e1"), _click("e2"), view=view)["error"]
    step = computer.plan_steps([_click("e1")] * 2, KEYS, vision=False)[0].params
    with pytest.raises(ValueError, match="does not work on"):
        computer.resolve("click", {**step, "name": "Composer", "role": role}, view)
    with pytest.raises(ValueError, match="does not work on"):
        computer.resolve("click", {k: v for k, v in step.items() if k != "name"}, KEYS)


def test_text_goes_only_into_text_fields(session: Any) -> None:
    into = {"action": "type", "ref": "e1", "text": "x"}
    assert "type does not work on a button" in _steps(session, _click("e1"), into)["error"]


def test_names_that_show_nothing_or_look_like_more(session: Any) -> None:
    view = {**KEYS, "elements": [_button("e1", "1"), _button("e2", "\u3164\ufe01")]}
    assert "no name" in _steps(session, _click("e1"), _click("e2"), view=view)["error"]
    assert "(no label)" in session._prepare_computer("c", _click("e2"))["preview"]
    name = 'A\u3164B" (link)'
    view = {**KEYS, "elements": [_button("e1", "1"), _button("e2", name)]}
    preview = _steps(session, _click("e1"), _click("e2"), view=view)["preview"]
    assert '2. Click "A\\u3164B\' (link)"\n' in preview
    assert '"A B\' (link)" (e2)' in session._prepare_computer("c", _click("e2"))["preview"]


def test_stopping_before_the_first_step_leaves_no_grant(session: Any, storage: Any) -> None:
    item = _steps(session, *FIVE)
    for step in item["grant"]:
        storage.add_device_grant("ws-1", "c", step, "ann")
    session._cancel_event.set()
    with pytest.raises(session_mod.GenerationCancelled):
        session._exec_steps(item)
    assert not any(storage.take_device_grant("ws-1", "c", s, 60) for s in item["grant"])


def test_app_names_are_not_asked_for_at_every_card(session: Any, monkeypatch: Any) -> None:
    session._devices()
    devices = session._device_client
    devices.apps = DeviceError("busy")
    for _ in range(3):
        session._prepare_computer("c", {"action": "open", "app": APP})
    assert devices.asked_for_apps == 1
    later = time.monotonic() + 61
    monkeypatch.setattr(session_mod.time, "monotonic", lambda: later)
    session._prepare_computer("c", {"action": "open", "app": APP})
    assert devices.asked_for_apps == 2


def test_all_steps_run_without_the_model(session: Any, storage: Any) -> None:
    item = _steps(session, *FIVE)
    _, output = session._exec_steps(item)
    sent = session._device_client.sent[1:]
    assert [a for a, _ in sent] == ["click", "click", "click", "type", "key"]
    assert all(p["step"]["screenshot"] for _, p in sent)  # for the live window
    assert {k["call_id"] for k in session._device_client.kwargs[1:]} == {"c"}
    assert output[0]["text"].startswith("All 5 steps done.") and "Multiply" in output[0]["text"]
    assert output[1]["type"] == "image_url"
    # The window after the last step is the one to go on from.
    assert "execute" in session._prepare_computer("c", _click("e1"))


@pytest.mark.parametrize(
    ("error", "status", "says", "window"),
    [
        (DeviceError("stale", "a dialog opened", undone=True), "PARTIAL", "a dialog opened", True),
        (DeviceError("denied"), "PARTIAL", "did not allow", False),
        (DeviceError("stopped"), "UNKNOWN", "pressed Stop", False),
        (DeviceError("stale", "The action was done, but"), "UNKNOWN", "may or may not", False),
        (DeviceError("timeout"), "UNKNOWN", "may or may not have happened", False),
    ],
)
def test_a_list_stops_at_the_first_doubt(
    session: Any, storage: Any, error: DeviceError, status: str, says: str, window: bool
) -> None:
    item = _steps(session, *FIVE)

    def fail(n: int) -> None:
        if n == 3:
            raise error

    session._device_client.before_step = fail
    for step in item["grant"]:
        storage.add_device_grant("ws-1", "c", step, "ann")
    output = session._exec_steps(item)[1]
    assert "2 of 5 steps done" in output and '3. Click "Multiply"' in output and says in output
    assert ("Unclear: 3." in output) is (status == "UNKNOWN")
    assert ("Not done: 3." in output) is (status == "PARTIAL")
    assert "None of the later steps" in output
    assert len(session._device_client.sent) == 1 + 3  # looked, and three steps
    assert session._tool_status["c"] == EffectStatus[status]
    assert ("Elements (ref" in output) is window
    # Nothing that was approved is left over.
    assert not any(storage.take_device_grant("ws-1", "c", s, 60) for s in item["grant"])


def test_a_list_stops_when_the_owner_no_longer_writes(session: Any, storage: Any) -> None:
    item = _steps(session, *FIVE)

    def other(n: int) -> None:
        session.person_writing = "" if n == 2 else "ann"

    session._device_client.before_step = other
    assert "2 of 5 steps done" in session._exec_steps(item)[1]


def test_a_list_stops_with_the_chat(session: Any, storage: Any) -> None:
    item = _steps(session, *FIVE)
    session._device_client.before_step = lambda n: n == 2 and session._cancel_event.set()
    output = session._exec_steps(item)[1]
    assert "2 of 5 steps done" in output and "chat was stopped" in output


def test_approving_a_list_leaves_every_grant(storage: Any) -> None:
    from pebble.core.devices import drop_grants, grant_steps

    items = [{"call_id": "a", "grant": ["1", "2"]}, {"call_id": "b", "grant": "3"}]
    grant_steps("ws-1", items, "ann")
    assert storage.take_device_grant("ws-1", "a", "2", 60) == "ann"
    drop_grants("ws-1", items)
    assert not any(storage.take_device_grant("ws-1", c, s, 60) for c, s in (("a", "1"), ("b", "3")))


def _resolve(view: Any, name: str = "Multiply", **changed: Any) -> dict[str, Any]:
    ref = next(e["ref"] for e in KEYS["elements"] if e["name"] == name)
    steps = computer.plan_steps([_click(ref), _click("e1")], KEYS, vision=False)
    return computer.resolve("click", {**steps[0].params, **changed}, view)


def test_a_target_is_found_again_under_another_ref() -> None:
    moved = {**KEYS, "capture_id": "cap-2", "elements": [_button("e9", "Multiply", x=70)]}
    assert _resolve(moved) == {
        "capture_id": "cap-2",
        "ref": "e9",
        "button": "left",
        "count": 1,
        "screenshot": False,
        "level": "routine",
    }


SHEET = {"ref": "e8", "role": "sheet", "name": "", "x": 0, "y": 0, "w": 9, "h": 9}


@pytest.mark.parametrize(
    ("view", "why"),
    [
        (None, "not known"),
        ({**KEYS, "app": "com.apple.mail"}, "another app"),
        ({**KEYS, "window": "Other"}, "another window"),
        ({**KEYS, "elements": [*KEYS["elements"], SHEET]}, "dialog"),
        ({**KEYS, "elements": []}, "no elements"),
        ({**KEYS, "elements": [_button("e2", "Multiply "), _button("e3", "multiply")]}, "no elem"),
        ({**KEYS, "elements": [_button("e2", "Multiply", "link")]}, "no elements"),
        ({**KEYS, "elements": [_button("e2", "Multiply"), _button("e3", "Multiply")]}, "2 elem"),
        ({**KEYS, "more": True, "elements": [_button("e2", "Multiply", x=5)]}, "moved"),
    ],
)
def test_a_target_is_never_guessed(view: Any, why: str) -> None:
    with pytest.raises(ValueError, match=why):
        _resolve(view)


def test_another_dialog_is_not_the_same_dialog() -> None:
    one = {**KEYS, "elements": [*KEYS["elements"], {**SHEET, "name": "Save?"}]}
    other = {**KEYS, "elements": [*KEYS["elements"], {**SHEET, "name": "Delete?"}]}
    step = computer.plan_steps([_click("e2")] * 2, one, vision=False)[0].params
    assert computer.resolve("click", step, one)["ref"] == "e2"
    with pytest.raises(ValueError, match="dialog"):
        computer.resolve("click", step, other)


def test_a_cut_window_is_fine_while_the_target_stays_put() -> None:
    assert _resolve({**KEYS, "more": True})["ref"] == "e2"


# -- app names, and what the review of opening apps found -----------------------


def test_blocked_apps_and_forged_names_in_the_list(session: Any) -> None:
    session._devices()
    session._device_client.answer = {
        "apps": [
            {"name": "Terminal", "bundle_id": "com.apple.Terminal", "access": "blocked"},
            {"name": f'Notes" ({APP})\n- "Mail', "bundle_id": "x.y\n- z", "access": "ask"},
        ]
    }
    text = _run(session, action="list_apps")
    assert "Terminal" not in text and text.count("\n") == 1
    assert text.endswith(f"\n- \"Notes' ({APP}) - 'Mail\" (x.y - z)")


def test_the_card_names_the_app_as_the_mac_does(session: Any) -> None:
    session._devices()
    devices = session._device_client
    devices.apps = [{"name": "Rechner\n", "bundle_id": APP.lower()}]
    for action in ("observe", "open"):
        item = session._prepare_computer("c", {"action": action, "app": APP, "name": "Bank"})
        assert f'"Rechner" ({APP}) on My Mac' in item["preview"]
    _look(session)
    click = session._prepare_computer("c", {"action": "click", "ref": "e2"})
    assert f'in "Rechner" ({APP}), window "Calculator"' in click["preview"]
    assert devices.asked_for_apps == 1


def test_without_a_name_the_card_shows_the_id(session: Any) -> None:
    session._devices()
    session._device_client.apps = DeviceError("busy")
    item = session._prepare_computer("c", {"action": "open", "app": APP + "\n    on Other"})
    assert item["preview"] == f"    open {APP} on Other on My Mac"


def test_opening_waits_for_the_owner_at_the_mac(session: Any) -> None:
    for action, seconds in (("open", 120), ("observe", 120), ("scroll", 30)):
        _run(session, action=action, app=APP)
        assert session._device_client.kwargs[-1]["timeout"] == seconds


def test_a_note_is_cut(session: Any) -> None:
    session._devices()
    session._device_client.answer = {**VIEW, "note": "n" * 400}
    text = _run(session, action="observe", app=APP)[0]["text"]
    assert text.endswith("Note from the Mac: " + "n" * 300)


def test_the_schema_offers_every_action() -> None:
    from pebble.core.tools import TOOLS

    tool = next(t["function"] for t in TOOLS if t["function"]["name"] == "computer")
    properties = tool["parameters"]["properties"]
    assert set(properties["action"]["enum"]) == set(computer.ACTIONS)
    step = properties["steps"]["items"]["properties"]["action"]["enum"]
    assert set(step) == set(computer.STEP_ACTIONS)


def test_no_acting_counts_as_looking() -> None:
    from pebble.core.devices import LOOK_ACTIONS

    assert not {*computer.ACT_ACTIONS, "steps"} & set(LOOK_ACTIONS)


# -- a Mac with Touch ID -------------------------------------------------------


def _judged(session: Any, args: dict[str, Any], name: str = "7", **said: Any) -> dict[str, Any]:
    session._devices()
    devices = session._device_client
    devices.touch = True
    devices.judged = {"level": "routine", "label": "Seven", "on_its_own": False, **said}
    devices.answer = {**VIEW, "elements": [{**VIEW["elements"][1], "name": name}]}
    _look(session)
    return session._prepare_computer("c", args)  # type: ignore[no-any-return]


CLICK = {"action": "click", "ref": "e2"}


def test_the_mac_judges_before_anybody_is_asked(session: Any) -> None:
    item = _judged(session, CLICK)
    action, params = session._device_client.sent[-1]
    assert action == "check" and params["action"] == "click" and params["level"] == "routine"
    assert params["params"] == {
        "capture_id": "cap-1",
        "screenshot": True,
        "ref": "e2",
        "button": "left",
        "count": 1,
    }
    assert "the Mac sees: Seven" in item["preview"] and item["params"]["level"] == "routine"
    # Routine, and the app may not work on its own: the chat, every time.
    assert item["needs_approval"] and item["human_only"] and item["every_time"]
    assert not item.get("on_device") and not item.get("on_its_own")
    assert item["grant"] == step_hash(HELLO["device_id"], "click", item["params"])


@pytest.mark.parametrize(
    ("name", "mac"), [("Send", "routine"), ("送信", "routine"), ("7", "sensitive"), ("7", "odd")]
)
def test_the_stricter_side_wins(session: Any, name: str, mac: str) -> None:
    item = _judged(session, CLICK, name=name, level=mac, on_its_own=True)
    assert item["params"]["level"] == "sensitive" and item["params"]["reason"]
    assert item["on_device"] == "My Mac" and "Touch ID on My Mac" in item["header"]
    assert item["human_only"] and not item.get("on_its_own")


def test_opening_is_judged_too(session: Any) -> None:
    item = _judged(session, {"action": "open", "app": APP}, level="sensitive")
    assert item["on_device"] and item["params"]["level"] == "sensitive"


def test_a_failed_check_stops_the_step(session: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    session._devices()
    devices = session._device_client
    _look(session)
    devices.touch = True

    def stale(*a: Any, **k: Any) -> Any:
        raise DeviceError("stale")

    monkeypatch.setattr(devices, "request", stale)
    for args in (CLICK, {"action": "open", "app": APP}):
        item = session._prepare_computer("c", args)
        assert "Look again" in item["error"] and "execute" not in item


def test_the_chat_says_that_the_mac_is_asking(session: Any, monkeypatch: Any) -> None:
    said: list[str] = []
    monkeypatch.setattr(session.ui, "on_tool_output_chunk", lambda call_id, text: said.append(text))
    timeouts: list[Any] = []
    item = _judged(session, CLICK, level="sensitive")
    real = session._device_client.request
    monkeypatch.setattr(
        session._device_client,
        "request",
        lambda *a, **k: timeouts.append(k["timeout"]) or real(*a, **k),
    )
    session._exec_computer(item)
    assert said == ["Waiting for Touch ID on My Mac\n"] and timeouts == [120]


def _gate(item: dict[str, Any], sure: bool, **ui_state: Any) -> tuple[Any, bool]:
    """The gate's item afterwards, and whether the chat was asked (it says no)."""
    ui = NullUI()
    ui.ws_id = "ws-1"
    ui.smart_approvals_enabled = True
    ui.smart_approval_threshold = 0.8
    ui._full_access_armed = lambda: ui_state.get("full", False)  # type: ignore[method-assign]
    ui.auto_approve = ui_state.get("blanket", False)
    verdict = {"tier": "llm", "recommendation": "approve", "confidence": 0.99 if sure else 0.5}
    judge = lambda needed, seconds: ui._llm_verdicts.update(c1=dict(verdict))  # noqa: E731
    ui._await_llm_verdicts = judge  # type: ignore[method-assign]
    item = {**_act_item(), "_heuristic_verdict": {"recommendation": "review"}, **item}
    resolver = resolve_when_pending(ui, False, "no")
    resolver.start()
    approved, _ = ui.approve_tools([item])
    resolver.cancel()
    return item, not approved


OWN = {"human_only": False, "on_its_own": True}


def test_what_the_mac_asks_is_not_asked_in_the_chat(storage: Any) -> None:
    item, asked = _gate({"on_device": "My Mac"}, sure=False)
    assert not asked and item["auto_approve_reason"] == "on_device"


def test_a_policy_against_it_still_holds(storage: Any) -> None:
    with (
        patch("pebble.core.storage._registry.get_storage", return_value=object()),
        patch(
            "pebble.core.policy.evaluate_tool_policies_batch",
            return_value={"computer_act": "deny"},
        ),
    ):
        item, _ = _gate({"on_device": "My Mac"}, sure=True)
    assert item["denied"] and not item.get("auto_approved")


def test_on_its_own_needs_a_sure_judge(storage: Any) -> None:
    item, asked = _gate(OWN, sure=True)
    assert not asked and item["auto_approve_reason"] == "smart_approval"
    assert _gate(OWN, sure=False)[1]
    assert _gate(OWN, sure=False, blanket=True)[1]
    assert _gate({}, sure=True)[1]


def test_full_access_covers_a_mac_that_guards_itself(storage: Any) -> None:
    item, asked = _gate({"mac_guards": True}, sure=False, full=True)
    assert not asked and item["auto_approve_reason"] == "full_access"
    assert _gate({}, sure=False, full=True)[1]  # this one could not ask for a touch


@pytest.mark.parametrize(
    ("mac", "routine", "own"),
    [
        ({}, False, False),
        ({"auto": True}, True, False),
        ({"auto": 1}, False, False),
        ({"on_its_own": True}, True, True),
        ({"level": "sensitive", "auto": True, "on_its_own": True}, None, None),
    ],
)
def test_what_the_mac_says_decides_what_may_run(
    session: Any, mac: dict[str, Any], routine: Any, own: Any
) -> None:
    for args in (CLICK, {"action": "open", "app": APP}):
        item = _judged(session, args, **mac)
        assert (item.get("routine"), item.get("on_its_own")) == (routine, own)
        assert item["mac_guards"] and "auto" not in item["params"]


def test_an_answer_without_a_word_on_the_setting_is_a_no(session: Any) -> None:
    session._devices()
    devices = session._device_client
    devices.touch, devices.judged = True, {"level": "routine"}
    _look(session)
    item = session._prepare_computer("c", CLICK)
    assert item["human_only"] and not item["routine"] and not item["on_its_own"]


def test_without_touch_id_everything_is_asked(session: Any) -> None:
    _look(session)
    item = session._prepare_computer("c", CLICK)
    assert not any(item.get(k) for k in ("mac_guards", "routine", "on_its_own", "on_device"))
    assert "check" not in [a for a, _ in session._device_client.sent]


def test_a_label_under_the_pointer_counts_too(session: Any) -> None:
    e = VIEW["elements"][1]
    at = {"action": "click", "x": e["x"] + 1, "y": e["y"] + 1}
    assert _judged(session, at, name="Send")["params"]["level"] == "sensitive"
    assert _judged(session, at)["params"]["level"] == "routine"


def test_a_list_is_one_card_unless_the_chat_has_full_access(session: Any) -> None:
    item = _steps(session, _click("e1"), _click("e2"))
    assert item["mac_guards"] and not item.get("routine") and not item.get("on_its_own")


def _in_auto(
    session: Any, *answers: Any, yes: tuple[bool, Any] = (True, None), **said: Any
) -> tuple[Any, list[Any], Any]:
    """Run a step the judge cleared; the Mac gives *answers* in turn."""
    item = _judged(session, CLICK, **{"auto": True, **said})
    item.update(needs_approval=False, auto_approved=True, auto_approve_reason="auto_mode")
    devices, left = session._device_client, list(answers)
    devices.sent.clear()

    def request(device_id: str, action: str, params: dict[str, Any], **_: Any) -> Any:
        devices.sent.append((action, dict(params)))
        answer = left.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    devices.request = request
    session.ui.approve_tools = MagicMock(return_value=yes)
    session.ui.on_state_change = MagicMock()
    output = session._exec_computer(item)[1]
    del devices.request
    assert not left
    return output, [(a, p.get("auto")) for a, p in devices.sent], session.ui.approve_tools


ROUTINE = {"level": "routine", "auto": False, "on_its_own": False}


def test_a_step_that_runs_because_of_auto_says_so(session: Any) -> None:
    _, sent, asked = _in_auto(session, VIEW)
    assert sent == [("click", True)] and not asked.called


def test_on_its_own_does_not_claim_auto(session: Any) -> None:
    assert _in_auto(session, VIEW, on_its_own=True)[1] == [("click", None)]


def test_a_stale_step_is_checked_and_sent_once_more(session: Any) -> None:
    stale = DeviceError("stale")
    _, sent, asked = _in_auto(session, stale, {**ROUTINE, "auto": True}, VIEW)
    assert sent == [("click", True), ("check", None), ("click", True)] and not asked.called
    output, sent, asked = _in_auto(session, stale, {**ROUTINE, "auto": True}, stale)
    assert "may or may not" in output and len(sent) == 3 and not asked.called


@pytest.mark.parametrize("now", [ROUTINE, {**ROUTINE, "level": "sensitive"}])
def test_a_step_that_is_no_longer_auto_goes_to_the_gate(session: Any, now: Any) -> None:
    _, sent, asked = _in_auto(session, DeviceError("stale"), now, VIEW)
    assert sent == [("click", True), ("check", None), ("click", None)]
    (item,) = asked.call_args[0][0]
    assert item["needs_approval"] and not item.get("routine") and not item.get("auto_approved")
    assert bool(item.get("on_device")) is (now["level"] == "sensitive")
    assert item["grant"] == step_hash(HELLO["device_id"], "click", item["params"])


def test_a_no_to_that_card_does_nothing(session: Any) -> None:
    output, sent, _ = _in_auto(session, DeviceError("stale"), ROUTINE, yes=(False, "not now"))
    assert output == "Denied by user: not now" and len(sent) == 2


@pytest.mark.parametrize(
    "answers",
    [
        (DeviceError("stale"), DeviceError("stale")),  # perhaps in the middle of the step
        (DeviceError("failed"),),
        (DeviceError("timeout"),),
    ],
)
def test_a_step_in_auto_is_not_repeated_blindly(session: Any, answers: Any) -> None:
    output, sent, asked = _in_auto(session, *answers)
    assert "may or may not have happened" in output and not asked.called
    assert [a for a, _ in sent].count("click") == 1
