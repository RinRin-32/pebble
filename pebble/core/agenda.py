"""The ``calendar`` and ``reminders`` tools: what a call means, and how it reads.

A change is described to the person with the title and time that pebble has seen
on the device, and the device gets those back as ``expect``: if the entry is a
different one by then, nothing happens.  So only entries that were listed in this
chat can be changed.
"""

from __future__ import annotations

import time
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from pebble.core import approval_text
from pebble.core.computer import line

if TYPE_CHECKING:
    from collections.abc import Callable

MAX_DAYS = 62
_MAX_TITLE = 500
_MAX_NOTES = 5_000
_MAX_SEEN = 2_000
_MAX_ALERT = 4 * 7 * 24 * 60
_MAX_SHOWN = 500  # of one field, in a list of entries
# How long text that was read may be replaced.  The device compares it as well,
# but older apps ignore that, and somebody may write on the device meanwhile.
READ_SECONDS = 300
# How long it may take until one device shows what was added on another.
DOUBT_SECONDS = 600
_LONG = ("location", "notes")

LOOKS = {
    "calendar": {"calendars": "calendar_list", "events": "calendar_events"},
    "reminders": {"lists": "reminder_lists", "items": "reminder_items"},
}
CHANGES = {
    "calendar": {
        "create": "calendar_create",
        "update": "calendar_update",
        "delete": "calendar_delete",
    },
    "reminders": {"create": "reminder_create", "complete": "reminder_complete"},
}


@dataclass
class Plan:
    """One request to the device, and what the person reads about it."""

    action: str  # as in the protocol
    params: dict[str, Any]
    title: str
    lines: list[str] = field(default_factory=list)
    changes: bool = False
    device_id: str = ""  # where the entry lives; empty: any device that can
    entry: tuple[str, str] | None = None  # shown from memory, nothing is sent
    until: float = float("inf")  # monotonic time after which it is not sent

    @property
    def tool(self) -> str:
        return "calendar" if self.action.startswith("calendar") else "reminders"


@dataclass(frozen=True, eq=False)
class _Doubt:
    """A change that may have been saved."""

    owner: str
    tool: str
    device_id: str
    device: str
    when: float
    added: dict[str, Any] | None  # the new entry; None: another change


_DOUBTS: list[_Doubt] = []  # of all chats on this node


@dataclass(frozen=True)
class _Look:
    """A list of entries the device sent, asked for at *when*."""

    tool: str
    device_id: str
    when: float
    params: dict[str, Any]
    whole: bool  # the device left nothing out

    def settles(self, doubt: _Doubt, arrived: bool) -> bool:
        """Whether it shows if the change was saved.  *arrived*: the model got all of it."""
        if (doubt.tool, doubt.device_id) != (self.tool, self.device_id) or doubt.when >= self.when:
            return False
        new, asked = doubt.added, self.params
        if new is None:
            return True
        if not (self.whole and arrived) or asked.get("query"):
            return False
        place = "calendar_id" if self.tool == "calendar" else "list_id"
        if asked.get(place, new[place]) != new[place]:
            return False
        if self.tool == "reminders":  # these are listed whenever they are due
            return asked["done"] is False
        first, last = (datetime.fromisoformat(asked[key]) for key in ("start", "end"))
        if not new["all_day"]:
            return first <= datetime.fromisoformat(new["start"]) < last
        # All of that day, as the look sees it, or else a part of it in every zone:
        # the device takes the day in its own.
        day = datetime.fromisoformat(new["start"])
        after = day + timedelta(days=1)
        if first <= day.replace(tzinfo=first.tzinfo) and last >= after.replace(tzinfo=last.tzinfo):
            return True
        east, west = (day.replace(tzinfo=timezone(timedelta(hours=h))) for h in (14, -12))
        return first < east + timedelta(days=1) and last > west


