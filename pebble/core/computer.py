"""What the ``computer`` tool shows: to the model, and to the person who approves.

Everything a device sends (titles, labels, text) comes from the apps on it, so it
is cut to one printable line before it stands in an approval.
"""

from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass
from typing import Any

from pebble.core import approval_text

ACT_ACTIONS = ("open", "click", "type", "key")
ACTIONS = ("list_apps", "observe", "scroll", "end", "steps", *ACT_ACTIONS)
STEP_ACTIONS = ("click", "type", "key", "scroll")
MAX_STEPS = 30
# What a click in a list may press.  A named box around other things may not: the
# Mac clicks its middle, and something else may be there.
_FIELDS = ("textfield", "textarea", "searchfield", "combobox")
_PRESSED = (
    *("button", "link", "menuitem", "menubaritem", "menubutton", "popupbutton", "checkbox"),
    *("radiobutton", "tab", "switch", "disclosuretriangle", *_FIELDS),
)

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
    text = approval_text.INVISIBLE.sub(" ", text)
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
    return f"{role} {_quoted(line(element.get('name')) or '(no label)')} ({line(str(element.get('ref')), 20)})"


def describe_app(app: str, names: dict[str, str]) -> str:
    """``"Notes" (com.apple.Notes)``; the name is the Mac's, never the model's."""
    app = line(app, 200)
    name = names.get(app.casefold(), "")
    return f"{_quoted(name)} ({app})" if name else app


def _quoted(name: str) -> str:
    """In quotes, and without any of its own, so that no name looks like an id."""
    return '"' + name.replace('"', "'") + '"'


def describe_place(view: dict[str, Any], device: str, names: dict[str, str]) -> str:
    """``"Notes" (com.apple.Notes), window "Shopping", on My Mac``"""
    return f'{describe_app(app_name(view), names)}, window "{line(view.get("window"))}", on {line(device)}'


def app_name(view: dict[str, Any]) -> str:
    app = view.get("app")
    if isinstance(app, dict):
        app = app.get("name") or app.get("bundle_id")
    return app if isinstance(app, str) else ""


# -- one step, and several approved together -----------------------------------

# Buttons that do something for good, or on somebody's behalf.  Only a hint on the
# card: the Mac knows more, and decides for each step when it asks for Touch ID.
_SENSITIVE = re.compile(
    r"\b((re)?send|submit|(re)?post|publish|share|reply|forward|buy|pay|payment|order|purchase|subscribe"
    r"|book|transfer|redeem|renew|upgrade|get|trial|delete|remove|erase|trash|bin|empty|discard|confirm"
    r"|agree|accept|allow|authori[sz]e|approve|sign|log ?in|unlock|install|run|unsubscribe|reset|replace"
    r"|overwrite|ok|yes)\b"
    r"|送信|送る|転送|返信|投稿|ポスト|公開|共有|シェア|ツイート|購入|買う|課金|支払|注文|予約|申請|応募|振込|振り込"
    r"|削除|消去|消す|捨てる|確認|同意|許可|承認|ログイン|サインイン|インストール|はい",
    re.IGNORECASE,
)
# Keys that only move, look or write a character.  Any other may press a button.
_PLAIN_KEYS = re.compile(
    r"(shift\+)?(tab|up|down|left|right|home|end|pageup|pagedown|escape|\S)|cmd\+[ac]",
    re.IGNORECASE,
)
_DIALOGS = ("sheet", "dialog")
_LINE_BREAK = re.compile(r"[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]")


@dataclass
class Step:
    """One action in a window that was looked at."""

    action: str
    params: dict[str, Any]
    shown: str
    text: str = ""
    element: dict[str, Any] | None = None

    def sensitive(self) -> bool:
        """Whether this looks like it does something for good."""
        name = line((self.element or {}).get("name"), 400)
        if self.action == "click":
            return bool(_SENSITIVE.search(name))
        if self.action == "key":
            return not _PLAIN_KEYS.fullmatch(self.params["keys"])
        return self.action == "type" and bool(_LINE_BREAK.search(self.text))


def judge(step: Step | None, view: dict[str, Any] | None) -> dict[str, Any]:
    """``level`` and ``reason`` for one action, by pebble's own rules.

    Only for labels.  The Mac knows what a key or a text does there.
    """
    if step and step.action == "click":
        x, y = step.params.get("x"), step.params.get("y")
        at = element_at(view or {}, x, y) if x is not None and y is not None else None
        name = line((step.element or at or {}).get("name"), 400)
        if _SENSITIVE.search(name):
            return {"level": "sensitive", "reason": f'the label "{name[:80]}"'}
    return {"level": "routine"}


def _text(args: dict[str, Any], key: str) -> str:
    raw = args.get(key)
    return raw if isinstance(raw, str) else ""


def _whole(args: dict[str, Any], key: str, default: int, most: int) -> int:
    raw = args.get(key)
    return min(max(raw, 1), most) if isinstance(raw, int) and not isinstance(raw, bool) else default


