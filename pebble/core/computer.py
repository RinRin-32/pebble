"""What the ``computer`` tool shows: to the model, and to the person who approves.

Everything a device sends (titles, labels, text) comes from the apps on it, so it
is cut to one printable line before it stands in an approval.
"""

from __future__ import annotations

import base64
import binascii
from typing import Any

ACT_ACTIONS = ("open", "click", "type", "key")
ACTIONS = ("list_apps", "observe", "scroll", "end", *ACT_ACTIONS)

_MAX_ELEMENTS = 400

NO_PICTURE = "[picture of the owner's Mac, which only they can see]"


def hide_pictures(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*messages* with a short text for each picture of the owner's Mac.

    A result whose call is not among them counts as one of the Mac.
    """
    tools: dict[Any, str] = {}  # some models use an id again, so in order
    out = []
    for msg in messages:
        for call in msg.get("tool_calls") or ():
            tools[call.get("id")] = (call.get("function") or {}).get("name", "")
        content = msg.get("content")
        if (
            msg.get("role") == "tool"
            and isinstance(content, list)
            and tools.get(msg.get("tool_call_id"), "computer") == "computer"
        ):
            msg = {k: v for k, v in msg.items() if k != "_attachments_meta"}
            msg["content"] = [
                p if p.get("type") == "text" else {"type": "text", "text": NO_PICTURE}
                for p in content
            ]
        out.append(msg)
    return out


def line(value: Any, limit: int = 80) -> str:
    """*value* as one line without control or direction-changing characters."""
    text = value if isinstance(value, str) else ""
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())[:limit]


def _number(value: Any) -> float | None:
    ok = isinstance(value, int | float) and not isinstance(value, bool)
    return float(value) if ok else None


def elements(view: dict[str, Any]) -> list[dict[str, Any]]:
    raw = view.get("elements")
    return [e for e in raw if isinstance(e, dict)] if isinstance(raw, list) else []


def find_element(view: dict[str, Any], ref: str) -> dict[str, Any] | None:
    return next((e for e in elements(view) if str(e.get("ref")) == ref), None)


def element_at(view: dict[str, Any], x: float, y: float) -> dict[str, Any] | None:
    """The smallest element around a point."""
    hits = []
    for e in elements(view):
        box = [_number(e.get(k)) for k in ("x", "y", "w", "h")]
        if None in box:
            continue
        left, top, w, h = (float(n or 0) for n in box)
        if left <= x <= left + w and top <= y <= top + h:
            hits.append((w * h, e))
    return min(hits, key=lambda hit: hit[0])[1] if hits else None


def describe_element(element: dict[str, Any]) -> str:
    """``button "Send" (e12)``"""
    role = line(element.get("role"), 30) or "element"
    return f'{role} "{line(element.get("name")) or "(no label)"}" ({line(str(element.get("ref")), 20)})'


def describe_place(view: dict[str, Any], device: str) -> str:
    """``Notes, window "Shopping", on My Mac``"""
    return f'{line(app_name(view))}, window "{line(view.get("window"))}", on {line(device)}'


def app_name(view: dict[str, Any]) -> str:
    app = view.get("app")
    if isinstance(app, dict):
        app = app.get("name") or app.get("bundle_id")
    return app if isinstance(app, str) else ""


def format_apps(data: dict[str, Any], device: str) -> str:
    """Names and bundle ids only: how the owner set each app is not the model's business."""
    raw = data.get("apps")
    rows = [
        f"- {line(a.get('name'))} ({line(a.get('bundle_id'), 150)})"
        for a in (raw if isinstance(raw, list) else [])
        if isinstance(a, dict)
    ]
    return f"Apps on {line(device)}:\n" + ("\n".join(rows[:_MAX_ELEMENTS]) or "(none)")


def format_view(view: dict[str, Any], device: str, find: str = "") -> str:
    """A window as the model sees it."""
    needle = find.casefold()
    rows = []
    for e in elements(view):
        value = line(e.get("value"), 300)
        box = [_number(e.get(k)) for k in ("x", "y", "w", "h")]
        where = "" if None in box else " at " + ",".join(str(int(n or 0)) for n in box)
        row = f"- {describe_element(e)}{f' = {value!r}' if value else ''}{where}"
        if needle in row.casefold():
            rows.append(row)
    more = len(rows) - _MAX_ELEMENTS
    shown = "\n".join(rows[:_MAX_ELEMENTS])
    if more > 0:
        shown += f"\n... [{more} more; use find to filter]"
    if view.get("more") is True:
        shown += "\n... [the window has more elements than the Mac sent; scroll to see others]"
    note = line(view.get("note"), 300)
    size = f"{view.get('width')}x{view.get('height')}"
    return (
        f"{describe_place(view, device)} ({size})\n\n"
        f"Elements (ref in brackets; x,y,width,height):\n"
        f"{shown or ('(nothing matches)' if find else '(none)')}"
        f"{f'{chr(10)}{chr(10)}Note from the Mac: {note}' if note else ''}"
    )


def screenshot(view: dict[str, Any], limit: int) -> str | None:
    """The view's JPEG as a data URI, or None if there is no usable one."""
    data = view.get("screenshot")
    if not isinstance(data, str) or not data:
        return None
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        return None
    if not raw.startswith(b"\xff\xd8\xff") or len(raw) > limit:
        return None
    return f"data:image/jpeg;base64,{data}"
