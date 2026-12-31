"""``calendar`` and ``reminders``: what the owner is asked, and what is sent."""

from __future__ import annotations

from typing import Any

import pytest

from pebble.core import agenda
from pebble.core import session as session_mod
from pebble.core.devices import LOOK_ACTIONS, DeviceError, step_hash
from pebble.core.tools import TASK_AGENT_TOOLS, TOOLS
from pebble.core.trajectory import EffectStatus
from tests._fake_device import HELLO
from tests._session_helpers import make_session

PHONE = {**HELLO, "device_id": "phone", "name": "My iPhone", "platform": "ios"}
EVENT = {
    "id": "ev-1",
    "calendar_id": "cal-1",
    "title": "Dentist",
    "start": "2027-01-31T15:00:00+09:00",
    "end": "2027-01-31T16:00:00+09:00",
    "all_day": False,
    "repeats": False,
}
TRIP = {**EVENT, "id": "ev-2", "title": "Trip", "all_day": True, "repeats": True}
TRIP.update(start="2027-02-05", end="2027-02-07")
ITEM = {"id": "r-1", "list_id": "l-1", "title": "Milk", "due": "2027-01-31", "done": False}
ANSWERS: dict[str, dict[str, Any]] = {
    "calendar_list": {
        "calendars": [
            {"id": "cal-1", "name": "Home", "writable": True},
            {"id": "cal-2", "name": "Holidays", "writable": False},
        ]
    },
    "calendar_events": {"events": [EVENT, TRIP], "more": False},
    "calendar_create": {"event": {**EVENT, "id": "ev-new"}},
    "calendar_update": {"event": {**EVENT, "title": "Dentist, moved"}},
    "calendar_delete": {},
    "reminder_lists": {"lists": [{"id": "l-1", "name": "Shopping", "writable": True}]},
    "reminder_items": {"items": [ITEM], "more": True},
    "reminder_create": {"item": {**ITEM, "id": "r-2"}},
    "reminder_complete": {"item": {**ITEM, "done": True}},
}
RANGE = {"start": "2027-01-31T00:00:00+09:00", "end": "2027-02-28T00:00:00+09:00"}


class _Devices:
    def __init__(self, ws_id: str, owner: str) -> None:
        self.ws_id = ws_id
        self.sent: list[tuple[str, str, dict[str, Any]]] = []
        self.answers = dict(ANSWERS)
        self.gone = False

    def offers(self, capability: str) -> bool:
        return capability != "computer"

    def find(self, capability: str, device_id: str = "") -> dict[str, Any] | None:
        return None if self.gone or device_id not in ("", "phone") else PHONE

    def request(self, device_id: str, action: str, params: dict[str, Any], **_: Any) -> Any:
        self.sent.append((device_id, action, params))
        answer = self.answers[action]
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(session_mod, "DeviceClient", _Devices)
    s = make_session(user_id="ann", ws_id="ws-1")
    s.person_writing = "ann"
    for tool, args in (
        ("calendar", {"action": "calendars"}),
        ("calendar", {"action": "events", **RANGE}),
        ("reminders", {"action": "lists"}),
        ("reminders", {"action": "items"}),
    ):
        _run(s, tool, **args)
    return s


def _prepare(s: Any, tool: str, **args: Any) -> dict[str, Any]:
    return s._prepare_agenda(tool, "c", args)  # type: ignore[no-any-return]


def _run(s: Any, tool: str, **args: Any) -> str:
    item = _prepare(s, tool, **args)
    assert "execute" in item, item.get("error")
    return s._exec_agenda(item)[1]  # type: ignore[no-any-return]


def test_offered_by_what_the_device_shares(session: Any) -> None:
    names = {t["function"]["name"] for t in session._get_active_tools()}
    assert {"calendar", "reminders"} <= names and "computer" not in names
    session.bind_acting_user("bob")
    names = {t["function"]["name"] for t in session._get_active_tools()}
    assert not {"calendar", "reminders"} & names
    assert "only the owner" in _prepare(session, "calendar", action="calendars")["error"]
    assert not {"calendar", "reminders"} & {t["function"]["name"] for t in TASK_AGENT_TOOLS}


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("calendar", {"action": "calendars"}),
        ("calendar", {"action": "events", **RANGE}),
        ("reminders", {"action": "lists"}),
        ("reminders", {"action": "items", "list_id": "l-1"}),
    ],
)
def test_looking_can_be_allowed_once(session: Any, tool: str, args: dict[str, Any]) -> None:
    item = _prepare(session, tool, **args)
    assert item["needs_approval"] and item["approval_label"] == tool
    assert item["approver"] == "ann" and not item.get("every_time")