class Seen:
    """Calendars, lists and entries this chat has been shown, by id."""

    def __init__(self, owner: str) -> None:
        self._owner = owner
        self._rows: dict[tuple[str, str], tuple[str, dict[str, Any]]] = {}
        # When the model got the whole location and notes of an entry.
        self._read: dict[tuple[str, str], float] = {}
        # call id -> the text that shows entries in full, and which these are
        self._sent: dict[str, tuple[str, list[tuple[str, dict[str, Any]]], _Look | None]] = {}
        # tool -> the device this chat uses for it
        self.device: dict[str, str] = {}
        self._doubts: list[_Doubt] = []  # of this chat
        self._settled: set[_Doubt] = set()  # also those of other chats

    def unclear(self, made: Plan, device_id: str, device: str) -> None:
        """A change may have been saved."""
        now = time.monotonic()
        for old in list(_DOUBTS):
            if now - old.when >= DOUBT_SECONDS:
                with suppress(ValueError):  # another chat was faster
                    _DOUBTS.remove(old)
        added = made.params if made.action in ("calendar_create", "reminder_create") else None
        doubt = _Doubt(self._owner, made.tool, device_id, device, now, added)
        self._doubts.append(doubt)
        _DOUBTS.append(doubt)

    def _settle(self, look: _Look, *, arrived: bool) -> None:
        for doubt in (*self._doubts, *list(_DOUBTS)):
            if look.settles(doubt, arrived):
                self._settled.add(doubt)

    def doubt(self, tool: str, device_id: str) -> str:
        """The devices that may have saved a change nobody has seen, or "".

        On *device_id* a look settles it.  Another device needs time to show it.
        """
        names = []
        for doubt in (*self._doubts, *list(_DOUBTS)):
            if (doubt.owner, doubt.tool) != (self._owner, tool) or doubt.device in names:
                continue
            open_ = time.monotonic() - doubt.when < DOUBT_SECONDS
            if doubt.device_id == device_id:
                open_ = (open_ or doubt in self._doubts) and doubt not in self._settled
            if open_:
                names.append(doubt.device)
        return " and ".join(names)

    def add(self, kind: str, device_id: str, row: Any) -> None:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            return
        if len(self._rows) >= _MAX_SEEN:
            self.forget(*next(iter(self._rows)))
        self._rows[(kind, row["id"])] = (device_id, row)
        self._read.pop((kind, row["id"]), None)

    def sent(
        self,
        call_id: str,
        text: str,
        kind: str,
        rows: list[dict[str, Any]],
        look: _Look | None = None,
    ) -> None:
        """*text* is on its way to the model and shows *rows* in full."""
        if look:
            self._settle(look, arrived=False)
        if len(self._sent) >= 50:
            self._sent.pop(next(iter(self._sent)))
        self._sent[call_id] = (text, [(kind, row) for row in rows], look)

    def delivered(self, call_id: str, text: str) -> None:
        """What the model really got: it may have been cut or redacted on the way."""
        sent, rows, look = self._sent.pop(call_id, ("", [], None))
        if look and sent == text:
            self._settle(look, arrived=True)
        for kind, row in rows if sent == text else []:
            known = self._rows.get((kind, str(row.get("id"))))
            if known and known[1] is row:
                self._read[(kind, row["id"])] = time.monotonic()

    def read_until(self, kind: str, row_id: str) -> float:
        """Until when the text of this entry may be replaced; monotonic time."""
        return self._read.get((kind, row_id), float("-inf")) + READ_SECONDS

    def get(self, kind: str, row_id: str) -> tuple[str, dict[str, Any]]:
        try:
            return self._rows[(kind, row_id)]
        except KeyError:
            raise ValueError(f"no {kind} with id {row_id!r} was listed in this chat") from None

    def forget(self, kind: str, row_id: str) -> None:
        self._rows.pop((kind, row_id), None)
        self._read.pop((kind, row_id), None)

    def _place(self, kind: str, row_id: Any) -> dict[str, Any]:
        row = self._rows.get((kind, row_id)) if isinstance(row_id, str) else None
        return row[1] if row else {}

    def name(self, kind: str, row_id: Any) -> str:
        return line(self._place(kind, row_id).get("name"))

    def read_only(self, kind: str, row_id: Any) -> bool:
        """Whether this calendar or list was listed, and as one that cannot be changed."""
        place = self._place(kind, row_id)
        return bool(place) and place.get("writable") is not True


# -- reading arguments ---------------------------------------------------------


def _text(args: dict[str, Any], key: str, limit: int = _MAX_TITLE) -> str | None:
    """The argument, or None when it was left out."""
    value = args.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{key} must be text")
    if len(value) > limit:
        raise ValueError(f"{key} is longer than {limit} characters")
    if approval_text.too_long(value):
        raise ValueError(f"{key} is too long to approve, at most {approval_text.MAX_LINES} lines")
    return value.strip()


def _needed(args: dict[str, Any], key: str) -> str:
    value = _text(args, key)
    if not value:
        raise ValueError(f"{key} is needed")
    return value


