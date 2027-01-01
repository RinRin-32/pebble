"""``calendar`` and ``reminders``: what the owner is asked, and what is sent."""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from pebble.core import agenda
from pebble.core import session as session_mod
from pebble.core.devices import LOOK_ACTIONS, DeviceClient, DeviceError, step_hash
from pebble.core.tools import TASK_AGENT_TOOLS, TOOLS
from pebble.core.trajectory import EffectStatus
from tests._fake_device import HELLO
from tests._session_helpers import make_session

PHONE = {**HELLO, "device_id": "phone", "name": "My iPhone", "platform": "ios"}
PHONE["capabilities"] = ["calendar", "reminders"]
MAC = {**PHONE, "device_id": "mac", "name": "My Mac", "platform": "macos"}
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


class _Devices(DeviceClient):
    """The real choice of a device, with made-up devices and answers."""

    def __init__(self, ws_id: str, owner: str) -> None:
        super().__init__(ws_id, owner)
        self.here = [PHONE]
        self.on_mac: dict[str, Any] = {}
        self.sent: list[tuple[str, str, dict[str, Any]]] = []
        self.answers = dict(ANSWERS)

    def list(self, *, fresh: bool = False) -> Any:
        return self.here

    def request(self, device_id: str, action: str, params: dict[str, Any], **_: Any) -> Any:
        self.sent.append((device_id, action, params))
        answer = (self.on_mac if device_id == "mac" else {}).get(action, self.answers[action])
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(session_mod, "DeviceClient", _Devices)
    monkeypatch.setattr(agenda, "_DOUBTS", [])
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
    text: str = s._exec_agenda(item)[1]
    s._agenda_seen.delivered("c", text)  # as the conversation does it
    return text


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
MILK = {"action": "create", "list_id": "l-1", "title": "Milk"}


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
                "expect": {"title": "Dentist", "start": EVENT["start"], "notes": ""},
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
            {"id": "r-1", "expect": {"title": "Milk", "due": "2027-01-31"}, "done": True},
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
    assert item["routine"] is (args["action"] == "create")  # may run in Auto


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
    session._device_client.here = []
    assert "connected" in _prepare(session, "calendar", action="calendars")["error"]


def test_odd_answers_do_not_break_the_tools() -> None:
    seen = agenda.Seen("ann")
    look = agenda.plan("calendar", {"action": "events", **RANGE}, seen)
    for data in ({}, {"events": 5}, {"events": [1, {}, {"id": "a", "title": 3, "start": []}]}):
        assert agenda.answer(look, data, "phone", "My iPhone", seen)
    for tool, row in (("calendar", EVENT), ("reminders", ITEM)):
        kind, action = ("event", "delete") if tool == "calendar" else ("reminder", "complete")
        for wrong in ({"title": 3}, {"title": None}, {"start": []}, {"start": "soon"}):
            if tool == "reminders" and "start" in wrong:
                continue
            seen.add(kind, "phone", {**row, **wrong, "id": "a"})
            with pytest.raises(ValueError, match="the device sent no"):
                agenda.plan(tool, {"action": action, "id": "a"}, seen)


# -- what an update does to the text that is there -----------------------------

LONG = "first line\n" + "x" * 600 + "\nlast line"


def _show(s: Any, **fields: Any) -> str:
    """Let the phone list one event with these fields."""
    s._device_client.answers["calendar_events"] = {"events": [{**EVENT, **fields}]}
    return _run(s, "calendar", action="events", **RANGE)


def _update(s: Any, **fields: Any) -> dict[str, Any]:
    return _prepare(s, "calendar", action="update", id="ev-1", **fields)


def test_lists_mark_what_they_cut_and_read_shows_it_all(session: Any) -> None:
    listed = _show(session, notes=LONG)
    assert "first line\\nxxx" in listed and "last line" not in listed
    assert f"[cut here, {len(LONG) + 2} characters in all" in listed
    sent = len(session._device_client.sent)
    item = _prepare(session, "calendar", action="read", id="ev-1")
    assert not item["needs_approval"]
    text = session._exec_agenda(item)[1]
    assert "\u2502 first line\n" in text and "\u2502 last line" in text and "Dentist" in text
    assert len(session._device_client.sent) == sent  # from memory
    session._device_client.answers["reminder_items"] = {"items": [{**ITEM, "notes": LONG}]}
    assert "[cut here" in _run(session, "reminders", action="items")
    assert "last line" in _run(session, "reminders", action="read", id="r-1")
    assert "was listed" in _prepare(session, "calendar", action="read", id="no")["error"]


