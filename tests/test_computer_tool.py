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

from pebble.core import computer
from pebble.core import session as session_mod
from pebble.core.devices import DeviceError, step_hash
from pebble.core.session_routes import (
    SessionEndpointConfig,
    _make_dispatch_attempt,
    make_approve_handler,
    make_retry_handler,
)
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
        self.judged: dict[str, Any] | None = None  # answers "check"; None: no Touch ID

    def approves(self, device_id: str) -> bool:
        return self.judged is not None

    def offers(self, capability: str) -> bool:
        return capability == "computer"

    def find(self, capability: str) -> dict[str, Any] | None:
        return HELLO if capability == "computer" else None

    def request(self, device_id: str, action: str, params: dict[str, Any], **_: Any) -> Any:
        assert device_id == HELLO["device_id"]
        self.sent.append((action, params))
        if action == "check":
            assert self.judged is not None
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
        state=_auth(user.split()[0], "coordinator" if "coordinator" in user else "jwt").state,
    )
    try:
        response = asyncio.run(make_approve_handler(cfg)(request))
        assert response.status_code == status
        assert ui.auto_approve_tools == ({"bash"} if item else set())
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
    assert text.endswith(f"\n- Calculator ({APP})")
    # An older app still sends more.
    session._device_client.answer = {"apps": [{**app, "running": True, "access": "allowed"}]}
    assert _run(session, action="list_apps") == text


# -- a Mac with Touch ID -------------------------------------------------------


def _judged(session: Any, args: dict[str, Any], name: str = "7", **said: Any) -> dict[str, Any]:
    session._devices()
    devices = session._device_client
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
    devices.judged = {}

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
    assert _gate(OWN, sure=False, full=True)[1]
    assert _gate(OWN, sure=False, blanket=True)[1]
    assert _gate({}, sure=True)[1]