def _bool(args: dict[str, Any], key: str, default: bool) -> bool:
    value = args.get(key)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be true or false")
    return value


def _when(value: str, key: str, all_day: bool = False) -> date:
    """A date for all-day entries, else a time with its offset."""
    try:
        if all_day:
            return date.fromisoformat(value)
        moment = datetime.fromisoformat(value)
    except ValueError:
        example = "2027-01-31" if all_day else "2027-01-31T15:00:00+09:00"
        raise ValueError(f"{key} must look like {example} (got {value[:40]!r})") from None
    offset = moment.utcoffset()
    if offset is None or offset.total_seconds() % 60:
        raise ValueError(f"{key} needs an offset, like 2027-01-31T15:00:00+09:00")
    return moment.replace(microsecond=0)


def _due(value: str) -> date:
    return _when(value, "due", all_day=len(value) == 10)


def _iso(moment: date) -> str:
    """The one way to write a time that every device reads."""
    return moment.isoformat()


def show_time(value: Any) -> str:
    """``Sun 31 Jan 2027, 15:00 (UTC+09:00)``; anything unreadable as it is."""
    text = line(value, 40)
    try:
        if len(text) == 10:
            return date.fromisoformat(text).strftime("%a %d %b %Y")
        moment = datetime.fromisoformat(text)
        clock = "%H:%M:%S" if moment.second or moment.microsecond else "%H:%M"
        return moment.strftime(f"%a %d %b %Y, {clock} (%Z)").replace(" ()", "")
    except ValueError:
        return text or "(no time)"


def _span(start: Any, end: Any) -> str:
    return show_time(start) if start == end else f"{show_time(start)} to {show_time(end)}"


def _visible(text: str) -> str:
    """All of a longer text, every line marked as not ours."""
    return "\n" + approval_text.typed(text) if text else "(empty)"


def _words(row: dict[str, Any], key: str) -> str:
    value = row.get(key)
    return value if isinstance(value, str) else ""


def _name(row: dict[str, Any]) -> str:
    """The whole title: two entries may differ only at the end of it."""
    return approval_text.visible(_words(row, "title"))


# -- calls ---------------------------------------------------------------------


def plan(tool: str, args: dict[str, Any], seen: Seen) -> Plan:
    """Check a call and describe it.  Raises ValueError with text for the model."""
    action = (_text(args, "action") or "").lower()
    known = [*LOOKS[tool], "read", *CHANGES[tool]]
    if action not in known:
        raise ValueError(f"action must be one of {', '.join(known)}")
    builders: dict[tuple[str, str], Callable[[], Plan]] = {
        ("calendar", "calendars"): lambda: Plan("calendar_list", {}, "list calendars"),
        ("calendar", "events"): lambda: _events(args, seen),
        ("calendar", "read"): lambda: _read(args, seen, "event"),
        ("calendar", "create"): lambda: _create_event(args, seen),
        ("calendar", "update"): lambda: _update_event(args, seen),
        ("calendar", "delete"): lambda: _delete_event(args, seen),
        ("reminders", "lists"): lambda: Plan("reminder_lists", {}, "list reminder lists"),
        ("reminders", "items"): lambda: _items(args, seen),
        ("reminders", "read"): lambda: _read(args, seen, "reminder"),
        ("reminders", "create"): lambda: _create_item(args, seen),
        ("reminders", "complete"): lambda: _complete_item(args, seen),
    }
    return builders[(tool, action)]()


def _read(args: dict[str, Any], seen: Seen, kind: str) -> Plan:
    entry_id = _needed(args, "id")
    device_id, row = seen.get(kind, entry_id)
    title = f'read {kind} "{_name(row)}"'
    return Plan("read", {}, title, device_id=device_id, entry=(kind, entry_id))


def _events(args: dict[str, Any], seen: Seen) -> Plan:
    first, last = _when(_needed(args, "start"), "start"), _when(_needed(args, "end"), "end")
    start, end = _iso(first), _iso(last)
    if not first <= last <= first + timedelta(days=MAX_DAYS):
        raise ValueError(f"end must be after start, at most {MAX_DAYS} days")
    params: dict[str, Any] = {"start": start, "end": end}
    title, device_id = f"look at events, {_span(start, end)}", ""
    if calendar_id := _text(args, "calendar_id"):
        device_id, calendar = seen.get("calendar", calendar_id)
        params["calendar_id"] = calendar_id
        title += f", in {line(calendar.get('name'))}"
    if query := _text(args, "query"):
        params["query"] = query
        title += f', with "{line(query)}"'
    return Plan("calendar_events", params, title, device_id=device_id)


