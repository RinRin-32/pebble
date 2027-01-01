"""Settings, Usage and activity: usage, the log and the memories, run in node."""

from __future__ import annotations

import ast
import re
import shutil
from typing import Any

import pytest

from pebble.core import approval_mode, full_access
from tests.settings_page import open_page
from tests.test_settings_js import _ROOT

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")

_CODE = _ROOT / "console/static/activity_settings.js"
_USAGE = "/v1/api/admin/usage"
_LOG = "/v1/api/admin/audit"
_MEMORIES = "/v1/api/admin/memories"
_RIGHTS = "admin.usage,admin.audit,admin.memories"
# Answers go by the address without what is asked for; the page's own words for time.
_BEFORE = """
Object.defineProperty(El.prototype, "style", { get() { return (this.looks ||= {}); } });
Object.defineProperty(El.prototype, "firstChild", { get() { return this.kids[0]; } });
globalThis.formatRelativeTime = (t) => "at " + t;
const real = authFetch;
globalThis.authFetch = async (url, o) => {
  const res = await real(url, o);
  const [path, asked] = url.split("?");
  if (globalThis.slow?.(asked)) await wait(40);
  const answer = globalThis.answer?.(path, new URLSearchParams(asked)) ?? replies[path] ?? {};
  return { ...res, json: async () => (res.ok ? answer : { error: "No, not this" }) };
};
"""


class _Code:
    def read_text(self, encoding: str) -> str:
        return _BEFORE + _CODE.read_text(encoding)


def _run(page: str, steps: str = "", rights: str = _RIGHTS, **more: Any) -> dict[str, Any]:
    return open_page(_Code(), page, steps, rights=rights, **more)  # type: ignore[arg-type]


def _asked(run: dict[str, Any], path: str) -> list[dict[str, str]]:
    """What was asked for at *path*, one after the other."""
    return [
        dict(re.findall(r"(\w+)=([^&]*)", url)) for url in run["read"] if url.split("?")[0] == path
    ]


# Picks a choice in a row of radio buttons.
_PICK = """const pick = async (value) => {
  root.all().find((e) => e.type === "radio" && e.value === value).on.change(); await wait(); };
"""

# ----- usage -----


def _used(key: str = "", prompt: int = 0, completion: int = 0) -> dict[str, Any]:
    return {
        "key": key,
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "tool_calls_count": 1,
        "cache_creation_tokens": 7,
        "cache_read_tokens": 8,
    }


def test_usage_shows_the_sum_and_bars_next_to_the_largest() -> None:
    replies = {
        _USAGE: {
            "summary": [_used("", 300, 100)],
            "breakdown": [_used("2027-01-01", 200, 100), _used("2027-01-02", 100, 0)],
        }
    }
    steps = 'out.bars = root.all().filter((e) => e.className === "set-amount").map((e) => e.style.width);'
    run = _run("usage", steps, replies=replies)
    text = run["text"].split("|")
    assert {"400 tokens", "300 sent to models, 100 written by them", "1 step with tools"} <= set(
        text
    )
    assert {"8 tokens from the cache", "7 put into it", "2027-01-02", "100 tokens"} <= set(text)
    assert [round(float(w.strip("%"))) for w in run["bars"]] == [100, 33]


def test_usage_asks_for_what_is_chosen() -> None:
    replies = {_USAGE: {"summary": [_used()], "breakdown": [_used()]}}
    steps = _PICK + 'await pick("30"); await pick("user"); await pick("model");'
    run = _run("usage", steps, replies=replies)
    asked = _asked(run, _USAGE)
    assert [a["group_by"] for a in asked] == ["day", "day", "user", "model"]
    first, longer = (a["since"][:10] for a in asked[:2])
    assert longer < first
    assert "Each model" in run["text"] and "Not known" in run["text"]


