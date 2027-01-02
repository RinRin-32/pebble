"""``location``: where the owner is and what is near, from their phone.

What the phone sends (names, addresses, links) is data, cut to one line each.
The position itself is kept out of approvals, the audit log and the server's log.
"""

from __future__ import annotations

import json
import math
import re
from contextlib import suppress
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote

from pebble.core import approval_text
from pebble.core.agenda import show_time
from pebble.core.computer import line

if TYPE_CHECKING:
    from collections.abc import Iterable

    from pebble.core.devices import DeviceError

_MAX_QUERY = 200
_RADIUS = (100, 50_000)  # metres, as the phone takes it
_MAX_PLACES = 20

Position = tuple[float, float]
# A chat that was told this many is not compared any more: each call that could take one
# along asks.  So none has to be forgotten.
MANY = 1000


@dataclass
class Plan:
    """One request to the phone, and what the owner reads about it."""

    action: str  # as in the protocol
    params: dict[str, Any]
    title: str
    lines: list[str] = field(default_factory=list)


def _number(args: dict[str, Any], key: str, low: float, high: float) -> float | None:
    value = args.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or not low <= value <= high:
        raise ValueError(f"{key} must be a number from {low:g} to {high:g}")
    return value


def plan(args: dict[str, Any]) -> Plan:
    """Check a call and describe it.  Raises ValueError with text for the model."""
    action = args.get("action")
    if action == "here":
        return Plan(
            "location_get",
            {},
            "where you are",
            ['learns your area, or your exact position if "Exact position" is on in the app'],
        )
    if action != "nearby":
        raise ValueError("action must be here or nearby")
    query = args.get("query")
    query = query.strip() if isinstance(query, str) else ""
    if not query or len(query) > _MAX_QUERY:
        raise ValueError(f"nearby needs a query of at most {_MAX_QUERY} characters")
    params: dict[str, Any] = {"query": query}
    shown = f'"{approval_text.visible(query)}"'
    lines = [f"asks Apple Maps on the phone for {shown}"]
    radius = _number(args, "radius_m", *_RADIUS)
    if radius is not None:
        params["radius_m"] = radius
        lines.append(f"within {radius:g} m")
    lat, lon = _number(args, "lat", -90, 90), _number(args, "lon", -180, 180)
    if (lat is None) != (lon is None):
        raise ValueError("lat and lon go together; leave both out to search near the user")
    if lat is None:
        lines.append("learns places and distances, and by that about where you are")
        return Plan("places_search", params, f"places near you, {shown}", lines)
    params["near"] = {"lat": lat, "lon": lon}
    lines.append("around a point the agent gives")
    return Plan("places_search", params, f"places, {shown}", lines)


# -- answers -------------------------------------------------------------------


def _coordinate(data: dict[str, Any]) -> Position | None:
    lat, lon = data.get("lat"), data.get("lon")
    for value, most in ((lat, 90), (lon, 180)):
        if isinstance(value, bool) or not isinstance(value, int | float):
            return None
        if not math.isfinite(value) or abs(value) > most:
            return None
    return float(lat), float(lon)  # type: ignore[arg-type]