def plan_step(action: str, args: dict[str, Any], view: dict[str, Any]) -> Step:
    """Check one action against *view*.  Raises ValueError with text for the model."""
    ref = _text(args, "ref").strip().lstrip("@")
    element = find_element(view, ref) if ref else None
    if ref and element is None:
        raise ValueError(f"no element {ref!r} in the last result, use action=observe")
    target = describe_element(element) if element else ""
    params: dict[str, Any] = {"ref": element.get("ref")} if element else {}
    if action == "click":
        if not element:
            x, y = _number(args.get("x")), _number(args.get("y"))
            if x is None or y is None:
                raise ValueError("click needs a ref, or x and y")
            params.update(x=args["x"], y=args["y"])
            under = element_at(view, x, y)
            target = f"at {x:g},{y:g} on " + (
                describe_element(under) if under else "something without a label"
            )
        button = _text(args, "button") or "left"
        if button not in ("left", "right"):
            raise ValueError("button must be left or right")
        count = _whole(args, "count", 1, 3)
        params.update(button=button, count=count)
        kind = ("" if button == "left" else "right-") + "click"
        shown = f"{kind} {target}" + (f", {count} times" if count > 1 else "")
        return Step(action, params, shown, element=element)
    if action == "type":
        text = _text(args, "text")
        if not text:
            raise ValueError("type needs text")
        if approval_text.too_long(text):
            raise ValueError(
                f"text is too long to approve at once, at most {approval_text.MAX_LINES} lines"
            )
        params["text"] = text
        shown = f"type into {target or 'the selected field'}"
        return Step(action, params, shown, text, element)
    if action == "key":
        keys = line(_text(args, "keys"), 60)
        if not keys:
            raise ValueError("key needs keys, e.g. return")
        if element:
            raise ValueError("key takes no ref; click the element first")
        return Step(action, {"keys": keys}, f"press {keys}")
    direction = _text(args, "direction") or "down"
    if direction not in ("up", "down", "left", "right"):
        raise ValueError("direction must be up, down, left or right")
    params.update(direction=direction, amount=_whole(args, "amount", 3, 50))
    shown = f"scroll {direction}" + (f" over {target}" if target else "")
    return Step(action, params, shown, element=element)


def _label(element: dict[str, Any]) -> tuple[Any, Any]:
    return element.get("role"), element.get("name")


def _box(element: dict[str, Any]) -> list[Any]:
    return [element.get(k) for k in ("x", "y", "w", "h")]


def _place(view: dict[str, Any]) -> dict[str, Any]:
    """What has to stay the same from one step to the next."""
    dialogs = [list(_label(e)) for e in elements(view) if e.get("role") in _DIALOGS]
    return {"app": view.get("app"), "window": view.get("window"), "dialogs": dialogs}


def _can(action: str, role: Any) -> bool:
    allowed = {"click": _PRESSED, "type": _FIELDS}.get(action)
    return allowed is None or role in allowed


def plan_steps(raw: Any, view: dict[str, Any], *, vision: bool) -> list[Step]:
    """Check a list of steps the owner approves together.

    The ``params`` name the target by role and name, not by ref: refs change with
    every step.  :func:`resolve` finds it again.
    """
    if not isinstance(raw, list) or not 2 <= len(raw) <= MAX_STEPS:
        raise ValueError(f"steps must be a list of 2 to {MAX_STEPS} steps")
    steps = []
    for n, args in enumerate(raw, 1):
        try:
            action = _text(args, "action") if isinstance(args, dict) else ""
            if action not in STEP_ACTIONS:
                raise ValueError(f"action must be one of {', '.join(STEP_ACTIONS)}")
            step = plan_step(action, args, view)
            if step.element is None and action in ("click", "type"):
                raise ValueError(f"{action} needs a ref here")
            step.params.pop("ref", None)
            if step.element is not None:
                role, name = _label(step.element)
                if not _can(action, role):
                    raise ValueError(f"{action} does not work on a {line(role)} in a list")
                if not line(name):
                    raise ValueError("this element has no name to find it by; do this one alone")
                if sum(_label(e) == (role, name) for e in elements(view)) > 1:
                    raise ValueError("several elements have this name; do this one alone")
                step.params.update(role=role, name=name, box=_box(step.element))
        except ValueError as e:
            raise ValueError(f"step {n}: {e}") from None
        step.params.update(_place(view), n=n, of=len(raw), screenshot=vision)
        if action in ACT_ACTIONS:
            step.params.update(judge(step, view))
        steps.append(step)
    if approval_text.too_long("\n".join(s.text for s in steps)):
        raise ValueError(f"the texts together are over {approval_text.MAX_LINES} lines; use fewer")
    return steps


