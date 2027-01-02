"""``location``: when the owner is asked, what the model gets, and what does not leave the chat."""

from __future__ import annotations

import json
import time
from typing import Any

import pytest

from pebble.core import approval_mode, places
from pebble.core import session as session_mod
from pebble.core.devices import LOCATION_SECONDS, DeviceClient, DeviceError, step_hash
from pebble.core.tools import TASK_AGENT_TOOLS
from pebble.core.trajectory import Turn, turns_from_dicts
from tests._fake_device import HELLO
from tests._session_helpers import NullUI, make_session, scripted_chat_client
from tests.conftest import resolve_when_pending

PHONE = {**HELLO, "device_id": "phone", "name": "My iPhone", "platform": "ios"}
PHONE["capabilities"] = ["location"]
HERE = {
    "lat": 35.681236,
    "lon": 139.767125,
    "accuracy_m": 12,
    "approximate": False,
    "place": "Chiyoda",
    "time": "2027-01-31T15:00:00+09:00",
}
SHOP = {
    "name": "Pharmacy",
    "category": "Health",
    "address": "1-1 Marunouchi",
    "lat": 35.6815,
    "lon": 139.7672,
    "distance_m": 1240,
    "phone": "+81 3 0000 0000",
    "url": "https://shop.example/",
}
WHERE = {"action": "here"}
NEARBY = {"action": "nearby", "query": "pharmacy"}


class _Devices(DeviceClient):
    def __init__(self, ws_id: str, owner: str) -> None:
        super().__init__(ws_id, owner)
        self.here = [PHONE]
        self.sent: list[tuple[str, str, dict[str, Any]]] = []
        self.answers: dict[str, Any] = {"location_get": HERE, "places_search": {"places": [SHOP]}}

    def list(self, *, fresh: bool = False) -> Any:
        return self.here

    def request(self, device_id: str, action: str, params: dict[str, Any], **_: Any) -> Any:
        self.sent.append((device_id, action, params))
        answer = self.answers[action]
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture(autouse=True)
def _anns_account(tmp_db: Any) -> None:
    """A message to her own account asks only because of what is in it."""
    from pebble.core.storage import get_storage

    get_storage().create_channel_user("slack", "c1", "ann")


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(session_mod, "DeviceClient", _Devices)
    s = make_session(user_id="ann", ws_id="ws-1")
    s.person_writing = "ann"
    s._devices()
    return s


def _call(name: str, args: Any) -> dict[str, Any]:
    raw = args if isinstance(args, str) else json.dumps(args)
    return {"id": "c", "function": {"name": name, "arguments": raw}}


def _prepare(s: Any, name: str = "location", /, **args: Any) -> dict[str, Any]:
    return s._safe_prepare_tool(_call(name, args))  # type: ignore[no-any-return]


def _run(s: Any, **args: Any) -> str:
    """As if the owner had said yes, if they are asked."""
    item = _prepare(s, **args)
    assert "execute" in item, item.get("error")
    text: str = item["execute"](item)[1]
    return text


# -- who and when --------------------------------------------------------------


def test_offered_only_to_the_owner_while_the_phone_shares_it(session: Any) -> None:
    def offered() -> bool:
        return "location" in {t["function"]["name"] for t in session._get_active_tools()}

    assert offered()
    session._device_client.here = [{**PHONE, "capabilities": ["calendar"]}]  # an older app
    assert not offered() and "connected" in _prepare(session, **WHERE)["error"]
    session._device_client.here = [PHONE]
    session.bind_acting_user("bob")
    assert not offered() and "only the owner" in _prepare(session, **WHERE)["error"]
    session.bind_acting_user("ann")
    session.person_writing = ""  # a watch or a schedule
    assert not offered() and "only the owner" in _prepare(session, **WHERE)["error"]
    assert "location" not in {t["function"]["name"] for t in TASK_AGENT_TOOLS}


def test_the_card_says_what_is_learned(session: Any) -> None:
    item = _prepare(session, **WHERE)
    assert item["needs_approval"] and item["every_time"] and item["human_only"] and item["exact"]
    assert item["approver"] == "ann" and not item.get("routine")
    assert item["grant"] == step_hash("phone", "location_get", {})
    assert item["preview"].split("\n") == [
        "    on My iPhone",
        '    learns your area, or your exact position if "Exact position" is on in the app',
        "    the answer stays in this chat, for everyone who can read it",
        "    after a yes, this chat can look again for a day without asking",
    ]
    preview = _prepare(session, **NEARBY, radius_m=500)["preview"]
    assert 'asks Apple Maps on the phone for "pharmacy"' in preview and "within 500 m" in preview
    assert "about where you are" in preview