@pytest.mark.parametrize("key", ["notes", "location"])
@pytest.mark.parametrize("value", ["new", ""])
def test_text_seen_in_part_cannot_be_replaced(session: Any, key: str, value: str) -> None:
    _show(session, **{key: LONG})
    assert "action=read" in _update(session, **{key: value})["error"]
    assert "execute" in _update(session, title="Other")  # the rest can change
    _run(session, "calendar", action="read", id="ev-1")
    preview = _update(session, **{key: value})["preview"]
    assert "\u2502 first line\n" in preview and "\u2502 last line" in preview
    _show(session, **{key: LONG})  # listed again, perhaps with other text
    assert "action=read" in _update(session, **{key: value})["error"]


def test_the_card_says_what_happens_to_the_old_text(session: Any) -> None:
    _show(session, notes="bring\nx-rays")
    preview = _update(session, notes="call first")["preview"]
    assert "replaces the current notes with: \n    \u2502 call first\n" in preview
    assert "current notes, will be gone: \n    \u2502 bring\n    \u2502 x-rays" in preview
    preview = _update(session, notes="")["preview"]
    assert "removes the notes: \n    \u2502 bring\n    \u2502 x-rays" in preview
    _show(session)
    preview = _update(session, notes="call first", location="Kobe")["preview"]
    assert "    notes: \n    \u2502 call first" in preview and "replaces" not in preview
    assert "    location: \n    \u2502 Kobe" in preview


def test_old_text_nobody_can_check_is_left_alone(session: Any) -> None:
    _show(session, notes="line\n" * 60)
    _run(session, "calendar", action="read", id="ev-1")
    assert "too long for the user" in _update(session, notes="new")["error"]


@pytest.mark.parametrize("read", [False, True])
def test_an_answer_cut_for_the_model_counts_as_seen_in_part(
    session: Any, monkeypatch: pytest.MonkeyPatch, read: bool
) -> None:
    monkeypatch.setattr(session, "tool_truncation", 80)
    _show(session, notes="short, but the list was cut")
    if read:
        _run(session, "calendar", action="read", id="ev-1")
    assert "action=read" in _update(session, notes="new")["error"]


# -- the rest of the card ------------------------------------------------------


def test_the_alert_of_an_event_that_is_there_cannot_change(session: Any) -> None:
    for minutes in (0, 10):
        assert "alert" in _update(session, title="Other", alert_minutes=minutes)["error"]


def test_titles_are_shown_to_the_end(session: Any) -> None:
    title = "t" * 300 + " the end"
    _show(session, title=title)
    assert (
        f'delete event "{title}"'
        in _prepare(session, "calendar", action="delete", id="ev-1")["preview"]
    )
    assert f'change event "{title}"' in _update(session, location="x")["preview"]
    session._device_client.answers["reminder_items"] = {"items": [{**ITEM, "title": title}]}
    _run(session, "reminders", action="items")
    done = _prepare(session, "reminders", action="complete", id="r-1")
    assert f'mark reminder "{title}" as done' in done["preview"]


def test_the_card_names_everything_that_changes(session: Any) -> None:
    preview = _update(session, title="Doctor", end="2027-01-31T17:00:30+09:00")["preview"]
    assert '    new title: "Doctor"\n' in preview
    assert "    new end: Sun 31 Jan 2027, 17:00:30 (UTC+09:00)" in preview
    preview = _update(session, all_day=True, start="2027-02-01", end="2027-02-02")["preview"]
    assert "    all day\n    new start: Mon 01 Feb 2027\n    new end: Tue 02 Feb 2027" in preview
    assert "it stays as long as it was" in _update(session, start=NEW["start"])["preview"]
    preview = _prepare(session, "calendar", **NEW, location="Kobe", alert_minutes=5)["preview"]
    assert "location: \n    \u2502 Kobe" in preview and "alert: 5 minutes before" in preview
    day = {**NEW, "all_day": True, "start": "2027-02-01", "end": "2027-02-02"}
    assert "Tue 02 Feb 2027, all day" in _prepare(session, "calendar", **day)["preview"]