def _writable(kind: str, row_id: str, seen: Seen) -> tuple[str, str]:
    device_id, row = seen.get(kind, row_id)
    if row.get("writable") is not True:
        raise ValueError(f"this {kind} cannot be changed")
    return device_id, line(row.get("name"))


def _texts(args: dict[str, Any]) -> dict[str, str]:
    """Location and notes, as far as they were given."""
    given = {"location": _text(args, "location"), "notes": _text(args, "notes", _MAX_NOTES)}
    return {key: value for key, value in given.items() if value is not None}


def _replace(key: str, value: str, event: dict[str, Any], seen: Seen) -> list[str]:
    """What the person reads when *value* takes the place of all that is there."""
    old = _words(event, key)
    if time.monotonic() > seen.read_until("event", event["id"]):
        raise ValueError(
            f"this replaces all of the {key}, and you have not seen all of this event in the"
            f" last {READ_SECONDS // 60} minutes. List the events again, use action=read if"
            " its text is cut, then give the complete new text"
        )
    if not old:
        return [f"{key}: {_visible(value)}"]
    if approval_text.too_long(old):
        raise ValueError(
            f"the current {key} is too long for the user to check. Ask them to change it themselves"
        )
    if not value:
        return [f"removes the {key}: {_visible(old)}"]
    return [
        f"replaces the current {key} with: {_visible(value)}",
        f"current {key}, will be gone: {_visible(old)}",
    ]


def _alert(args: dict[str, Any], params: dict[str, Any], lines: list[str]) -> None:
    alert = args.get("alert_minutes")
    if alert is not None:
        if isinstance(alert, bool) or not isinstance(alert, int) or not 0 <= alert <= _MAX_ALERT:
            raise ValueError(f"alert_minutes must be 0 to {_MAX_ALERT}")
        params["alert_minutes"] = alert
        lines.append(f"alert: {alert} minutes before")


def _create_event(args: dict[str, Any], seen: Seen) -> Plan:
    calendar_id, title = _needed(args, "calendar_id"), _needed(args, "title")
    device_id, calendar = _writable("calendar", calendar_id, seen)
    all_day = _bool(args, "all_day", False)
    first = _when(_needed(args, "start"), "start", all_day)
    last = _when(_needed(args, "end"), "end", all_day)
    if last < first:
        raise ValueError("end is before start")
    start, end = _iso(first), _iso(last)
    params: dict[str, Any] = {
        "calendar_id": calendar_id,
        "title": title,
        "start": start,
        "end": end,
        "all_day": all_day,
    }
    lines = [_span(start, end) + (", all day" if all_day else ""), f"calendar: {calendar}"]
    for key, value in _texts(args).items():
        params[key] = value
        lines.append(f"{key}: {_visible(value)}")
    _alert(args, params, lines)
    return Plan(
        "calendar_create",
        params,
        f'add event "{approval_text.visible(title)}"',
        lines,
        True,
        device_id,
    )


def _changeable(kind: str, row: dict[str, Any], place: str, seen: Seen) -> None:
    """Say no before the person is asked, where the device would say no after."""
    if not isinstance(row.get("title"), str):
        raise ValueError(f"the device sent no title for this {kind}, so it cannot be changed")
    if row.get("others") is True:
        raise ValueError(
            f"there are other people in this {kind}. Tell the user to change it themselves"
        )
    if seen.read_only(place, row.get(f"{place}_id")):
        raise ValueError(f"this {kind} is in a {place} that cannot be changed")


def _known_event(args: dict[str, Any], seen: Seen) -> tuple[str, dict[str, Any], dict[str, Any]]:
    event_id = _needed(args, "id")
    device_id, event = seen.get("event", event_id)
    _changeable("event", event, "calendar", seen)
    try:
        _when(_words(event, "start"), "start", event.get("all_day") is True)
    except ValueError:
        raise ValueError("the device sent no usable start for this event") from None
    expect = {"title": event.get("title"), "start": event.get("start")}
    return device_id, event, {"id": event_id, "expect": expect}


def _about(event: dict[str, Any], seen: Seen) -> list[str]:
    lines = [_span(event.get("start"), event.get("end"))]
    if calendar := seen.name("calendar", event.get("calendar_id")):
        lines.append(f"calendar: {calendar}")
    if event.get("repeats"):
        lines.append("repeats; only this one is changed")
    return lines