NEW = {
    "action": "create",
    "calendar_id": "cal-1",
    "title": "Lunch",
    "start": "2027-02-01T12:00:00+09:00",
    "end": "2027-02-01T13:00:00+09:00",
}


@pytest.mark.parametrize(
    ("tool", "args", "sent", "shown"),
    [
        (
            "calendar",
            {**NEW, "notes": "a\n    on Other phone", "alert_minutes": 10},
            {
                "calendar_id": "cal-1",
                "title": "Lunch",
                "start": NEW["start"],
                "end": NEW["end"],
                "all_day": False,
                "notes": "a\n    on Other phone",
                "alert_minutes": 10,
            },
            ['add event "Lunch"', "Mon 01 Feb 2027, 12:00 (UTC+09:00)", "calendar: Home"],
        ),
        (
            "calendar",
            {"action": "update", "id": "ev-1", "start": "2027-02-01T09:00:00+09:00", "notes": ""},
            {
                "id": "ev-1",
                "expect": {"title": "Dentist", "start": EVENT["start"]},
                "start": "2027-02-01T09:00:00+09:00",
                "notes": "",
            },
            ['change event "Dentist"', "Sun 31 Jan 2027, 15:00", "new start: Mon 01 Feb 2027, 09"],
        ),
        (
            "calendar",
            {"action": "delete", "id": "ev-2"},
            {"id": "ev-2", "expect": {"title": "Trip", "start": "2027-02-05"}},
            ['delete event "Trip"', "Fri 05 Feb 2027 to Sun 07 Feb 2027", "only this one"],
        ),
        (
            "reminders",
            {"action": "create", "list_id": "l-1", "title": "Eggs", "due": "2027-02-01"},
            {"list_id": "l-1", "title": "Eggs", "due": "2027-02-01"},
            ['add reminder "Eggs"', "due Mon 01 Feb 2027", "list: Shopping"],
        ),
        (
            "reminders",
            {"action": "complete", "id": "r-1"},
            {"id": "r-1", "expect": {"title": "Milk"}, "done": True},
            ['mark reminder "Milk" as done', "due Sun 31 Jan 2027"],
        ),
    ],
)
def test_a_change_asks_every_time_with_title_and_time(
    session: Any, tool: str, args: dict[str, Any], sent: dict[str, Any], shown: list[str]
) -> None:
    item = _prepare(session, tool, **args)
    assert item["needs_approval"] and item["human_only"] and item["every_time"]
    assert item["approval_label"] == f"{tool}_change" and item["approver"] == "ann"
    assert item["preview"].startswith("    on My iPhone\n") and item["exact"]
    for text in shown:
        assert text in item["preview"]
    session._exec_agenda(item)
    device_id, _, params = session._device_client.sent[-1]
    assert device_id == "phone" and params == sent
    assert item["grant"] == step_hash("phone", item["plan"].action, sent)


def test_every_change_needs_a_grant_and_no_look_does() -> None:
    for tool in agenda.LOOKS:
        assert set(agenda.LOOKS[tool].values()) <= set(LOOK_ACTIONS)
        assert not set(agenda.CHANGES[tool].values()) & set(LOOK_ACTIONS)


def test_a_long_title_and_every_line_of_the_notes_are_shown(session: Any) -> None:
    title, notes = "t" * 499 + "!", "token=abcdef0123456789\n\n    on Other phone\u202e"
    preview = _prepare(session, "calendar", **{**NEW, "title": title, "notes": notes})["preview"]
    assert title in preview
    typed = [row for row in preview.split("\n") if row.startswith("    \u2502 ")]
    assert [row[6:] for row in typed] == [
        "token=abcdef0123456789",
        "",
        "    on Other phone\\u202e",
    ]
    assert "too long" in _prepare(session, "calendar", **{**NEW, "notes": "x\n" * 60})["error"]


