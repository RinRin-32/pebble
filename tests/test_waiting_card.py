"""A card that waits for a person shows all that will run, on every surface."""

from __future__ import annotations

import io
import json
from typing import Any
from unittest.mock import MagicMock

import pytest

from pebble.channels._formatter import TOO_LONG_TO_SHOW, format_approval_request
from pebble.core import approval_text
from pebble.core.session_ui_base import SessionUIBase
from tests._session_helpers import make_session
from tests.test_judge import _make_judge

LONG = "a" * 5000 + " the end"
HIDDEN = "echo ok \u202e\u200b\x1b[2m # \x1b[31mrm"
KEY_BLOCK = (
    "# -----BEGIN PRIVATE KEY-----\ntouch /tmp/x\n# -----END PRIVATE KEY-----"  # gitleaks:allow
)


@pytest.fixture
def chat(monkeypatch: pytest.MonkeyPatch) -> Any:
    session = make_session(user_id="ann", ws_id="ws-1")
    monkeypatch.setattr(session, "_resolve_search_client", lambda: object())
    return session


def _card(session: Any, tool: str, /, **args: Any) -> dict[str, Any]:
    call = {"id": "c1", "function": {"name": tool, "arguments": json.dumps(args)}}
    [card] = SessionUIBase._serialize_approval_items([session._safe_prepare_tool(call)])
    assert card["needs_approval"] and not card["error"], card
    return card


def _text(card: dict[str, Any]) -> str:
    return f"{card['header']}\n{card['preview']}"


@pytest.mark.parametrize("command", ["MY_TOKEN=$(touch /tmp/x)", KEY_BLOCK, LONG, f"ls\n{LONG}"])
def test_a_command_is_there_to_the_last_character(chat: Any, command: str) -> None:
    text = _text(_card(chat, "bash", command=command))
    assert all(line in text for line in command.split("\n")) and "REDACTED" not in text


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("bash", {"command": "true", "stop_on_error": True}),
        ("web_fetch", {"url": "https://a.example/" + "b" * 90, "question": LONG}),
        ("web_search", {"query": LONG, "category": "news"}),
        ("task_agent", {"prompt": LONG}),
        (
            "watch",
            {"action": "create", "command": f"true\n{LONG}", "poll_every": "60s", "max_polls": 7},
        ),
        ("kb", {"action": "experiment", "command": LONG, "hypothesis": "it is so"}),
        ("bind_repo", {"url": "https://a.example/r.git", "base_ref": "topic"}),
        ("setup_env", {"action": "add", "name": "e", "packages": ["one", "two"]}),
        ("write_file", {"path": "/tmp/none/x", "content": f"x\n\n\ty\n{LONG}"}),
    ],
)
def test_every_argument_is_on_the_card(chat: Any, tool: str, args: dict[str, Any]) -> None:
    text = _text(_card(chat, tool, **args))
    for name, value in args.items():
        if name == "action":
            continue
        if value is True:
            assert f"{name}: true" in text
            continue
        for part in value if isinstance(value, list) else str(value).split("\n"):
            assert part in text, name


def test_an_mcp_call_is_shown_whole(chat: Any) -> None:
    client = MagicMock()
    client.is_mcp_tool.return_value = True
    chat._mcp_client = client
    nested = {"rows": [{"sql": f"select 1;\n{LONG}"}], "dry_run": False, "n": 0}
    text = _text(_card(chat, "mcp__db__run", **nested))
    assert LONG in text and "rows 1 sql:" in text
    assert "dry_run: false" in text and "n: 0" in text


def test_a_tool_that_forgets_an_argument_still_shows_it(chat: Any, monkeypatch: Any) -> None:
    item = {"func_name": "recall", "header": "h", "preview": "", "needs_approval": True}
    monkeypatch.setattr(chat, "_prepare_recall", lambda _id, _args: dict(item))
    assert "other: thing" in _card(chat, "recall", other="thing")["preview"]