def _update_event(args: dict[str, Any], seen: Seen) -> Plan:
    device_id, event, params = _known_event(args, seen)
    if args.get("alert_minutes") is not None:
        raise ValueError(
            "the alert of an existing event cannot be changed. Tell the user to do it themselves"
        )
    lines = _about(event, seen)
    before, until = len(params), float("inf")
    if (title := _text(args, "title")) is not None:
        if not title:
            raise ValueError("title cannot be empty")
        params["title"] = title
        lines.append(f'new title: "{approval_text.visible(title)}"')
    was_all_day = event.get("all_day") is True
    all_day = _bool(args, "all_day", was_all_day)
    given = {key: _text(args, key) for key in ("start", "end")}
    times = {key: _when(value, key, all_day) for key, value in given.items() if value}
    start, end = times.get("start"), times.get("end")
    if all_day != was_all_day:
        if not start or not end:
            raise ValueError("changing all_day needs start and end")
        params["all_day"] = all_day
        lines.append("all day" if all_day else "no longer all day")
    for key, moment in times.items():
        params[key] = _iso(moment)
        lines.append(f"new {key}: {show_time(params[key])}")
    if end and end < (start or _when(event["start"], "start", all_day)):
        raise ValueError("end is before start")
    if start and not end:
        lines.append("it stays as long as it was")
    for key, text in _texts(args).items():
        params[key] = text
        lines += _replace(key, text, event, seen)
        params["expect"][key] = _words(event, key)
        until = seen.read_until("event", event["id"])
    if len(params) == before:
        raise ValueError("nothing to change was given")
    return Plan(
        "calendar_update",
        params,
        f'change event "{_name(event)}"',
        lines,
        True,
        device_id,
        until=until,
    )


def _delete_event(args: dict[str, Any], seen: Seen) -> Plan:
    device_id, event, params = _known_event(args, seen)
    title = f'delete event "{_name(event)}"'
    return Plan("calendar_delete", params, title, _about(event, seen), True, device_id)


def _items(args: dict[str, Any], seen: Seen) -> Plan:
    done = _bool(args, "done", False)
    params: dict[str, Any] = {"done": done}
    title, device_id = f"look at {'done' if done else 'open'} reminders", ""
    if list_id := _text(args, "list_id"):
        device_id, row = seen.get("list", list_id)
        params["list_id"] = list_id
        title += f" in {line(row.get('name'))}"
    return Plan("reminder_items", params, title, device_id=device_id)


def _create_item(args: dict[str, Any], seen: Seen) -> Plan:
    list_id, title = _needed(args, "list_id"), _needed(args, "title")
    device_id, name = _writable("list", list_id, seen)
    params: dict[str, Any] = {"list_id": list_id, "title": title}
    lines = [f"list: {name}"]
    if due := _text(args, "due"):
        due = params["due"] = _iso(_due(due))
        lines.insert(0, f"due {show_time(due)}")
    if notes := _text(args, "notes", _MAX_NOTES):
        params["notes"] = notes
        lines.append(f"notes: {_visible(notes)}")
    return Plan(
        "reminder_create",
        params,
        f'add reminder "{approval_text.visible(title)}"',
        lines,
        True,
        device_id,
    )


def _complete_item(args: dict[str, Any], seen: Seen) -> Plan:
    item_id = _needed(args, "id")
    device_id, item = seen.get("reminder", item_id)
    _changeable("reminder", item, "list", seen)
    done = _bool(args, "done", True)
    # A repeating reminder moves on to its next day under the same id.
    expect = {"title": item.get("title"), "due": _words(item, "due")}
    params = {"id": item_id, "expect": expect, "done": done}
    lines = [f"due {show_time(item.get('due'))}"] if item.get("due") else []
    if name := seen.name("list", item.get("list_id")):
        lines.append(f"list: {name}")
    title = f'mark reminder "{_name(item)}" as {"done" if done else "not done"}'
    return Plan("reminder_complete", params, title, lines, True, device_id)


# -- answers -------------------------------------------------------------------


def _short(row: dict[str, Any], key: str) -> str:
    """The field on one line with its line breaks spelled out, and marked when cut."""
    text = approval_text.visible(_words(row, key))
    if len(text) <= _MAX_SHOWN:
        return text
    return f"{text[:_MAX_SHOWN]} [cut here, {len(text)} characters in all; action=read shows them]"