@pytest.mark.parametrize(
    "written",
    [
        "2027-02-01T12:00+09:00",
        "2027-02-01 12:00:00+09:00",
        "20270201T120000+0900",
        "2027-W05-1T12:00:00.5+09:00",
    ],
)
def test_times_are_sent_in_one_form(session: Any, written: str) -> None:
    sent = _prepare(session, "calendar", **{**NEW, "start": written})["params"]["start"]
    assert sent == "2027-02-01T12:00:00+09:00"
    assert _update(session, start=written)["params"]["start"] == sent
    new = {"action": "create", "list_id": "l-1", "title": "x"}
    assert _prepare(session, "reminders", **new, due=written)["params"]["due"] == sent
    look = _prepare(session, "calendar", action="events", start=written, end=RANGE["end"])
    assert look["params"]["start"] == sent


@pytest.mark.parametrize(
    "args",
    [
        {"end": "2027-01-31T14:59:00+09:00"},
        {"start": "2027-02-01T12:00:00+09:00", "end": "2027-02-01T11:00:00+09:00"},
        {"start": "2027-02-01T12:00:00+09:00:30"},
    ],
)
def test_times_the_phone_would_refuse_are_not_asked_about(session: Any, args: Any) -> None:
    assert "execute" not in _update(session, **args)


def test_entries_in_a_read_only_place_are_not_asked_about(session: Any) -> None:
    _show(session, calendar_id="cal-2")
    assert "cannot be changed" in _update(session, title="x")["error"]
    delete = _prepare(session, "calendar", action="delete", id="ev-1")
    assert "cannot be changed" in delete["error"]
    session._device_client.answers["reminder_lists"] = {
        "lists": [{"id": "l-1", "name": "Shared", "writable": False}]
    }
    _run(session, "reminders", action="lists")
    assert (
        "cannot be changed" in _prepare(session, "reminders", action="complete", id="r-1")["error"]
    )
    _show(session, calendar_id="not listed")  # unknown: the phone decides
    assert "execute" in _update(session, title="x")


# -- which device, and what an error means -------------------------------------


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("calendar", NEW),
        ("calendar", {"action": "update", "id": "ev-1", "title": "x"}),
        ("calendar", {"action": "delete", "id": "ev-1"}),
        ("calendar", {"action": "events", **RANGE, "calendar_id": "cal-1"}),
        ("reminders", {"action": "create", "list_id": "l-1", "title": "x"}),
        ("reminders", {"action": "complete", "id": "r-1"}),
        ("reminders", {"action": "items", "list_id": "l-1"}),
    ],
)
def test_an_entry_is_looked_for_on_its_own_device(session: Any, tool: str, args: Any) -> None:
    session._device_client.here = [MAC, PHONE]
    assert _prepare(session, tool, **args)["device_id"] == "phone"
    assert "another device" in _prepare(session, tool, **args, device="My Mac")["error"]
    session._device_client.here = [MAC]  # never moved to the other one
    assert "not connected" in _prepare(session, tool, **args)["error"]


@pytest.mark.parametrize(
    ("error", "unclear"),
    [
        (DeviceError("timeout"), True),
        (DeviceError("disconnected"), True),
        (DeviceError("cancelled"), True),
        (DeviceError("disconnected", undone=True), False),
        (DeviceError("cancelled", undone=True), False),
        (DeviceError("failed", "title is empty"), False),
        (DeviceError("stopped"), True),  # may have come in the middle of a save
        (DeviceError("stale"), False),
        (DeviceError("off"), False),
        (DeviceError("busy"), False),
    ],
)
def test_unclear_is_said_only_where_it_is(session: Any, error: DeviceError, unclear: bool) -> None:
    session._device_client.answers["calendar_create"] = error
    assert ("may or may not" in _run(session, "calendar", **NEW)) is unclear


