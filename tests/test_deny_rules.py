"""An admin's ``deny`` rule holds for every tool, asked about or not (docs/governance.md)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from pebble.core import browser
from pebble.core import session as session_mod
from pebble.core.policy import invalidate_policy_cache
from pebble.core.storage._registry import get_storage
from pebble.core.tools import TASK_AGENT_TOOLS
from pebble.core.trajectory import Turn
from pebble.server import WebUI
from tests import test_agenda_tools, test_computer_tool
from tests._session_helpers import make_session, scripted_chat_client


@pytest.fixture
def session(tmp_db: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> Any:
    s = make_session(user_id="ann", ws_id="ws-1")
    get_storage().register_workstream("ws-1", user_id="ann")
    s.ui = WebUI(ws_id="ws-1", user_id="ann")
    s.ran = []

    def run(item: dict[str, Any]) -> tuple[str, str]:
        s.ran.append(item["func_name"])
        return item["call_id"], "ok"

    for tool in ("read_file", "search", "recall"):
        monkeypatch.setattr(s, f"_exec_{tool}", run)
    monkeypatch.setattr(s, "_resolve_search_client", lambda: object())
    file = tmp_path / "a.txt"
    file.write_text("x")
    monkeypatch.setattr(s, "_workspace_cwd", lambda: str(tmp_path))  # the chat's own folder
    s.calls = [
        {"id": "c0", "name": "read_file", "arguments": json.dumps({"path": str(file)})},
        {"id": "c1", "name": "search", "arguments": json.dumps({"query": "x"})},
    ]
    return s


def _rule(pattern: str, action: str = "deny", priority: int = 0) -> None:
    get_storage().create_tool_policy(
        policy_id=f"{pattern}-{action}",
        name="rule",
        tool_pattern=pattern,
        action=action,
        priority=priority,
        org_id="",
        enabled=True,
        created_by="admin",
    )
    invalidate_policy_cache()


def _chat(s: Any) -> list[str]:
    calls = [
        {"id": c["id"], "function": {"name": c["name"], "arguments": c["arguments"]}}
        for c in s.calls
    ]
    return [str(text) for _, text in s._execute_tools(calls)[0]]


def _sub_agent(s: Any) -> list[str]:
    s.client.chat.completions.create = scripted_chat_client(
        {"tool_calls": s.calls, "finish_reason": "tool_calls"}, {"content": "done"}
    )
    turns = [Turn.user("go")]
    s._run_agent(turns, tools=TASK_AGENT_TOOLS)
    return [t.text or "" for t in turns if t.role.value == "tool"]


@pytest.mark.parametrize("run", [_chat, _sub_agent])
def test_a_tool_that_never_asks_is_refused(session: Any, run: Any) -> None:
    _rule("read_*")
    told = run(session)
    assert session.ran == ["search"]
    assert "Blocked by tool policy" in told[0] and "read_file" in told[0]
    assert told[1] == "ok"


@pytest.mark.parametrize("run", [_chat, _sub_agent])
def test_other_rules_do_not_refuse(session: Any, run: Any) -> None:
    _rule("*", "deny", priority=-1)
    _rule("read_file", "ask")
    _rule("search", "allow")
    assert run(session) == ["ok", "ok"]


def test_a_rule_that_cannot_be_read_refuses_nothing(
    session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: Any) -> None:
        raise RuntimeError("no database")

    monkeypatch.setattr("pebble.core.session.evaluate_tool_policy", broken)
    assert _chat(session) == ["ok", "ok"]
    assert "web_search" in _names(session._get_active_tools())


def test_a_wrong_call_keeps_its_own_error(session: Any) -> None:
    _rule("read_file")
    session.calls = [{"id": "c0", "name": "read_file", "arguments": "{}"}]
    assert "Blocked" not in _chat(session)[0]


def _names(tools: Any) -> set[str]:
    return {t["function"]["name"] for t in tools or []}


@pytest.mark.parametrize("native", [True, False])
def test_a_forbidden_search_is_not_offered(
    session: Any, native: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Some providers search by themselves, so the call never comes to pebble."""
    caps = SimpleNamespace(supports_web_search=native, supports_tool_search=False)
    monkeypatch.setattr(session, "_get_capabilities", lambda: caps)
    assert "web_search" in _names(session._get_active_tools())
    _rule("web_search")
    names = _names(session._get_active_tools())
    assert "web_search" not in names and "web_fetch" in names


def test_a_forbidden_search_is_not_offered_to_a_sub_agent(session: Any) -> None:
    sent: list[set[str]] = []
    script = scripted_chat_client({"content": "a"}, {"content": "b"})

    def create(**kwargs: Any) -> Any:
        sent.append(_names(kwargs.get("tools")))
        return script(**kwargs)

    session.client.chat.completions.create = create
    session._run_agent([Turn.user("go")], tools=TASK_AGENT_TOOLS)
    _rule("web_search")
    session._run_agent([Turn.user("go")], tools=TASK_AGENT_TOOLS)
    assert "web_search" in sent[0] and sent[1] == sent[0] - {"web_search"}