def _is_short(row: dict[str, Any]) -> bool:
    return all(_short(row, k) == approval_text.visible(_words(row, k)) for k in _LONG)


def _event_row(event: dict[str, Any], seen: Seen) -> str:
    parts = [f'- "{_short(event, "title")}"', _span(event.get("start"), event.get("end"))]
    parts += [f"{k} {event[k]}" for k in ("start", "end") if isinstance(event.get(k), str)]
    if event.get("all_day") is True:
        parts.append("all day")
    if event.get("repeats"):
        parts.append("repeats")
    if calendar := seen.name("calendar", event.get("calendar_id")):
        parts.append(f"calendar {calendar}")
    for key in _LONG:
        if text := _short(event, key):
            parts.append(f"{key}: {text}")
    return "; ".join([*parts, f"id {line(event.get('id'), 300)}"])


def _item_row(item: dict[str, Any], seen: Seen) -> str:
    parts = [f'- [{"x" if item.get("done") is True else " "}] "{_short(item, "title")}"']
    if item.get("due"):
        parts.append(f"due {show_time(item.get('due'))}")
    if name := seen.name("list", item.get("list_id")):
        parts.append(f"list {name}")
    if notes := _short(item, "notes"):
        parts.append(f"notes: {notes}")
    return "; ".join([*parts, f"id {line(item.get('id'), 300)}"])


def _place_row(row: dict[str, Any], _seen: Seen) -> str:
    fixed = "" if row.get("writable") is True else "; read only"
    return f"- {line(row.get('name'))}{fixed}; id {line(row.get('id'), 300)}"


def read(made: Plan, seen: Seen, call_id: str) -> str:
    """One entry in full."""
    assert made.entry is not None
    kind, entry_id = made.entry
    _, row = seen.get(kind, entry_id)
    texts = {key: _words(row, key) for key in _LONG}
    head = (_event_row if kind == "event" else _item_row)({**row, **dict.fromkeys(_LONG)}, seen)
    text = "\n".join([head, *(f"{k}: {_visible(v)}" for k, v in texts.items() if v)])
    seen.sent(call_id, text, kind, [row])
    return text


def answer(
    made: Plan,
    data: dict[str, Any],
    device_id: str,
    device: str,
    seen: Seen,
    call_id: str = "",
    others: list[str] | None = None,
    moved: str = "",
    asked: float = float("-inf"),
) -> str:
    """Remember what the device sent, and write it out for the model.

    *others*: devices that were not asked and may have different entries.  *moved*:
    why it is not the device that was asked first.  *asked*: when, monotonic time.
    """
    on = f"on {line(device)}"
    key, kind, row = {
        "calendar_list": ("calendars", "calendar", _place_row),
        "calendar_events": ("events", "event", _event_row),
        "calendar_create": ("event", "event", _event_row),
        "calendar_update": ("event", "event", _event_row),
        "calendar_delete": ("", "event", _event_row),
        "reminder_lists": ("lists", "list", _place_row),
        "reminder_items": ("items", "reminder", _item_row),
        "reminder_create": ("item", "reminder", _item_row),
        "reminder_complete": ("item", "reminder", _item_row),
    }[made.action]
    if made.changes and "id" in made.params:
        seen.forget(kind, made.params["id"])
    raw = data.get(key) if key else None
    rows = [r for r in (raw if isinstance(raw, list) else [raw]) if isinstance(r, dict)]
    for entry in rows:
        seen.add(kind, device_id, entry)
    text = "\n".join(row(entry, seen) for entry in rows)
    if made.changes:
        text = f"Done {on}: {made.title}." + (f"\n{text}" if text else "")
    else:
        if data.get("more") is True:
            text += "\n(there are more; ask for a shorter time or one list)"
        text = f"{key.capitalize()} {on}:\n{text or '(none)'}"
        if others:
            names = " and ".join(f'"{name}"' for name in others)
            text += f"\n(also connected, perhaps with other entries: {names}; see `device`)"
        text = f"{moved}\n{text}" if moved else text
    look = None
    if made.action in ("calendar_events", "reminder_items"):
        whole = isinstance(raw, list) and len(raw) == len(rows) and data.get("more") is False
        look = _Look(made.tool, device_id, asked, made.params, whole)
    seen.sent(call_id, text, kind, list(filter(_is_short, rows)), look)
    return text