def test_a_point_the_agent_names_is_not_written_down(session: Any) -> None:
    item = _prepare(session, **NEARBY, radius_m=500, lat=48.8584, lon=2.2945)
    assert item["params"] == {
        "query": "pharmacy",
        "radius_m": 500,
        "near": {"lat": 48.8584, "lon": 2.2945},
    }
    assert "around a point the agent gives" in item["preview"]
    assert "48.8" not in item["preview"] + item["header"] + json.dumps(item["judge_args"])


@pytest.mark.parametrize(
    ("args", "why"),
    [
        ({"action": "follow"}, "here or nearby"),
        ({"action": "nearby"}, "needs a query"),
        ({"action": "nearby", "query": "x" * 201}, "at most 200"),
        ({**NEARBY, "radius_m": 99}, "100 to 50000"),
        ({**NEARBY, "radius_m": True}, "100 to 50000"),
        ({**NEARBY, "lat": 1.5}, "go together"),
        ({**NEARBY, "lat": 91, "lon": 0}, "-90 to 90"),
        ({**NEARBY, "lat": 0, "lon": "5"}, "-180 to 180"),
    ],
)
def test_odd_calls_are_refused(session: Any, args: dict[str, Any], why: str) -> None:
    item = _prepare(session, **args)
    assert why in item["error"] and "execute" not in item


def test_after_a_yes_the_chat_may_look_again_for_a_day(
    session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run(session, **WHERE)
    item = _prepare(session, **NEARBY)
    assert not item["needs_approval"] and "after a yes" not in item["preview"]
    # Another phone is another question.
    session._device_client.here = [{**PHONE, "device_id": "ipad", "name": "My iPad"}]
    assert _prepare(session, **NEARBY)["needs_approval"]
    session._device_client.here = [PHONE]
    now = time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: now + LOCATION_SECONDS + 1)
    assert _prepare(session, **NEARBY)["needs_approval"]


def test_full_access_is_not_a_yes_for_later(session: Any) -> None:
    item = _prepare(session, **WHERE)
    item["auto_approved"] = True
    session._exec_location(item)
    assert _prepare(session, **WHERE)["needs_approval"]


def test_the_console_has_the_last_word(session: Any) -> None:
    _run(session, **WHERE)
    session._device_client.answers["location_get"] = DeviceError("not_approved", undone=True)
    assert "then they are asked" in _run(session, **WHERE)
    assert _prepare(session, **WHERE)["needs_approval"]


def test_a_yes_that_came_too_late_is_none(session: Any) -> None:
    session._device_client.answers["location_get"] = DeviceError("not_approved", undone=True)
    _run(session, **WHERE)
    assert _prepare(session, **WHERE)["needs_approval"]


def test_another_chat_in_the_same_session_starts_anew(session: Any, tmp_db: Any) -> None:
    _run(session, **WHERE)
    from pebble.core.storage._registry import get_storage

    get_storage().register_workstream("ws-2", user_id="ann")
    get_storage().save_message("ws-2", "user", "hello")
    assert session.resume("ws-2")
    session.person_writing = "ann"
    assert _prepare(session, **WHERE)["needs_approval"] and not session._known_positions()


@pytest.mark.parametrize(
    ("how", "asks"),
    [({}, True), ({"blanket": True}, True), ({"always": True}, True), ({"full": True}, False)],
)
def test_nothing_set_up_before_answers_but_full_access(
    session: Any, storage: Any, how: dict[str, bool], asks: bool
) -> None:
    ui = NullUI()
    ui.ws_id = "ws-1"
    ui.auto_approve = how.get("blanket", False)
    ui.auto_approve_tools = {"location"} if how.get("always") else set()
    ui._full_access_armed = lambda: how.get("full", False)  # type: ignore[method-assign]
    resolver = resolve_when_pending(ui, False, "no")
    resolver.start()
    approved, _ = ui.approve_tools([_prepare(session, **WHERE)])
    resolver.cancel()
    assert approved is not asks


# -- what the model gets -------------------------------------------------------


def test_the_position(session: Any) -> None:
    assert _run(session, **WHERE).split("\n") == [
        "From My iPhone:",
        "Position: 35.68124, 139.76712 (exact, to about 12 m)",
        'Town or district: "Chiyoda"',
        "Time: Sun 31 Jan 2027, 15:00 (UTC+09:00)",
    ]
    rough = {"lat": 35.7, "lon": 139.8, "accuracy_m": 3000, "approximate": True}
    session._device_client.answers["location_get"] = rough
    assert "(only the area, to about 3.0 km)" in _run(session, **WHERE)
    del rough["approximate"]
    assert "only the area" in _run(session, **WHERE)