def test_a_chat_stays_with_its_device(session: Any) -> None:
    client = session._device_client
    client.here = [MAC, PHONE]  # the Mac was used last, by something else
    look = {"action": "calendars"}
    assert _prepare(session, "calendar", **look)["device_id"] == "phone"
    client.here = [MAC]
    assert "Calendars on My Mac" in _run(session, "calendar", **look)
    client.here = [PHONE, MAC]
    assert _prepare(session, "calendar", **look)["device_id"] == "mac"
    assert _prepare(session, "reminders", action="lists")["device_id"] == "phone"


def test_the_model_learns_of_the_other_device_and_can_look_there(session: Any) -> None:
    client = session._device_client
    look = {"action": "calendars"}
    assert "also connected" not in _run(session, "calendar", **look)
    client.here = [PHONE, MAC, {**MAC, "device_id": "x", "name": "Old", "capabilities": []}]
    out = _run(session, "calendar", **look)
    assert 'also connected, perhaps with other entries: "My Mac"; see `device`' in out
    item = _prepare(session, "calendar", **look, device="My Mac")
    assert item["device_id"] == "mac" and "on My Mac" in item["preview"]
    error = _prepare(session, "calendar", **look, device="Old")["error"]
    assert "no device with this name" in error and '"My iPhone", "My Mac"' in error
    client.here = [PHONE, MAC, {**MAC, "device_id": "mac-2"}]
    assert "mac, mac-2" in _prepare(session, "calendar", **look, device="My Mac")["error"]
    assert _prepare(session, "calendar", **look, device="mac-2")["device_id"] == "mac-2"


@pytest.mark.parametrize("code", ["locked", "off", "permission"])
def test_only_a_look_goes_to_the_other_device(session: Any, code: str) -> None:
    client = session._device_client
    client.here = [MAC, PHONE]
    session._agenda_seen.device.clear()
    client.on_mac = {"calendar_list": DeviceError(code), "calendar_create": DeviceError(code)}
    look = {"action": "calendars"}
    assert (
        "on My Mac, or another device of yours" in _prepare(session, "calendar", **look)["preview"]
    )
    out = _run(session, "calendar", **look)
    assert out.startswith("My Mac could not be read: ") and "Calendars on My iPhone" in out
    assert _prepare(session, "calendar", **look)["device_id"] == "phone"
    # Not when the Mac was asked for by name, and never for a change.
    assert _run(session, "calendar", **look, device="My Mac").startswith("Error")
    client.on_mac.pop("calendar_list")
    _run(session, "calendar", **look, device="My Mac")
    client.sent.clear()
    assert _run(session, "calendar", **NEW).startswith("Error")
    assert [device for device, _, _ in client.sent] == ["mac"]


def test_taking_access_away_during_a_look_is_final(session: Any) -> None:
    client = session._device_client
    client.here = [MAC, PHONE]
    session._agenda_seen.device.clear()
    # What the apps send then, with the code of a device that is only not ready.
    reduced = DeviceError("off", "Stopped: access was changed in the pebble app. Look again.")
    client.on_mac = {"calendar_list": reduced}
    client.sent.clear()
    assert _run(session, "calendar", action="calendars").startswith("Error")
    assert [device for device, _, _ in client.sent] == ["mac"]


@pytest.mark.parametrize("code", ["stopped", "denied", "timeout", "failed"])
def test_a_look_that_failed_otherwise_stays_there(session: Any, code: str) -> None:
    client = session._device_client
    client.here = [PHONE, MAC]
    client.answers["calendar_list"] = DeviceError(code)
    client.sent.clear()
    assert _run(session, "calendar", action="calendars").startswith("Error")
    assert [device for device, _, _ in client.sent] == ["phone"]


def test_a_device_that_is_just_gone_is_passed_over(session: Any) -> None:
    client = session._device_client
    client.here = [MAC, PHONE]
    session._agenda_seen.device.clear()
    client.on_mac = {
        action: DeviceError("disconnected", undone=True)
        for action in ("calendar_list", "calendar_create")
    }
    assert "Calendars on My iPhone" in _run(session, "calendar", action="calendars")