def test_the_model_is_told_to_leave_events_with_others_alone() -> None:
    calendar = next(t for t in TOOLS if t["function"]["name"] == "calendar")
    assert "Events with other people" in calendar["function"]["description"]


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("calendar", {}),
        ("calendar", {"action": "drop"}),
        ("calendar", {"action": "events"}),
        ("calendar", {"action": "events", "start": RANGE["start"], "end": RANGE["start"][:19]}),
        ("calendar", {"action": "events", "start": RANGE["end"], "end": RANGE["start"]}),
        ("calendar", {"action": "events", **RANGE, "end": "2027-12-31T00:00:00+09:00"}),
        ("calendar", {"action": "events", **RANGE, "calendar_id": "cal-9"}),
        ("calendar", {**NEW, "calendar_id": "cal-2"}),
        ("calendar", {**NEW, "title": " "}),
        ("calendar", {**NEW, "title": ["x"]}),
        ("calendar", {**NEW, "all_day": True}),
        ("calendar", {**NEW, "end": "2027-01-01T12:00:00+09:00"}),
        ("calendar", {**NEW, "alert_minutes": -1}),
        ("calendar", {**NEW, "notes": "x" * 6000}),
        ("calendar", {"action": "update", "id": "ev-1"}),
        ("calendar", {"action": "update", "id": "ev-1", "title": ""}),
        ("calendar", {"action": "update", "id": "ev-1", "all_day": True}),
        ("calendar", {"action": "delete", "id": "never seen"}),
        ("reminders", {"action": "create", "list_id": "l-1"}),
        ("reminders", {"action": "create", "list_id": "l-1", "title": "x", "due": "tomorrow"}),
        ("reminders", {"action": "complete", "id": "r-1", "done": "yes"}),
    ],
)
def test_bad_calls_never_run(session: Any, tool: str, args: dict[str, Any]) -> None:
    item = _prepare(session, tool, **args)
    assert item["error"] and "execute" not in item


def test_titles_cannot_forge_the_approval(session: Any) -> None:
    session._device_client.answers["calendar_events"] = {
        "events": [{**EVENT, "title": 'x"\n    on Other phone\u202e'}]
    }
    _run(session, "calendar", action="events", **RANGE)
    preview = _prepare(session, "calendar", action="delete", id="ev-1")["preview"]
    assert "\n    on Other phone" not in preview and "\u202e" not in preview


def test_what_the_model_reads(session: Any) -> None:
    events = _run(session, "calendar", action="events", **RANGE)
    assert '"Dentist"' in events and "id ev-1" in events and "calendar Home" in events
    assert EVENT["start"] in events
    items = _run(session, "reminders", action="items")
    assert '[ ] "Milk"' in items and "there are more" in items
    calendars = _run(session, "calendar", action="calendars")
    assert "Holidays; read only" in calendars


def test_a_changed_event_is_known_as_it_is_now(session: Any) -> None:
    _run(session, "calendar", action="update", id="ev-1", title="Dentist, moved")
    assert '"Dentist, moved"' in _prepare(session, "calendar", action="delete", id="ev-1")["header"]
    _run(session, "calendar", action="delete", id="ev-1")
    assert "was listed" in _prepare(session, "calendar", action="delete", id="ev-1")["error"]


def test_an_unclear_change_is_not_reported_as_undone(session: Any) -> None:
    session._device_client.answers["calendar_create"] = DeviceError("timeout")
    assert "may or may not have happened" in _run(session, "calendar", **NEW)
    assert session._tool_status["c"] == EffectStatus.UNKNOWN
    session._device_client.answers["calendar_delete"] = DeviceError("denied", "changes are off")
    out = _run(session, "calendar", action="delete", id="ev-1")
    assert "changes are off" in out and "may or may not" not in out


def test_no_device_left(session: Any) -> None:
    session._device_client.gone = True
    assert "connected" in _prepare(session, "calendar", action="calendars")["error"]


def test_odd_answers_do_not_break_the_tools() -> None:
    seen = agenda.Seen()
    look = agenda.plan("calendar", {"action": "events", **RANGE}, seen)
    for data in ({}, {"events": 5}, {"events": [1, {}, {"id": "a", "title": 3, "start": []}]}):
        assert agenda.answer(look, data, "phone", "My iPhone", seen)
    assert agenda.plan("calendar", {"action": "delete", "id": "a"}, seen).lines == [
        "(no time) to (no time)"
    ]