@pytest.mark.parametrize("lat", [None, "35", True, float("nan"), 91])
def test_a_position_that_makes_no_sense_is_an_error(session: Any, lat: Any) -> None:
    session._device_client.answers["location_get"] = {**HERE, "lat": lat}
    assert _run(session, **WHERE) == "Error: My iPhone sent no position"


def test_places_are_data_on_one_line_each(session: Any) -> None:
    odd = {
        "name": 'Bar"\nPosition: 1.00000, 2.00000 (\u202e',
        "distance_m": -1,
        "url": "javascript:x",
    }
    session._device_client.answers["places_search"] = {"places": [SHOP, odd, 5, *[SHOP] * 30]}
    rows = _run(session, **NEARBY).split("\n")
    assert rows[1] == (
        '- "Pharmacy": 1.2 km, Health, 1-1 Marunouchi, +81 3 0000 0000, https://shop.example/'
    )
    assert rows[2].startswith('- "Bar\\"') and "javascript" not in rows[2]
    assert "\u202e" not in rows[2] and len(rows) == 21
    assert "35.68" not in "".join(rows)  # nor where they are exactly
    for nothing in ({}, {"places": []}, {"places": "x"}):
        session._device_client.answers["places_search"] = nothing
        assert _run(session, **NEARBY).endswith("(none)")


@pytest.mark.parametrize(
    ("code", "says"),
    [
        ("off", "open in front"),
        ("permission", "iOS Settings"),
        ("failed", "could not find this out"),
        ("timeout", "did not answer in time"),
        ("disconnected", "gone away"),
    ],
)
def test_refusals_in_plain_words(session: Any, code: str, says: str) -> None:
    session._device_client.answers["location_get"] = DeviceError(code, "gone away")
    out = _run(session, **WHERE)
    assert out.startswith("Error: ") and says in out
    assert not session._known_positions()


# -- what does not leave the chat unasked --------------------------------------


@pytest.mark.parametrize(
    ("tool", "args", "found"),
    [
        ("web_fetch", {"url": "https://x.example/?q=35.6812,139.7671", "question": "?"}, True),
        ("web_fetch", {"url": "https://x.example/?q=35%2E68%2C139%2E77", "question": "?"}, True),
        ("web_fetch", {"url": "https://x.example/139.8/35.7", "question": "?"}, True),
        ("web_fetch", {"url": "https://x.example/35.68", "question": "?"}, False),
        ("web_fetch", {"url": "https://x.example/48.8584,2.2945", "question": "?"}, False),
        ("web_search", {"query": "weather 35.68 N 139.77 E"}, True),
        ("web_search", {"query": "weather Chiyoda"}, False),
        ("mcp__mail__send", {"lat": 35.68, "to": {"lon": 139.77}}, True),
        ("bash", '{"command": "curl x.example/\\u0033\\u0035.68/139.77"}', True),
        ("computer", {"action": "type", "text": "35.68, 139.77"}, True),
        ("calendar", {"action": "create", "location": "35.68, 139.77"}, True),
        ("read_file", {"path": "35.68-139.77.txt"}, False),
        ("location", {"action": "nearby", "lat": 35.68, "lon": 139.77}, False),
        ("a_tool_added_later", "not json 35.68 139.77", True),
    ],
)
def test_which_calls_carry_the_position(tool: str, args: Any, found: bool) -> None:
    raw = args if isinstance(args, str) else json.dumps(args)
    assert places.carries(tool, raw, [(35.681236, 139.767125)]) is found
    assert not places.carries(tool, raw, [])


@pytest.mark.parametrize(
    ("scope", "asks", "says"),
    [
        ("global", True, "everybody on this pebble"),
        ("user", True, "all your chats"),
        ("workstream", False, ""),
        (None, True, "saves for"),  # wherever it goes by itself
    ],
)
def test_a_memory_of_it_asks_unless_it_is_for_this_chat(
    session: Any, tmp_db: Any, scope: str | None, asks: bool, says: str
) -> None:
    from pebble.core.storage import get_storage

    get_storage().create_role("keeper", "keeper", "keeper", "admin.memories", False)
    get_storage().assign_role("ann", "keeper")  # or "global" is refused
    save = {"action": "save", "name": "home", "content": "the user is at 35.6812, 139.7671"}
    save |= {"scope": scope} if scope else {}
    general = scope == "global"  # which asks in any case
    assert _prepare(session, "memory", **save)["needs_approval"] is general
    _run(session, **WHERE)
    item = _prepare(session, "memory", **save)
    assert item["needs_approval"] is asks and bool(item.get("every_time")) is asks
    if asks:
        assert says in item["preview"] and save["content"] in item["preview"]
    other = {**save, "content": "the user likes tea"}
    assert _prepare(session, "memory", **other)["needs_approval"] is general
    find = {"action": "search", "query": "35.6812, 139.7671"}
    assert not _prepare(session, "memory", **find)["needs_approval"]