def test_a_late_answer_does_not_replace_a_newer_one() -> None:
    steps = (
        _PICK
        + """
        globalThis.slow = (asked) => asked.includes("group_by=user");
        globalThis.answer = (_, q) => ({ summary: [{}], breakdown: [{ key: "by " + q.get("group_by") }] });
        const late = pick("user"); await pick("model"); await late; await wait(60);"""
    )
    run = _run("usage", steps, replies={_USAGE: {"summary": [{}], "breakdown": []}})
    assert "by model" in run["text"] and "by user" not in run["text"]


def test_no_usage_and_no_answer_are_said() -> None:
    empty = {_USAGE: {"summary": [_used()], "breakdown": []}}
    assert "Nothing was used in this time" in _run("usage", replies=empty)["text"]
    assert "Could not load the usage" in _run("usage", replies=empty, refuse=_USAGE)["text"]


# ----- the log -----


def _event(number: int, **more: Any) -> dict[str, Any]:
    return {
        "event_id": f"e{number}",
        "timestamp": "2027-01-01T10:00:00",
        "user_id": "u1",
        "username": "ann",
        "action": "role.create",
        "resource_type": "role",
        "resource_id": f"r{number}",
        "detail": '{"name": "Helper", "rights": ["read"]}',
        "ip_address": "192.0.2.7",
    } | more


def test_an_event_tells_who_did_what_and_opened_everything() -> None:
    events = [_event(1), _event(2, action="new.thing", detail="{", username="", user_id="")]
    run = _run("audit", replies={_LOG: {"events": events, "total": 2}})
    text = run["text"]
    assert "Added a role" in text and "ann · at 2027-01-01T10:00:00 · name: Helper" in text
    assert 'role.create\nrole r1\nname: Helper\nrights: ["read"]' in text
    assert "|new.thing|" in text and "pebble · at" in text
    assert "192.0.2.7" not in text


def test_the_log_goes_on_where_it_ended_without_showing_one_twice() -> None:
    steps = 'globalThis.answer = () => ({ events: JSON.parse(globalThis.later), total: 52 }); globalThis.later = %r; await press("Show more"); out.n = root.all().filter((e) => e.tag === "details").length;'
    later = '[{"event_id":"e49","action":"a","timestamp":"x"},{"event_id":"e50","action":"b","timestamp":"x"}]'
    replies = {_LOG: {"events": [_event(n) for n in range(50)], "total": 51}}
    run = _run("audit", steps % later, replies=replies)
    assert [a.get("offset") for a in _asked(run, _LOG)] == ["0", "50"]
    assert run["n"] == 51
    assert "Show more" not in run["text"]


def test_the_log_can_be_narrowed_and_starts_anew() -> None:
    replies = {
        _LOG: {"events": [_event(n) for n in range(50)], "total": 99},
        "/v1/api/admin/users": {"users": [{"user_id": "u1", "username": "ann"}]},
    }
    steps = 'await press("Show more"); await set("Who", "u1"); await set("What", "role.create");'
    asked = _asked(_run("audit", steps, replies=replies), _LOG)
    assert asked[2] == {"limit": "50", "offset": "0", "user_id": "u1"}
    assert asked[3] == asked[2] | {"action": "role.create"}


def test_without_the_right_for_users_the_log_is_still_there() -> None:
    replies = {_LOG: {"events": [_event(1)], "total": 1}}
    steps = 'out.who = Boolean(named("Who"));'
    run = _run("audit", steps, replies=replies, refuse="/admin/users")
    assert "Added a role" in run["text"] and run["who"] is False


def _written_down() -> set[str]:
    """Every name the server gives to something in the log, as far as it stands in the code."""
    found: set[str] = set()
    for path in _ROOT.rglob("*.py"):
        for call in ast.walk(ast.parse(path.read_text("utf-8"))):
            if not isinstance(call, ast.Call):
                continue
            name = getattr(call.func, "id", getattr(call.func, "attr", ""))
            if name != "record_audit" or len(call.args) < 3:
                continue
            for part in ast.walk(call.args[2]):
                if isinstance(part, ast.Constant) and isinstance(part.value, str):
                    found.add(part.value)
    return found