@pytest.mark.parametrize("code", ["denied", "stopped", "cancelled"])
def test_a_no_on_the_second_device_is_final(session: Any, code: str) -> None:
    client = session._device_client
    client.here = [MAC, PHONE, {**PHONE, "device_id": "third"}]
    session._agenda_seen.device.clear()
    client.on_mac = {"calendar_list": DeviceError("off")}
    client.answers["calendar_list"] = DeviceError(code)
    client.sent.clear()
    assert _run(session, "calendar", action="calendars").startswith("Error")
    assert [device for device, _, _ in client.sent] == ["mac", "phone"]


def _unclear(
    s: Any, tool: str = "calendar", device: str = "phone", name: str = "", **new: Any
) -> None:
    """An add that perhaps was saved."""
    args = new or (NEW if tool == "calendar" else {**MILK})
    plan = agenda.plan(tool, args, s._agenda_seen)
    s._agenda_seen.unclear(plan, device, name or "My iPhone")


def test_nothing_is_added_twice_on_two_devices(
    session: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = session._device_client
    client.here = [PHONE, MAC]
    early = _prepare(session, "calendar", **NEW)
    storage.add_device_grant("ws-1", "c", early["grant"], "ann")
    assert early["routine"]
    _unclear(session, device="mac", name="My Mac")
    # Prepared before that, so nobody was told.
    client.sent.clear()
    assert "Nothing was done" in session._exec_agenda(early)[1] and not client.sent
    assert storage.take_device_grant("ws-1", "c", early["grant"], 9e9) == ""
    item = _prepare(session, "calendar", **NEW)
    assert not item["routine"] and "unclear whether My Mac saved a change" in item["preview"]
    assert session._exec_agenda(item)[1].startswith("Done on My iPhone")
    # A reminder is something else, and after ten minutes the other device shows it.
    assert _prepare(session, "reminders", action="create", list_id="l-1", title="x")["routine"]
    now = time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: now + agenda.DOUBT_SECONDS + 1)
    assert _prepare(session, "calendar", **NEW)["routine"]


def test_only_an_unclear_change_counts_as_perhaps_saved(session: Any) -> None:
    client, seen = session._device_client, session._agenda_seen
    for error, name in ((DeviceError("denied"), ""), (DeviceError("timeout"), "My iPhone")):
        client.answers["calendar_create"] = error
        _run(session, "calendar", **NEW)
        assert seen.doubt("calendar", "mac") == seen.doubt("calendar", "phone") == name


def test_a_look_in_vain_leaves_no_doubt(session: Any) -> None:
    session._device_client.answers["calendar_events"] = DeviceError("timeout")
    _run(session, "calendar", action="events", **RANGE)
    assert _prepare(session, "calendar", **NEW)["routine"]


@pytest.mark.parametrize("code", ["timeout", "disconnected", "cancelled", "stopped"])
def test_nothing_is_added_twice_on_one_device(
    session: Any, monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    client, events = session._device_client, {"action": "events", **RANGE}
    client.answers["calendar_create"] = DeviceError(code)
    _run(session, "calendar", **NEW)
    client.answers["calendar_create"] = ANSWERS["calendar_create"]
    item = _prepare(session, "calendar", **NEW)
    assert not item["routine"] and "unclear whether My iPhone saved" in item["preview"]
    # Time does not settle it, nor names of calendars, nor a failed look.
    now = time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: now + agenda.DOUBT_SECONDS + 1)
    _run(session, "calendar", action="calendars")
    assert not _prepare(session, "calendar", **NEW)["routine"]
    client.answers["calendar_events"] = DeviceError("failed")
    _run(session, "calendar", **events)
    assert not _prepare(session, "calendar", **NEW)["routine"]
    client.answers["calendar_events"] = ANSWERS["calendar_events"]
    _run(session, "calendar", **events)
    assert _prepare(session, "calendar", **NEW)["routine"]