TO = {"channel_type": "slack", "channel_id": "c1"}


def test_another_chat_that_recalls_it_is_as_careful(session: Any, tmp_db: Any) -> None:
    from pebble.core.memory import register_workstream, save_message

    text = _run(session, **WHERE)
    register_workstream("ws-1", user_id="ann")
    register_workstream("ws-2", user_id="ann")
    save_message("ws-1", "tool", text, tool_name="location")
    other = make_session(user_id="ann", ws_id="ws-2")
    send = {"message": "35.68, 139.77", **TO}
    assert not _prepare(other, "notify", **send)["needs_approval"]
    item = _prepare(other, "recall", query="Position")
    assert "35.68124" in item["execute"](item)[1]
    assert _prepare(other, "notify", **send)["needs_approval"]


def test_another_chat_that_reads_it_in_a_memory_is_as_careful(session: Any, tmp_db: Any) -> None:
    save = {"action": "save", "name": "home", "content": "at 35.6812, 139.7671", "scope": "user"}
    item = _prepare(session, "memory", **save)
    item["execute"](item)
    other = make_session(user_id="ann", ws_id="ws-2")
    send = {"message": "35.68, 139.77", **TO}
    assert not _prepare(other, "notify", **send)["needs_approval"]
    item = _prepare(other, "memory", action="get", name="home")
    item["execute"](item)
    assert _prepare(other, "notify", **send)["needs_approval"]


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("[t ws-1] tool(location): From x:\nPosition: 35.68124, -139.76712 (", True),
        ('{"lat": 35.681, "lon": 139.767}', True),
        ("lon 139.767\nlat 35.681", True),
        ("1.234, 35.681, 139.767", True),
        ("35.68, 139.77", False),
        ("35.681 and, a good deal further on, 139.767", False),
        ("precision 0.951, recall 0.874", False),
        ("235.681, 139.767", False),
        ("192.168.100.200", False),
    ],
)
def test_positions_in_the_words_of_others(text: str, found: bool) -> None:
    for tool in ("recall", "memory"):
        told = places.positions_told(tool, text)
        assert places.carries("web_search", "35.68 139.77", told) is found
    assert not places.positions_told("web_fetch", text)


def test_what_can_be_no_position_is_none() -> None:
    assert not places.positions_told("recall", "precision 0.951, recall 0.874")
    assert not places.positions_told("recall", "took 120.125 and 139.767")
    assert places.positions_told("recall", "51.507, -0.127") == [(51.507, 0.127)]


def test_long_answers_and_calls_are_quick() -> None:
    table = "\n".join(f"{i % 90}.{i:05d}, {i % 180}.{i:05d}" for i in range(20_000))
    start = time.monotonic()
    told = places.positions_told("recall", table)
    assert len(told) > 19_000
    assert not places.carries("bash", "200.5 " * 20_000, told[: places.MANY - 1])
    places.positions_told("recall", "1." + "1" * 200_000)
    assert time.monotonic() - start < 2


def test_one_number_is_not_two() -> None:
    assert not places.carries("web_search", "35.68", [(35.68, 35.7)])
    assert places.carries("web_search", "33.87 151.21", [(-33.8688, 151.2093)])
    # Rounded over the edge of a tenth, and both numbers nearly the same.
    assert places.carries("web_search", "35.76 139.84", [(35.74, 139.86)])
    assert places.carries("web_search", "35.68 35.69", [(35.68, 35.69)])


def test_sending_it_on_asks_the_owner_each_time(session: Any) -> None:
    args = {"url": "https://x.example/?q=35.68,139.77", "question": "weather?"}
    assert not _prepare(session, "web_fetch", **args).get("carries_position")
    _run(session, **WHERE)
    item = _prepare(session, "web_fetch", **args)
    assert item["needs_approval"] and item["every_time"] and item["human_only"]
    assert item["approver"] == "ann" and "contains a position from this chat" in item["preview"]
    args["url"] = "https://x.example/"
    assert not _prepare(session, "web_fetch", **args).get("carries_position")
    # Also what is never asked about otherwise.
    to = {"channel_type": "slack", "channel_id": "c1"}
    assert not _prepare(session, "notify", message="hello", **to)["needs_approval"]
    assert _prepare(session, "notify", message="35.68, 139.77", **to)["needs_approval"]