def test_every_action_of_the_server_has_words() -> None:
    code = _CODE.read_text("utf-8")
    block = code[code.index("const ACTIONS = {") : code.index("const PAGE")]
    words = set(re.findall(r'^    "([\w.]+)":', block, re.M))
    server = {a for a in _written_down() if "." in a.strip(".")}
    server |= {approval_mode.AUDIT_SET, approval_mode.AUDIT_DEFAULT}
    server |= {full_access.AUDIT_ARM, full_access.AUDIT_DISARM}
    assert len(server) > 60
    assert server - words == set()


# ----- memories -----


def _memory(number: int = 1, **more: Any) -> dict[str, Any]:
    return {
        "memory_id": f"m{number}",
        "name": f"note {number}",
        "type": "general",
        "scope": "project",
        "scope_id": "p1",
        "scope_label": "Garden",
        "description": "about tea",
        "content": "Water  the\n<b>plants</b>",
        "created": "C",
        "updated": "U",
        "access_count": 2,
    } | more


def test_memories_say_where_they_count_and_open() -> None:
    steps = 'root.all().find((e) => e.className?.includes("set-link")).on.click();'
    run = _run("memories", steps, replies={_MEMORIES: {"memories": [_memory()], "total": 1}})
    assert "For one project: Garden · Facts · at U · about tea" in run["text"]
    assert "1 memory" in run["text"] and run["opened"] == ["memory-m1"]


def test_memories_are_searched_and_narrowed() -> None:
    steps = """const s = named("Search memories"); s.value = " tea "; s.on.input(); s.on.input(); await wait(350);
        await set("Kind", "feedback"); await set("Where it counts", "global");"""
    run = _run(
        "memories",
        steps,
        replies={_MEMORIES + "/search": {"memories": []}, _MEMORIES: {"memories": []}},
    )
    assert _asked(run, _MEMORIES) == [{"limit": "200"}]
    asked = _asked(run, _MEMORIES + "/search")
    # Two letters typed quickly are one search.
    assert len(asked) == 3 and asked[0] == {"q": "tea", "limit": "50"}
    assert asked[-1] == {"q": "tea", "limit": "50", "type": "feedback", "scope": "global"}
    assert "There are no memories here" in run["text"]


def test_a_cut_list_of_memories_says_so() -> None:
    many = [_memory(n) for n in range(50)]
    run = _run("memories", replies={_MEMORIES: {"memories": many, "total": 1234}})
    assert re.search(r"The latest 50 of 1\D?234", run["text"])
    steps = 'const s = named("Search memories"); s.value = "x"; s.on.input(); await wait(350);'
    replies = {_MEMORIES: {"memories": []}, _MEMORIES + "/search": {"memories": many, "total": 50}}
    assert "The latest 50 that fit" in _run("memories", steps, replies=replies)["text"]


def test_a_memory_is_shown_whole_and_deleted_after_a_question() -> None:
    replies = {_MEMORIES + "/m1": _memory()}
    run = _run("memory-m1", 'await press("Delete");', replies=replies, agree=False)
    assert "Water  the\n<b>plants</b>" in run["text"] and "Used 2 times" in run["text"]
    assert run["heads"] == [{"label": "note 1", "lead": "about tea"}]
    assert "cannot be undone" in run["asked"][0] and run["sent"] == []
    run = _run("memory-m1", 'await press("Delete");', replies=replies)
    assert run["sent"] == [["DELETE", _MEMORIES + "/m1", None]] and run["opened"] == ["memories"]


@pytest.mark.parametrize("page", ["usage", "audit", "memories", "memory-m1"])
def test_each_page_needs_its_own_right(page: str) -> None:
    mine = {"usage": "admin.usage", "audit": "admin.audit"}.get(page, "admin.memories")
    others = ",".join(r for r in _RIGHTS.split(",") if r != mine)
    assert _run(page, rights=others, replies={})["read"] == []
    assert _run(page, rights=mine, replies={})["read"] != []
