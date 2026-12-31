"""An admin's ``deny`` rule holds for every tool, asked about or not (docs/governance.md)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from pebble.core.policy import invalidate_policy_cache
from pebble.core.storage._registry import get_storage
from pebble.core.tools import TASK_AGENT_TOOLS
from pebble.core.trajectory import Turn
from pebble.server import WebUI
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