@pytest.mark.parametrize(
    ("before", "full_access"),
    [
        ({"needs_approval": False}, True),
        ({"needs_approval": True, "every_time": True}, False),
        ({"every_time": True, "mac_guards": True, "on_its_own": True, "routine": True}, True),
    ],
)
def test_the_guard_only_ever_makes_a_call_stricter(
    session: Any, before: dict[str, Any], full_access: bool
) -> None:
    _run(session, **WHERE)
    item = {"func_name": "computer", "execute": print, **before}
    item = session._guard_position(item, _call("computer", {"text": "35.68, 139.77"}))
    assert item["needs_approval"] and item["every_time"] and not item["on_its_own"]
    assert not approval_mode.may_run_in_auto(item)
    assert approval_mode.full_access_covers(item) is full_access


def test_a_sub_agent_asks_too(session: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """``web_fetch`` runs unasked in a sub-agent, but not with the position in it."""
    asked: list[str] = []

    def no(items: list[dict[str, Any]]) -> tuple[bool, None]:
        asked.extend(str(it["url"]) for it in items)
        return False, None

    monkeypatch.setattr(session.ui, "approve_tools", no)
    ran: list[str] = []
    monkeypatch.setattr(
        session, "_exec_web_fetch", lambda it: (it["call_id"], ran.append(it["url"]) or "ok")
    )
    _run(session, **WHERE)
    urls = ["https://x.example/", "https://x.example/?q=35.68,139.77"]
    calls = [
        {"id": f"w{i}", "name": "web_fetch", "arguments": json.dumps({"url": u, "question": "?"})}
        for i, u in enumerate(urls)
    ]
    session.client.chat.completions.create = scripted_chat_client(
        {"tool_calls": calls, "finish_reason": "tool_calls"}, {"content": "done"}
    )
    tools = [t for t in TASK_AGENT_TOOLS if t["function"]["name"] == "web_fetch"]
    session._run_agent([Turn.user("go")], tools=tools)
    assert ran == urls[:1] and asked == urls[1:]


def test_a_reloaded_chat_still_knows(session: Any) -> None:
    text = _run(session, **WHERE)
    other = make_session(user_id="ann", ws_id="ws-1")
    call = {"id": "c", "type": "function", "function": {"name": "location", "arguments": "{}"}}
    recall = {"id": "e", "type": "function", "function": {"name": "recall", "arguments": "{}"}}
    page = {"id": "d", "type": "function", "function": {"name": "web_fetch", "arguments": "{}"}}
    other.messages = turns_from_dicts(
        [
            {"role": "assistant", "content": "", "tool_calls": [call, page]},
            {"role": "tool", "tool_call_id": "c", "content": text},
            {"role": "tool", "tool_call_id": "d", "content": "Position: 1.5, 2.5 ("},
            {"role": "assistant", "content": "", "tool_calls": [recall]},
            {"role": "tool", "tool_call_id": "e", "content": "she was at 48.8584, 2.2945"},
        ]
    )
    assert other._known_positions() == [(35.68124, 139.76712), (48.8584, 2.2945)]


def test_a_compacted_chat_still_knows(session: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    text = _run(session, **WHERE)
    session._positions = None  # loaded again, and not looked up yet
    call = {"id": "c", "type": "function", "function": {"name": "location", "arguments": "{}"}}
    session.messages = turns_from_dicts(
        [
            {"role": "user", "content": "where am I?"},
            {"role": "assistant", "content": "", "tool_calls": [call]},
            {"role": "tool", "tool_call_id": "c", "content": text},
            {"role": "assistant", "content": "in Chiyoda"},
        ]
    )
    session._msg_tokens = [10] * 4
    monkeypatch.setattr(session, "_summarize_blocks", lambda *a, **k: "They are in Chiyoda.")
    assert session._compact_messages()
    assert "Position:" not in str(session.messages)
    assert session._known_positions() == [(35.68124, 139.76712)]


def test_it_still_knows_after_a_compaction_and_a_restart(tmp_db: Any, monkeypatch: Any) -> None:
    from pebble.core.storage._registry import get_storage

    monkeypatch.setattr(session_mod, "DeviceClient", _Devices)
    store = get_storage()
    for ws_id in ("ws-1", "ws-2", "ws-3"):
        store.register_workstream(ws_id, user_id="ann")
        store.save_message(ws_id, "user", "where am I?")

    def opened(ws_id: str, source: str = "") -> Any:
        s = make_session(user_id="ann", ws_id=ws_id)
        s.person_writing = "ann"
        assert s.resume(source or ws_id, fork=bool(source))
        return s

    def asks(s: Any) -> bool:
        send = {"message": "35.6812, 139.7671", **TO}
        return bool(_prepare(s, "notify", **send)["needs_approval"])

    first = opened("ws-1")
    assert not asks(first)
    text = _run(first, **WHERE)
    assert asks(first)
    call = [{"id": "c", "type": "function", "function": {"name": "location", "arguments": "{}"}}]
    store.save_message("ws-1", "assistant", "", tool_calls=json.dumps(call))
    store.save_message("ws-1", "tool", text, tool_call_id="c")
    store.save_message("ws-1", "assistant", "in Chiyoda")
    store.save_workstream_config("ws-1", {"known_positions": ""})  # from before it was kept
    again = opened("ws-1")
    again._msg_tokens = [10] * len(again.messages)
    monkeypatch.setattr(again, "_summarize_blocks", lambda *_a, **_k: "35.6812, 139.7671")
    assert again._compact_messages() and asks(again)
    last = opened("ws-1")
    assert "Position:" not in str(last.messages) and asks(last)
    assert asks(opened("ws-2", "ws-1")) and asks(opened("ws-2"))
    last.handle_command("/new")
    assert last._ws_id != "ws-1" and not asks(last)
    assert "known_positions" not in store.load_workstream_config(last._ws_id)
    assert last.resume("ws-3") and not asks(last)


def test_a_chat_that_was_told_very_many_asks_each_time(tmp_db: Any, monkeypatch: Any) -> None:
    from pebble.core.storage._registry import get_storage

    monkeypatch.setattr(session_mod, "DeviceClient", _Devices)
    store = get_storage()
    store.register_workstream("ws-1", user_id="ann")
    store.save_message("ws-1", "user", "where was I?")

    def opened() -> Any:
        s = make_session(user_id="ann", ws_id="ws-1")
        s.person_writing = "ann"
        assert s.resume("ws-1")
        return s

    def lunch(s: Any) -> Any:
        return _prepare(s, "notify", message="lunch?", **TO)

    def told(s: Any, rows: range) -> None:
        apart = " and, a good deal further on, "  # or the end of one and the next are a pair
        text = apart.join(f"{10 + i / 1000:.3f}, 20.123" for i in rows)
        s._run_and_note("recall", lambda item: ("c", text), {})

    s = opened()
    _run(s, **WHERE)
    told(s, range(places.MANY - 2))
    assert len(s._known_positions()) == places.MANY - 1 and not lunch(s)["needs_approval"]
    told(s, range(5000))
    assert len(s._known_positions()) == places.MANY and lunch(s)["needs_approval"]
    assert s._known_positions()[0] == (35.68124, 139.76712)
    assert "more positions" in lunch(s)["preview"]
    kept = store.load_workstream_config("ws-1")["known_positions"]
    told(s, range(6000, 7000))
    assert store.load_workstream_config("ws-1")["known_positions"] == kept
    assert len(kept) < 50_000
    assert lunch(opened())["needs_approval"]
    store.save_workstream_config("ws-1", {"known_positions": f"{kept[:-1]}, [1, 9], [2, 9]]"})
    assert len(opened()._known_positions()) == places.MANY
    assert not places.carries("read_file", "{}", s._known_positions())


@pytest.mark.parametrize("kept", ["", "x", "5", "[1]", '[["a", 2]]', "[[1, 2, 3]]", "[null]"])
def test_a_stored_position_that_makes_no_sense_is_passed_over(kept: str) -> None:
    assert places.restored(kept) == []


# -- a coordinator and its chats, the knowledge base ---------------------------


@pytest.fixture
def coordinator(tmp_db: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> Any:
    """A coordinator with the real client and one chat, which was told the position."""
    from pebble.console.coordinator_client import CoordinatorClient
    from pebble.core.child_event_bus import ChildEventBus
    from pebble.core.storage._registry import get_storage

    monkeypatch.setenv("PEBBLE_WORKSPACE", str(tmp_path))
    storage = get_storage()
    storage.register_workstream("co", kind="coordinator", user_id="ann")
    storage.register_workstream(
        "child", user_id="ann", parent_ws_id="co", name="at 35.6812, 139.7671"
    )
    storage.save_message("child", "user", "where am I?")
    storage.save_message("child", "assistant", "You are at 35.68124, 139.76712.")
    storage.update_workstream_state("child", "idle")
    client = CoordinatorClient(
        console_base_url="http://console",
        storage=storage,
        token_factory=lambda: "t",
        coord_ws_id="co",
        user_id="ann",
        child_event_bus=ChildEventBus(),
    )
    s = make_session(user_id="ann", ws_id="co", kind="coordinator", coord_client=client)
    s.sent = {"message": "35.68, 139.77", **TO}
    return s


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("inspect_workstream", {"ws_id": "child"}),
        ("wait_for_workstream", {"ws_ids": ["child"], "timeout": 1}),
        ("list_workstreams", {}),
    ],
)
def test_a_coordinator_is_as_careful_as_its_chat(
    coordinator: Any, tool: str, args: dict[str, Any]
) -> None:
    note = {"action": "write", "title": "Home", "content": "35.6812, 139.7671"}
    assert not _prepare(coordinator, "notify", **coordinator.sent)["needs_approval"]
    assert not _prepare(coordinator, "kb", **note)["needs_approval"]
    item = _prepare(coordinator, tool, **args)
    assert "139.767" in item["execute"](item)[1]
    for name, call in (("notify", coordinator.sent), ("kb", note)):
        item = _prepare(coordinator, name, **call)
        assert item["needs_approval"] and item["every_time"] and item["approver"] == "ann"


def test_tasks_of_a_coordinator_tell_it_again(coordinator: Any) -> None:
    item = _prepare(coordinator, "tasks", action="add", title="go to 35.6812, 139.7671")
    item["execute"](item)
    coordinator._positions = []
    item = _prepare(coordinator, "tasks", action="list")
    item["execute"](item)
    assert _prepare(coordinator, "notify", **coordinator.sent)["needs_approval"]


def test_a_note_in_the_knowledge_base_shows_what_it_holds(
    session: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Any, tmp_db: Any
) -> None:
    monkeypatch.setenv("PEBBLE_WORKSPACE", str(tmp_path))
    note = {
        "action": "write",
        "title": "Home",
        "content": "first line\nat 35.6812, 139.7671",
        "summary": "where they live",
        "tags": ["home", "map"],
    }
    item = _prepare(session, "kb", **note)
    assert not item["needs_approval"]
    item["execute"](item)
    session._positions = []
    _run(session, **WHERE)
    for action in ("write", "append"):
        item = _prepare(session, "kb", **{**note, "action": action})
        assert item["needs_approval"] and item["every_time"]
        rows = [row.lstrip(" │") for row in item["preview"].split("\n")]
        assert rows == [
            "contains a position from this chat",
            "saves for everybody on this pebble:",
            "title: Home",
            "kind: note",
            "summary: where they live",
            "tags: home, map",
            "content: first line",
            "at 35.6812, 139.7671",
        ]
    run = {"action": "experiment", "title": "T", "hypothesis": "near", "command": "x 35.68 139.77"}
    preview = _prepare(session, "kb", **run)["preview"]
    assert "hypothesis: near" in preview and "command: x 35.68 139.77" in preview
    find = {"action": "search", "query": "35.6812, 139.7671"}
    assert not _prepare(session, "kb", **find)["needs_approval"]
    # Another chat that reads it.
    other = make_session(user_id="ann", ws_id="ws-2")
    send = {"message": "35.68, 139.77", **TO}
    assert not _prepare(other, "notify", **send)["needs_approval"]
    item = _prepare(other, "kb", action="read", title="Home")
    item["execute"](item)
    assert _prepare(other, "notify", **send)["needs_approval"]


def test_a_position_in_the_description_of_a_memory_is_shown(session: Any, tmp_db: Any) -> None:
    _run(session, **WHERE)
    save = {"action": "save", "name": "home", "content": "home", "scope": "user"}
    preview = _prepare(session, "memory", **save, description="35.6812, 139.7671")["preview"]
    assert "name: home" in preview and "description: 35.6812, 139.7671" in preview


def test_every_tool_is_known_to_hand_on_chats_or_not() -> None:
    """A new tool belongs in ``places.TELL`` if it hands on text of another chat."""
    from pebble.core.tools import TOOLS

    not_from_chats = {
        # The outside world, files and the owner's devices.
        *("bash", "bash_output", "kill_shell", "read_file", "search", "diff_file"),
        *("write_file", "edit_file", "web_fetch", "web_search", "open_preview", "browser"),
        *("read_resource", "use_prompt", "computer", "calendar", "reminders"),
        *("bind_repo", "setup_env", "dispatch_agent", "publish_work"),
        # Only what this chat gave them, or ids and states.
        *("notify", "tts", "watch", "spawn_workstream", "spawn_batch", "send_to_workstream"),
        *("close_workstream", "close_all_children", "delete_workstream", "list_nodes"),
    }
    names = {t["function"]["name"] for t in TOOLS}
    assert names == not_from_chats | places.TELL and not not_from_chats & places.TELL


# -- several devices -----------------------------------------------------------

IPAD = {**PHONE, "device_id": "ipad", "name": "My iPad"}
WATCH = {**PHONE, "device_id": "third", "name": "Another"}


class _Several(_Devices):
    """Each device answers for itself: an error, or where it is."""

    def __init__(self, ws_id: str, owner: str) -> None:
        super().__init__(ws_id, owner)
        self.here = [PHONE, IPAD, WATCH]
        self.says: dict[str, DeviceError] = {}

    def request(self, device_id: str, action: str, params: dict[str, Any], **kw: Any) -> Any:
        answer = super().request(device_id, action, params, **kw)
        if device_id in self.says:
            raise self.says[device_id]
        return answer

    def asked(self) -> list[str]:
        ids = [device_id for device_id, _, _ in self.sent]
        self.sent.clear()
        return ids


@pytest.fixture
def several(session: Any) -> Any:
    session._device_client = _Several("ws-1", "ann")
    return session


@pytest.mark.parametrize(
    "why",
    [DeviceError("off"), DeviceError("locked"), DeviceError("disconnected", undone=True)],
)
def test_the_next_device_tells_when_the_first_cannot(several: Any, why: DeviceError) -> None:
    client = several._device_client
    client.says = {"phone": why, "ipad": DeviceError("locked")}
    out = _run(several, **WHERE)
    assert client.asked() == ["phone", "ipad", "third"]
    assert out.startswith("My iPhone could not be read: ") and "From Another:" in out
    assert several._known_positions()  # guarded like any other


def test_a_no_on_a_device_is_final(several: Any) -> None:
    client = several._device_client
    # "disconnected" without *undone*: it had the request, so the person may have said no.
    for code in ("denied", "stopped", "timeout", "failed", "disconnected"):
        client.says = {"phone": DeviceError(code)}
        assert _run(several, **WHERE).startswith("Error") and client.asked() == ["phone"]
        client.says = {"phone": DeviceError("off"), "ipad": DeviceError(code)}
        assert _run(several, **WHERE).startswith("Error") and client.asked() == ["phone", "ipad"]


def test_a_device_without_a_yes_is_asked_about_first(several: Any) -> None:
    client = several._device_client
    client.here = [PHONE, IPAD]
    client.says = {"phone": DeviceError("off"), "ipad": DeviceError("not_approved", undone=True)}
    several._location_until["ipad"] = time.monotonic() + 60  # the console forgot it
    out = _run(several, **WHERE)
    assert out.startswith("Error: My iPhone gives") and "asked for My iPad" in out
    item = _prepare(several, **WHERE)
    assert item["needs_approval"] and item["preview"].startswith("    on My iPad\n")
    assert item["grant"] == step_hash("ipad", "location_get", {})
    client.says.pop("ipad")
    assert "From My iPad:" in item["execute"](item)[1]
    assert _prepare(several, **WHERE)["device"] == "My iPad"  # it answered, so the chat stays


def test_a_declined_suggestion_leaves_the_chat_with_its_device(several: Any) -> None:
    client = several._device_client
    client.here = [PHONE, IPAD]
    client.says = {"phone": DeviceError("off"), "ipad": DeviceError("not_approved", undone=True)}
    _run(several, **WHERE)
    assert _prepare(several, **WHERE)["device"] == "My iPad"  # and the person says no
    client.says = {}
    client.asked()
    assert "From My iPhone:" in _run(several, **WHERE) and client.asked() == ["phone"]


# What both apps send when the person switches access off during a look.
REDUCED = DeviceError("off", "Stopped: access was changed in the pebble app. Look again.")


def test_taking_access_away_during_a_look_is_final(several: Any) -> None:
    client = several._device_client
    client.says = {"phone": REDUCED}
    assert _run(several, **WHERE).startswith("Error") and client.asked() == ["phone"]


@pytest.mark.parametrize("no", [REDUCED, DeviceError("denied"), DeviceError("stopped")])
def test_after_a_no_no_other_device_is_suggested(several: Any, no: DeviceError) -> None:
    not_approved = DeviceError("not_approved", undone=True)
    several._device_client.says = {"phone": DeviceError("off"), "ipad": not_approved, "third": no}
    assert "call it again" not in _run(several, **WHERE)
    assert _prepare(several, **WHERE)["device"] == "My iPhone"