def test_a_look_that_began_before_settles_nothing(session: Any) -> None:
    client = session._device_client
    real = client.request

    def request(*args: Any, **more: Any) -> Any:
        _unclear(session)  # by a call beside it
        return real(*args, **more)

    client.request = request
    _run(session, "calendar", action="events", **RANGE)
    assert not _prepare(session, "calendar", **NEW)["routine"]


DAY = {"all_day": True, "start": "2027-02-01", "end": "2027-02-02"}
LATE = "2027-02-01T12:00:00+09:00"


def _from(start: str, end: str, **more: Any) -> dict[str, Any]:
    return {"start": start, "end": end, **more}


@pytest.mark.parametrize(
    ("new", "look", "shows"),
    [
        ({}, RANGE, True),
        ({}, {**RANGE, "calendar_id": "cal-1"}, True),
        ({}, {**RANGE, "calendar_id": "cal-2"}, False),
        ({}, {**RANGE, "query": "Lunch"}, False),
        ({}, _from("2027-02-08T00:00:00+09:00", "2027-02-15T00:00:00+09:00"), False),
        # The same moment, written with another offset; the end is not part of a look.
        ({}, _from("2027-02-01T03:00:00+00:00", "2027-02-01T04:00:00+00:00"), True),
        ({}, _from("2027-02-01T03:00:01+00:00", "2027-02-01T04:00:00+00:00"), False),
        ({}, _from("2027-02-01T00:00:00+09:00", LATE), False),
        # The device may see the day in any zone.
        (DAY, _from("2027-02-01T00:00:00+09:00", "2027-02-02T00:00:00+09:00"), True),
        (DAY, _from("2027-02-01T00:00:00-08:00", "2027-02-02T00:00:00-08:00"), True),
        *(
            (DAY, _from(f"2027-02-01T00:00:00{zone}", f"2027-02-02T00:00:00{zone}"), True)
            for zone in ("+14:00", "+12:00", "-10:00", "-12:00")
        ),
        (DAY, _from("2027-02-01T00:00:00+13:00", "2027-02-01T23:59:59+13:00"), False),
        (DAY, _from("2027-02-01T00:00:01-11:00", "2027-02-02T00:00:00-11:00"), False),
        (DAY, _from("2027-02-01T19:00:00+09:00", "2027-02-03T00:00:00+09:00"), False),
        (DAY, _from("2027-01-31T00:00:00+09:00", "2027-02-01T21:00:00+09:00"), False),
        (DAY, _from("2027-02-03T00:00:00+09:00", "2027-02-05T00:00:00+09:00"), False),
    ],
)
def test_only_a_look_at_its_place_and_time_shows_a_new_event(
    session: Any, new: dict[str, Any], look: dict[str, Any], shows: bool
) -> None:
    _unclear(session, **{**NEW, **new})
    _run(session, "calendar", action="events", **look)
    assert _prepare(session, "calendar", **NEW)["routine"] is shows


@pytest.mark.parametrize("due", [{}, {"due": "2027-03-01"}])
def test_only_the_open_ones_of_its_list_show_a_new_reminder(session: Any, due: Any) -> None:
    client = session._device_client
    _unclear(session, "reminders", **MILK, **due)
    session._agenda_seen.add("list", "phone", {"id": "l-2", "name": "Work", "writable": True})
    client.answers["reminder_items"] = {"items": [ITEM], "more": False}
    for look in ({"done": True}, {"list_id": "l-2"}):
        _run(session, "reminders", action="items", **look)
        assert not _prepare(session, "reminders", **MILK)["routine"]
    _run(session, "reminders", action="items", list_id="l-1")
    assert _prepare(session, "reminders", **MILK)["routine"]


@pytest.mark.parametrize(
    "answer",
    [
        {"events": [EVENT], "more": True},
        {"events": [EVENT]},
        {"events": [EVENT, 5], "more": False},
        {"more": False},
    ],
)
def test_a_look_that_left_something_out_shows_nothing_new(session: Any, answer: Any) -> None:
    _unclear(session)
    session._device_client.answers["calendar_events"] = answer
    _run(session, "calendar", action="events", **RANGE)
    assert not _prepare(session, "calendar", **NEW)["routine"]