@pytest.mark.parametrize("command", [HIDDEN, f"true\n{HIDDEN}"])
def test_hidden_characters_are_spelled_out(chat: Any, command: str) -> None:
    from pebble.core.session import DIM, RESET

    text = _text(_card(chat, "bash", command=command))
    for colour in filter(None, (DIM, RESET)):
        text = text.replace(colour, "")
    assert r"ok \u202e\u200b\x1b[2m # \x1b[31mrm" in text
    assert approval_text.shown(text) == text


def test_hidden_characters_in_other_cards(chat: Any, tmp_path: Any) -> None:
    path = tmp_path / "f"
    path.write_text("old")
    chat._read_files = {str(path)}
    chat._current_read_files.add(str(path.resolve()))
    edit = _card(chat, "edit_file", path=str(path), old_string="old", new_string=HIDDEN)
    fetch = _card(chat, "web_fetch", url="https://a.example/", question=HIDDEN)
    assert (
        r"\u202e"
        in _card(chat, "web_fetch", url="https://a.example/\u202e", question="q")["header"]
    )
    for card in (edit, fetch):
        assert r"ok \u202e\u200b\x1b[2m # \x1b[31mrm" in card["preview"]


def test_a_call_that_does_not_wait_keeps_its_short_card(chat: Any) -> None:
    call = {"id": "c", "function": {"name": "recall", "arguments": '{"query": "q", "limit": 3}'}}
    assert chat._prepare_guarded(call)["preview"] == ""


def test_what_runs_is_not_changed(chat: Any) -> None:
    call = {"id": "c", "function": {"name": "bash", "arguments": json.dumps({"command": HIDDEN})}}
    assert chat._prepare_guarded(call)["command"] == HIDDEN


@pytest.mark.parametrize("command", ["MY_TOKEN=$(touch /tmp/x)", KEY_BLOCK])
def test_discord_shows_the_command(chat: Any, command: str) -> None:
    message = format_approval_request([_card(chat, "bash", command=command)])
    assert all(line in message for line in command.split("\n")) and "\x1b" not in message


def test_discord_says_when_it_cannot_show_all(chat: Any) -> None:
    message = format_approval_request([_card(chat, "bash", command=LONG)])
    assert TOO_LONG_TO_SHOW in message and len(message) < 4096


def test_discord_mark_up_hides_nothing() -> None:
    item = {"func_name": "bash", "header": "echo ||rm||", "preview": "", "needs_approval": True}
    assert "```\necho ||rm||\n```" in format_approval_request([item])


def test_the_command_line_shows_it_too(chat: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from pebble.cli import TerminalUI

    out = io.StringIO()
    monkeypatch.setattr("sys.stdout", out)
    monkeypatch.setattr("builtins.input", lambda _prompt: "n")
    call = {"id": "c", "function": {"name": "bash", "arguments": json.dumps({"command": HIDDEN})}}
    TerminalUI().approve_tools([chat._safe_prepare_tool(call)])
    assert r"\u202e\u200b\x1b[2m" in out.getvalue() and "\u202e" not in out.getvalue()


@pytest.mark.parametrize("command", ["MY_TOKEN=$(touch /tmp/x)", KEY_BLOCK])
def test_the_judge_sees_the_whole_command(
    chat: Any, command: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    judge = _make_judge()
    asked: list[Any] = []
    monkeypatch.setattr(
        judge,
        "evaluate",
        lambda items, *a, **k: asked.extend(items) or [MagicMock() for _ in items],
    )
    monkeypatch.setattr(chat, "_ensure_judge", lambda: judge)
    chat._evaluate_intent(
        [
            chat._safe_prepare_tool(
                {
                    "id": "c",
                    "function": {"name": "bash", "arguments": json.dumps({"command": command})},
                }
            )
        ]
    )
    assert asked[0]["func_args"]["command"] == command
    prompt = str(judge._prepare_context(asked[0], [])[-1])
    assert "REDACTED" not in prompt and prompt.count("touch /tmp/x") == 1