def _metres(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value < 1e8:
        return ""
    return f"{value:.0f} m" if value < 1000 else f"{value / 1000:.1f} km"


def _quoted(value: Any) -> str:
    return json.dumps(line(value, 200), ensure_ascii=False)


def _place(place: dict[str, Any]) -> str:
    facts = [_metres(place.get("distance_m")), line(place.get("category"))]
    facts += [line(place.get(key), 300) for key in ("address", "phone")]
    url = line(place.get("url"), 300)
    if url.startswith(("https://", "http://")):
        facts.append(url)
    return f"- {_quoted(place.get('name'))}: " + ", ".join(f for f in facts if f)


def answer(made: Plan, data: dict[str, Any], device: str) -> str:
    """What the phone sent, for the model.  Raises ValueError if it makes no sense."""
    on = line(device)
    if made.action == "places_search":
        places = data.get("places")
        rows = (
            [_place(p) for p in places if isinstance(p, dict)] if isinstance(places, list) else []
        )
        return f"Places, from Apple Maps on {on}:\n" + ("\n".join(rows[:_MAX_PLACES]) or "(none)")
    at = _coordinate(data)
    if at is None:
        raise ValueError(f"{on} sent no position")
    rough = data.get("approximate") is not False
    accuracy = _metres(data.get("accuracy_m"))
    kind = "only the area" if rough else "exact"
    rows = [
        f"Position: {at[0]:.5f}, {at[1]:.5f} ({kind}{f', to about {accuracy}' if accuracy else ''})"
    ]
    if data.get("place"):
        rows.append(f"Town or district: {_quoted(data['place'])}")
    if data.get("time"):
        rows.append(f"Time: {show_time(data['time'])}")
    return f"From {on}:\n" + "\n".join(rows)


def why_not(error: DeviceError, device: str) -> str:
    """A refusal in words the agent can pass on."""
    name = line(device)
    told = {
        "off": f"{name} gives its location only while the pebble app is open in front, and"
        " with Location switched on in the app's settings. Ask the user to check both",
        "permission": f"iOS on {name} does not let the pebble app use the location. The user"
        " can allow it in the iOS Settings",
        "failed": f"{name} could not find this out. It may have no signal; the user can try"
        " again at another spot",
        "timeout": f"{name} did not answer in time. Ask the user to open the pebble app there",
        "not_approved": "the user's yes for this chat has run out. Call it again, then they"
        " are asked",
    }
    return told.get(error.code) or str(error)


# -- a known position does not leave the chat unasked --------------------------

# These keep what they are given on pebble.  Any other tool, also one added later,
# could carry it out: a calendar may be shared, an app on the Mac may send.
_STAYS = frozenset(
    [
        *("read_file", "search", "diff_file", "write_file", "edit_file", "bash_output"),
        *("kill_shell", "recall", "skills", "tool_search", "tts", "task_agent"),
        "location",
    ]
)
_ANSWERED = re.compile(r"^Position: (-?\d+\.\d+), (-?\d+\.\d+) \(", re.MULTILINE)
# In somebody's words: two numbers next to each other with three decimals or more.
# With fewer, a chat full of prices or measurements would ask all the time.
_FINE = r"\d{1,3}\.\d{3,}"
_PAIR = re.compile(rf"(?<![\d.])({_FINE})(?=\D{{1,20}}({_FINE}))")
_DECIMAL = re.compile(r"(?<![\d.])\d{1,3}\.\d+")
# Tools whose answers may hold a position, also one that another chat was told:
# all that hand on what pebble keeps of chats.
TELL = frozenset(
    [
        *("location", "recall", "memory", "kb", "skills", "tasks", "task_agent"),
        *("inspect_workstream", "wait_for_workstream", "list_workstreams"),
        "cancel_workstream",
    ]
)


def positions_in(messages: Iterable[dict[str, Any]]) -> list[Position]:
    """The positions a chat was told, from the answers in it."""
    tools: dict[Any, str] = {}
    found: list[Position] = []
    for msg in messages:
        for call in msg.get("tool_calls") or ():
            tools[call.get("id")] = (call.get("function") or {}).get("name", "")
        text = msg.get("content")
        if msg.get("role") == "tool" and isinstance(text, str):
            found += positions_told(tools.get(msg.get("tool_call_id"), ""), text)
    return list(dict.fromkeys(found))


def restored(kept: str) -> list[Position]:
    """The positions kept with a chat, as JSON.  Anything else counts as none."""
    with suppress(ValueError, TypeError):
        return [(float(lat), float(lon)) for lat, lon in json.loads(kept)]
    return []


def positions_told(tool: str, text: str) -> list[Position]:
    """The positions in one answer of *tool*."""
    if tool not in TELL:
        return []
    if tool == "location":
        return [(float(a), float(b)) for a, b in _ANSWERED.findall(text)]
    pairs = ((float(a), float(b)) for a, b in _PAIR.findall(text))
    # Two numbers below 1 are a share or a score, not a place anybody is at.
    return [(a, b) for a, b in pairs if min(a, b) <= 90 and 1 <= max(a, b) <= 180]


def carries(tool: str, arguments: Any, positions: list[Position]) -> bool:
    """Whether this call could take one of *positions* out of the chat.

    A floor, not a promise: it finds both numbers, written with at least one
    decimal, also rounded to about 10 km or in an address.  Not a town's name, nor numbers that
    were encoded, taken apart or put into a file first.
    """
    if not positions or tool in _STAYS:
        return False
    if len(positions) >= MANY:
        return True
    text = arguments if isinstance(arguments, str) else json.dumps(arguments, ensure_ascii=False)
    with suppress(ValueError):
        text = json.dumps(json.loads(text), ensure_ascii=False)  # "\u0033" is a 3
    numbers = [float(n) for n in _DECIMAL.findall(unquote(unquote(text)))]
    # By tenths, two of each at most: enough to tell, and quick for long lists.
    at: dict[int, list[int]] = {}
    for i, number in enumerate(numbers):
        same = at.setdefault(round(number * 10), [])
        if len(same) < 2:
            same.append(i)

    def near(value: float) -> set[int]:
        tenth = round(abs(value) * 10)
        return {i for t in (tenth - 1, tenth, tenth + 1) for i in at.get(t, ())}

    for lat, lon in positions:
        lats, lons = near(lat), near(lon)
        if lats and lons and len(lats | lons) > 1:
            return True
    return False