def describe_steps(steps: list[Step]) -> list[str]:
    """The numbered list the owner approves, with names and texts in full."""
    rows = []
    for n, step in enumerate(steps, 1):
        p, target = step.params, ""
        if step.element is not None:
            target = _quoted(approval_text.visible(p["name"]))
            role = line(p["role"], 30)
            target += f" ({role})" if role not in ("", "button") else ""
        if step.action == "click":
            what = ("Click " if p["button"] == "left" else "Right-click ") + target
            what += f", {p['count']} times" if p["count"] > 1 else ""
        elif step.action == "type":
            what = f"Type into {target}:"
        elif step.action == "key":
            what = f"Press {p['keys']}"
        else:
            what = f"Scroll {p['direction']}" + (f" over {target}" if target else "")
        rows.append(f"{n}. {what}" + ("  [probably needs Touch ID]" if step.sensitive() else ""))
        if step.text:
            rows[-1] += "\n" + approval_text.typed(step.text)
    return rows


def resolve(action: str, step: dict[str, Any], view: dict[str, Any] | None) -> dict[str, Any]:
    """The request for one approved step, in the window as the Mac last sent it.

    Raises ValueError when it is not clearly the place and the element that were
    approved.  Nothing is guessed.
    """
    if view is None:
        raise ValueError("the window is not known any more")
    now = _place(view)
    if now["app"] != step.get("app"):
        raise ValueError("this is another app")
    if now["window"] != step.get("window"):
        raise ValueError(f'this is another window, "{line(now["window"])}"')
    if now["dialogs"] != step.get("dialogs"):
        raise ValueError("a dialog opened or closed")
    keep = (
        "level",  # by pebble's rules; the Mac judges as well, and the stricter side wins
        "reason",
        "screenshot",
        "button",
        "count",
        "text",
        "keys",
        "direction",
        "amount",
    )
    params = {k: step[k] for k in keep if k in step} | {"capture_id": view.get("capture_id")}
    if not _can(action, step.get("role")) or (action in ("click", "type") and "name" not in step):
        raise ValueError(f"{action} does not work on this element in a list")
    if "name" in step:
        found = [e for e in elements(view) if _label(e) == (step.get("role"), step["name"])]
        if len(found) != 1:
            raise ValueError(f"{len(found) or 'no'} elements have the name of the next target")
        # The Mac left elements out, so another one may have this name too.
        if view.get("more") is True and _box(found[0]) != step.get("box"):
            raise ValueError(
                "the next target moved, and the window has more elements than are known"
            )
        params["ref"] = found[0].get("ref")
    return params


# -- text for the model --------------------------------------------------------


def _apps(data: dict[str, Any]) -> list[tuple[str, str]]:
    """``(bundle id, name)`` of the apps that can be used."""
    raw = data.get("apps")
    return [
        (line(a.get("bundle_id"), 200), line(a.get("name")))
        for a in (raw if isinstance(raw, list) else [])
        # Older apps list what can never be used, too.
        if isinstance(a, dict) and a.get("access") != "blocked"
    ]


def app_names(data: dict[str, Any]) -> dict[str, str]:
    """Names by bundle id, which macOS compares without case."""
    return {app.casefold(): name for app, name in _apps(data)}


def format_apps(data: dict[str, Any], device: str) -> str:
    """Names and bundle ids only: how the owner set each app is not the model's business."""
    rows = [f"- {_quoted(name)} ({app})" for app, name in _apps(data)]
    return f"Apps on {line(device)}:\n" + ("\n".join(rows[:_MAX_ELEMENTS]) or "(none)")


def format_view(
    view: dict[str, Any], device: str, find: str = "", names: dict[str, str] | None = None
) -> str:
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
        f"{describe_place(view, device, names or {})} ({size})\n\n"
        f"Elements (ref in brackets; x,y,width,height):\n"
        f"{shown or ('(nothing matches)' if find else '(none)')}"
        f"{f'{chr(10)}{chr(10)}Note from the Mac: {note}' if note else ''}"
    )


def mark_at(before: dict[str, Any], after: dict[str, Any], params: dict[str, Any]) -> Any:
    """Where a step landed, in percent of the window; None if that is not known.

    Positions count in the window the step was aimed at, so they say nothing about
    one of another size.
    """
    x, y = _number(params.get("x")), _number(params.get("y"))
    element = find_element(before, str(params.get("ref"))) if params.get("ref") else None
    if element:
        left, top, w, h = (_number(element.get(k)) for k in ("x", "y", "w", "h"))
        if None not in (left, top, w, h):
            x, y = (left or 0) + (w or 0) / 2, (top or 0) + (h or 0) / 2
    size = [_number(before.get(k)) for k in ("width", "height")]
    if x is None or y is None or size != [_number(after.get(k)) for k in ("width", "height")]:
        return None
    width, height = size
    if not width or not height or not (0 <= x <= width and 0 <= y <= height):
        return None
    return {"left": 100 * x / width, "top": 100 * y / height}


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