def test_a_look_the_model_got_only_a_part_of_shows_nothing_new(session: Any) -> None:
    _unclear(session)
    look = _prepare(session, "calendar", action="events", **RANGE)
    text = session._exec_agenda(look)[1]
    session._agenda_seen.delivered("c", text[:-5])
    assert not _prepare(session, "calendar", **NEW)["routine"]


def test_every_unclear_add_has_to_be_looked_for(session: Any) -> None:
    march = _from("2027-03-05T12:00:00+09:00", "2027-03-05T13:00:00+09:00")
    _unclear(session, **{**NEW, **march})
    _unclear(session)
    _run(session, "calendar", action="events", **RANGE)
    assert not _prepare(session, "calendar", **NEW)["routine"]
    around = _from("2027-03-05T00:00:00+09:00", "2027-03-06T00:00:00+09:00")
    _run(session, "calendar", action="events", **around)
    assert _prepare(session, "calendar", **NEW)["routine"]


def test_any_list_settles_another_unclear_change(session: Any) -> None:
    session._agenda_seen.unclear(
        agenda.plan("calendar", {"action": "delete", "id": "ev-1"}, session._agenda_seen),
        "phone",
        "My iPhone",
    )
    _run(session, "reminders", action="items")  # not one of the other tool
    assert not _prepare(session, "calendar", **NEW)["routine"]
    session._device_client.answers["calendar_events"] = {"events": [], "more": True}
    look = _prepare(session, "calendar", action="events", **RANGE, query="x")
    session._exec_agenda(look)
    assert _prepare(session, "calendar", **NEW)["routine"]


def test_each_device_has_its_own_doubt(session: Any) -> None:
    seen = session._agenda_seen
    _unclear(session, device="mac", name="My Mac")
    _unclear(session)
    assert seen.doubt("calendar", "phone") == "My Mac and My iPhone"
    _run(session, "calendar", action="events", **RANGE)
    assert seen.doubt("calendar", "phone") == "My Mac"
    assert seen.doubt("calendar", "mac") == "My Mac and My iPhone"


def _chat(owner: str, ws_id: str) -> Any:
    s = make_session(user_id=owner, ws_id=ws_id)
    s.person_writing = owner
    _run(s, "calendar", action="calendars")
    return s


def test_only_the_owners_own_chats_know_of_it(
    session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    other, bob = _chat("ann", "ws-2"), _chat("bob", "ws-3")
    client = session._device_client
    client.answers["calendar_create"] = DeviceError("timeout")
    _run(session, "calendar", **NEW)
    item = _prepare(other, "calendar", **NEW)
    assert not item["routine"] and "unclear whether My iPhone saved" in item["preview"]
    item = _prepare(bob, "calendar", **NEW)
    assert item["routine"] and "unclear" not in item["preview"]
    # Each chat has to look for itself, or wait.
    _run(session, "calendar", action="events", **RANGE)
    assert _prepare(session, "calendar", **NEW)["routine"]
    assert not _prepare(other, "calendar", **NEW)["routine"]
    now = time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: now + agenda.DOUBT_SECONDS + 1)
    assert _prepare(other, "calendar", **NEW)["routine"]
    _unclear(other, device="mac", name="My Mac")
    assert [d.device_id for d in agenda._DOUBTS] == ["mac"]  # old ones are dropped


def test_an_id_does_not_go_to_the_other_device(session: Any) -> None:
    client = session._device_client
    client.here = [PHONE, MAC]
    client.answers["calendar_events"] = DeviceError("locked")
    item = _prepare(session, "calendar", action="events", **RANGE, calendar_id="cal-1")
    assert item["plan"].device_id == "phone" and "another device" not in item["preview"]
    client.sent.clear()
    assert session._exec_agenda(item)[1].startswith("Error")
    assert [device for device, _, _ in client.sent] == ["phone"]


def test_a_reminder_without_a_due_time_says_so(session: Any) -> None:
    session._agenda_seen.add("reminder", "phone", {**ITEM, "due": None})
    params = _prepare(session, "reminders", action="complete", id="r-1")["params"]
    assert params["expect"] == {"title": "Milk", "due": ""}


# -- what counts as read -------------------------------------------------------