@pytest.mark.parametrize("native", [True, False])
def test_without_a_search_server_only_a_provider_can_search(
    session: Any, native: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    caps = SimpleNamespace(supports_web_search=native, supports_tool_search=False)
    monkeypatch.setattr(session, "_get_capabilities", lambda: caps)
    monkeypatch.setattr(session, "_resolve_search_client", lambda: None)
    assert ("web_search" in _names(session._get_active_tools())) is native


# -- tools that ask under a second name ----------------------------------------

BY_TOOL: list[tuple[str, dict[str, Any], str]] = [
    ("write_file", {"path": "new.txt"}, "write_file"),
    ("write_file", {"path": "old.txt"}, "overwrite_file"),
    ("write_file", {"path": "old.txt", "mode": "append"}, "append_file"),
    ("skills", {"action": "find"}, "skills"),
    ("skills", {"action": "load", "name": "x"}, "skills__load__x__no-args"),
    ("browser", {"action": "open", "url": "https://a.example/"}, "browser"),
    ("browser", {"action": "click", "ref": "e5"}, "browser_act"),
    ("computer", {"action": "observe", "app": "com.a.b"}, "computer"),
    ("computer", {"action": "open", "app": "com.a.b"}, "computer_act"),
    ("calendar", {"action": "calendars"}, "calendar"),
    ("calendar", test_agenda_tools.NEW, "calendar_change"),
    ("reminders", {"action": "lists"}, "reminders"),
    ("reminders", test_agenda_tools.MILK, "reminders_change"),
    ("read_resource", {"uri": "res://x"}, "mcp_resource__res://x"),
    ("use_prompt", {"name": "mcp__a__hello"}, "mcp__a__hello"),
]


@pytest.fixture
def prepare(session: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> Any:
    """Prepares a call as the chat and its sub-agents do, with every tool there."""
    (tmp_path / "old.txt").write_text("before")
    monkeypatch.chdir(tmp_path)
    state = {"url": "https://a.example/", "refs": {"e5": {"role": "button", "name": "Pay"}}}
    monkeypatch.setattr(browser.BrowserClient, "call", lambda *_a, **_k: state)
    monkeypatch.setattr(browser, "get_browser_url", lambda: "http://gw:8000")
    monkeypatch.setattr(session_mod, "_screen_tool_url", lambda url, allow: (None, False))
    monkeypatch.setattr(session, "_high_risk_skill_denied", lambda _name: None)
    session._mcp_client = MagicMock()
    session.person_writing = "ann"
    session._get_capabilities = lambda *_a, **_k: SimpleNamespace(supports_vision=True)

    def run(tool: str, args: dict[str, Any]) -> dict[str, Any]:
        devices: Any = test_computer_tool if tool == "computer" else test_agenda_tools
        session._device_client = devices._Devices("ws-1", "ann")
        args = {"content": "x", **args} if tool == "write_file" else args
        call = {"id": "c", "function": {"name": tool, "arguments": json.dumps(args)}}
        return dict(session._prepare_guarded(call))

    # A change needs to know the calendars and lists of this chat.
    for tool, action in (("calendar", "calendars"), ("reminders", "lists")):
        session._exec_agenda(run(tool, {"action": action}))
    return run


@pytest.mark.parametrize(("tool", "args", "asks_as"), BY_TOOL)
def test_a_deny_holds_for_either_name(
    prepare: Any, tool: str, args: dict[str, Any], asks_as: str
) -> None:
    item = prepare(tool, args)
    assert not item.get("error") and (item.get("approval_label") or tool) == asks_as
    for name in {tool, asks_as}:
        _rule(name)
        assert "Blocked by tool policy" in prepare(tool, args)["error"], name
        get_storage().delete_tool_policy(f"{name}-deny")
        invalidate_policy_cache()
    assert not prepare(tool, args).get("error")


@pytest.mark.parametrize("args", [a for t, a, _ in BY_TOOL if t == "write_file"])
@pytest.mark.parametrize("run", [_chat, _sub_agent])
def test_a_file_stays_as_it_is(session: Any, run: Any, args: dict[str, Any], tmp_path: Any) -> None:
    file = tmp_path / args["path"]
    if args["path"] == "old.txt":
        file.write_text("before")
    session.ui.auto_approve = True
    call = json.dumps({**args, "path": str(file), "content": "after"})
    session.calls = [{"id": "c0", "name": "write_file", "arguments": call}]
    _rule("write_file")
    assert "Blocked by tool policy" in run(session)[0]
    if args["path"] == "old.txt":
        assert file.read_text() == "before"
    else:
        assert not file.exists()


def test_the_first_rule_that_fits_either_name_counts(prepare: Any) -> None:
    _rule("*", priority=-1)
    _rule("mcp_resource__res://x", "allow")
    assert not prepare("read_resource", {"uri": "res://x"}).get("error")
    assert prepare("read_resource", {"uri": "res://y"})["error"]


def test_an_allow_for_the_tool_does_not_answer_for_its_second_name(prepare: Any) -> None:
    _rule("skills", "allow")
    item = prepare("skills", {"action": "load", "name": "x"})
    assert item["needs_approval"] and not item.get("error")


# -- what the model is told ----------------------------------------------------


def test_the_instructions_do_not_offer_a_forbidden_search(
    session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []

    def agent(turns: list[Turn], **_kwargs: Any) -> str:
        seen.append(turns[0].text or "")
        return "done"

    monkeypatch.setattr(session, "_run_agent", agent)

    def told() -> list[str]:
        session._init_system_messages()
        session._exec_task({"call_id": "c", "prompt": "go"})
        return [str(session.system_messages[0]["content"]), seen[-1]]

    assert all("web_search" in text and "Web Search Policy" in text for text in told())
    _rule("web_search")
    for text in told():
        assert "web_search" not in text and "Web Search Policy" not in text
        assert "web_fetch" in text
