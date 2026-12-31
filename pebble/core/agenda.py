"""The ``calendar`` and ``reminders`` tools: what a call means, and how it reads.

A change is described to the person with the title and time that pebble has seen
on the device, and the device gets those back as ``expect``: if the entry is a
different one by then, nothing happens.  So only entries that were listed in this
chat can be changed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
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


class Seen:
    """Calendars, lists and entries this chat has been shown, by id."""

    def __init__(self) -> None:
        self._rows: dict[tuple[str, str], tuple[str, dict[str, Any]]] = {}

    def add(self, kind: str, device_id: str, row: Any) -> None:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            return
        if len(self._rows) >= _MAX_SEEN:
            self._rows.pop(next(iter(self._rows)))
        self._rows[(kind, row["id"])] = (device_id, row)

    def get(self, kind: str, row_id: str) -> tuple[str, dict[str, Any]]:
        try:
            return self._rows[(kind, row_id)]
        except KeyError:
            raise ValueError(f"no {kind} with id {row_id!r} was listed in this chat") from None

    def forget(self, kind: str, row_id: str) -> None:
        self._rows.pop((kind, row_id), None)

    def name(self, kind: str, row_id: Any) -> str:
        row = self._rows.get((kind, row_id)) if isinstance(row_id, str) else None
        return line(row[1].get("name")) if row else ""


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
    if moment.tzinfo is None:
        raise ValueError(f"{key} needs an offset, like 2027-01-31T15:00:00+09:00")
    return moment


def _due(value: str) -> date:
    return _when(value, "due", all_day=len(value) == 10)


def show_time(value: Any) -> str:
    """``Sun 31 Jan 2027, 15:00 (UTC+09:00)``; anything unreadable as it is."""
    text = line(value, 40)
    try:
        if len(text) == 10:
            return date.fromisoformat(text).strftime("%a %d %b %Y")
        return datetime.fromisoformat(text).strftime("%a %d %b %Y, %H:%M (%Z)").replace(" ()", "")
    except ValueError:
        return text or "(no time)"


def _span(start: Any, end: Any) -> str:
    return show_time(start) if start == end else f"{show_time(start)} to {show_time(end)}"


def _visible(text: str) -> str:
    """All of a longer text, every line marked as not ours."""
    return "\n" + approval_text.typed(text) if text else "(empty)"


# -- calls ---------------------------------------------------------------------


def plan(tool: str, args: dict[str, Any], seen: Seen) -> Plan:
    """Check a call and describe it.  Raises ValueError with text for the model."""
    action = (_text(args, "action") or "").lower()
    known = [*LOOKS[tool], *CHANGES[tool]]
    if action not in known:
        raise ValueError(f"action must be one of {', '.join(known)}")
    builders: dict[tuple[str, str], Callable[[], Plan]] = {
        ("calendar", "calendars"): lambda: Plan("calendar_list", {}, "list calendars"),
        ("calendar", "events"): lambda: _events(args, seen),
        ("calendar", "create"): lambda: _create_event(args, seen),
        ("calendar", "update"): lambda: _update_event(args, seen),
        ("calendar", "delete"): lambda: _delete_event(args, seen),
        ("reminders", "lists"): lambda: Plan("reminder_lists", {}, "list reminder lists"),
        ("reminders", "items"): lambda: _items(args, seen),
        ("reminders", "create"): lambda: _create_item(args, seen),
        ("reminders", "complete"): lambda: _complete_item(args, seen),
    }
    return builders[(tool, action)]()


def _events(args: dict[str, Any], seen: Seen) -> Plan:
    start, end = _needed(args, "start"), _needed(args, "end")
    first, last = _when(start, "start"), _when(end, "end")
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


def _details(args: dict[str, Any], params: dict[str, Any], lines: list[str]) -> None:
    """Location, notes and alert, the same for a new and a changed event."""
    for key, limit in (("location", _MAX_TITLE), ("notes", _MAX_NOTES)):
        value = _text(args, key, limit)
        if value is not None:
            params[key] = value
            lines.append(f"{key}: {_visible(value)}")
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
    start, end = _needed(args, "start"), _needed(args, "end")
    if _when(end, "end", all_day) < _when(start, "start", all_day):
        raise ValueError("end is before start")
    params: dict[str, Any] = {
        "calendar_id": calendar_id,
        "title": title,
        "start": start,
        "end": end,
        "all_day": all_day,
    }
    lines = [_span(start, end) + (", all day" if all_day else ""), f"calendar: {calendar}"]
    _details(args, params, lines)
    return Plan(
        "calendar_create",
        params,
        f'add event "{approval_text.visible(title)}"',
        lines,
        True,
        device_id,
    )


def _known_event(args: dict[str, Any], seen: Seen) -> tuple[str, dict[str, Any], dict[str, Any]]:
    event_id = _needed(args, "id")
    device_id, event = seen.get("event", event_id)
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
    lines = _about(event, seen)
    before = len(params)
    if (title := _text(args, "title")) is not None:
        if not title:
            raise ValueError("title cannot be empty")
        params["title"] = title
        lines.append(f'new title: "{approval_text.visible(title)}"')
    was_all_day = event.get("all_day") is True
    all_day = _bool(args, "all_day", was_all_day)
    start, end = _text(args, "start") or None, _text(args, "end") or None
    if all_day != was_all_day:
        if not start or not end:
            raise ValueError("changing all_day needs start and end")
        params["all_day"] = all_day
        lines.append("all day" if all_day else "no longer all day")
    for key, value in (("start", start), ("end", end)):
        if value:
            _when(value, key, all_day)
            params[key] = value
            lines.append(f"new {key}: {show_time(value)}")
    if start and end and _when(end, "end", all_day) < _when(start, "start", all_day):
        raise ValueError("end is before start")
    if start and not end:
        lines.append("it stays as long as it was")
    _details(args, params, lines)
    if len(params) == before:
        raise ValueError("nothing to change was given")
    name = line(event.get("title"), 200)
    return Plan("calendar_update", params, f'change event "{name}"', lines, True, device_id)


def _delete_event(args: dict[str, Any], seen: Seen) -> Plan:
    device_id, event, params = _known_event(args, seen)
    title = f'delete event "{line(event.get("title"), 200)}"'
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
        _due(due)
        params["due"] = due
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
    done = _bool(args, "done", True)
    params = {"id": item_id, "expect": {"title": item.get("title")}, "done": done}
    lines = [f"due {show_time(item.get('due'))}"] if item.get("due") else []
    if name := seen.name("list", item.get("list_id")):
        lines.append(f"list: {name}")
    title = f'mark reminder "{line(item.get("title"), 200)}" as {"done" if done else "not done"}'
    return Plan("reminder_complete", params, title, lines, True, device_id)


# -- answers -------------------------------------------------------------------


def _event_row(event: dict[str, Any], seen: Seen) -> str:
    parts = [f'- "{line(event.get("title"), 200)}"', _span(event.get("start"), event.get("end"))]
    parts += [f"{k} {event[k]}" for k in ("start", "end") if isinstance(event.get(k), str)]
    if event.get("all_day") is True:
        parts.append("all day")
    if event.get("repeats"):
        parts.append("repeats")
    if calendar := seen.name("calendar", event.get("calendar_id")):
        parts.append(f"calendar {calendar}")
    for key in ("location", "notes"):
        if text := line(event.get(key), 500):
            parts.append(f"{key}: {text}")
    return "; ".join([*parts, f"id {line(event.get('id'), 300)}"])


def _item_row(item: dict[str, Any], seen: Seen) -> str:
    parts = [f'- [{"x" if item.get("done") is True else " "}] "{line(item.get("title"), 200)}"']
    if item.get("due"):
        parts.append(f"due {show_time(item.get('due'))}")
    if name := seen.name("list", item.get("list_id")):
        parts.append(f"list {name}")
    if notes := line(item.get("notes"), 500):
        parts.append(f"notes: {notes}")
    return "; ".join([*parts, f"id {line(item.get('id'), 300)}"])


def _place_row(row: dict[str, Any], _seen: Seen) -> str:
    fixed = "" if row.get("writable") is True else "; read only"
    return f"- {line(row.get('name'))}{fixed}; id {line(row.get('id'), 300)}"


def answer(made: Plan, data: dict[str, Any], device_id: str, device: str, seen: Seen) -> str:
    """Remember what the device sent, and write it out for the model."""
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
        return f"Done {on}: {made.title}." + (f"\n{text}" if text else "")
    if data.get("more") is True:
        text += "\n(there are more; ask for a shorter time or one list)"
    return f"{key.capitalize()} {on}:\n{text or '(none)'}"