def _shown_by(s: Any, monkeypatch: pytest.MonkeyPatch, final: Any) -> None:
    """The phone lists an event, and the conversation passes *final* of it on."""
    from pebble.core.providers._protocol import StreamChunk, ToolCallDelta

    s._device_client.answers["calendar_events"] = {"events": [{**EVENT, "notes": "key sk-1"}]}
    look = _prepare(s, "calendar", action="events", **RANGE)
    calls = iter(
        [
            [
                StreamChunk(tool_call_deltas=[ToolCallDelta(index=0, id="c", name="calendar")]),
                StreamChunk(finish_reason="tool_calls"),
            ],
            [StreamChunk(content_delta="done", finish_reason="stop")],
        ]
    )
    monkeypatch.setattr(s, "_create_stream_with_retry", lambda msgs: iter(next(calls)))
    monkeypatch.setattr(s, "_execute_tools", lambda calls: ([s._exec_agenda(look)], ""))
    guard = SimpleNamespace(output_guard=True, output_guard_llm=False)
    monkeypatch.setattr(type(s), "_judge_cfg", property(lambda self: guard))
    monkeypatch.setattr(s, "_evaluate_output", lambda _id, text, *a, **k: (final(text), None))
    monkeypatch.setattr(s, "ui", MagicMock())
    s.send("look")
    assert [t for t in s.messages if t.role == "tool"]


@pytest.mark.parametrize("redacted", [False, True])
def test_only_what_the_model_got_counts_as_read(
    session: Any, storage: Any, monkeypatch: pytest.MonkeyPatch, redacted: bool
) -> None:
    _shown_by(
        session, monkeypatch, lambda t: t.replace("sk-1", "[REDACTED:key]") if redacted else t
    )
    item = _update(session, notes="new")
    assert ("action=read" in item.get("error", "")) is redacted


def test_what_was_read_counts_for_five_minutes(
    session: Any, storage: Any, monkeypatch: Any
) -> None:
    _show(session, notes="old")
    now = time.monotonic()
    item = _update(session, notes="new")
    other = _update(session, title="x")
    storage.add_device_grant("ws-1", "c", item["grant"], "ann")
    monkeypatch.setattr(agenda.time, "monotonic", lambda: now + 290)
    assert "execute" in _update(session, notes="new")
    monkeypatch.setattr(agenda.time, "monotonic", lambda: now + 310)
    assert "last 5 minutes" in _update(session, notes="new")["error"]
    # Also when the card was answered late: the owner approved replacing old text.
    sent = len(session._device_client.sent)
    assert "Nothing was done" in session._exec_agenda(item)[1]
    assert len(session._device_client.sent) == sent
    assert storage.take_device_grant("ws-1", "c", item["grant"], 9e9) == ""
    assert "Done" in session._exec_agenda(other)[1]


def test_an_entry_that_came_again_is_not_read_by_the_old_text(session: Any) -> None:
    _show(session, notes="old")
    seen = session._agenda_seen
    seen.sent("x", "text", "event", [seen.get("event", "ev-1")[1]])
    seen.add("event", "phone", {**EVENT, "notes": "newer"})
    seen.delivered("x", "text")
    assert "execute" not in _update(session, notes="new")


def test_the_phone_compares_the_text_that_is_replaced(session: Any) -> None:
    _show(session, notes="old\n notes ", location="Kobe")
    params = _update(session, notes="new")["params"]
    assert params["expect"]["notes"] == "old\n notes " and "location" not in params["expect"]
    params = _update(session, notes="", location="x")["params"]
    assert params["expect"]["location"] == "Kobe"


def test_events_with_others_are_refused_without_asking(session: Any) -> None:
    _show(session, others=True)
    for args in ({"action": "update", "title": "x"}, {"action": "delete"}):
        assert "other people" in _prepare(session, "calendar", id="ev-1", **args)["error"]
    _show(session, others=False)
    assert "execute" in _update(session, title="x")


def test_reading_again_needs_the_owner(session: Any) -> None:
    item = _prepare(session, "calendar", action="read", id="ev-1")
    session.person_writing = ""
    assert "only the owner" in session._exec_agenda(item)[1]
