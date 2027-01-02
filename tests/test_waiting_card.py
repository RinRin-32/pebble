"""A card that waits for a person shows all that will run, on every surface."""

from __future__ import annotations

import io
import json
from typing import Any
from unittest.mock import MagicMock

import pytest

from pebble.channels._formatter import TOO_LONG_TO_SHOW, format_approval_request
from pebble.core import approval_text
from pebble.core.session import _OWN_CARD
from pebble.core.session_ui_base import ApprovalCycle, SessionUIBase
from pebble.core.tools import TOOLS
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


CALLS: list[tuple[str, dict[str, Any]]] = [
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
]


@pytest.mark.parametrize(("tool", "args"), CALLS)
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
    card = _card(chat, "mcp__db__run", **nested)
    text = _text(card)
    assert card["complete"] is True and LONG in text and "rows 1 sql:" in text
    assert "dry_run: false" in text and "n: 0" in text


def _long(name: str) -> str:
    return f"{name} {'x' * 5000} end of {name}\nsecond line of {name}"


# What a tool needs to get as far as a card; every other argument is a long text.
NEEDS: dict[str, dict[str, Any]] = {
    "bind_repo": {"url": "https://a.example/o/" + "r" * 500},
    "diff_file": {"path_b": None},
    "edit_file": {"edits": None, "near_line": None},
    "memory": {"name": "a_name"},
    "notify": {"channel_type": None, "channel_id": None, "message": "m" * 1900 + " the end"},
    "open_preview": {"target": "https://a.example/" + "b" * 500},
    "spawn_batch": {"children": [{"initial_message": _long("child"), "name": _long("kid")}]},
    "skills": {"name": "a skill", "temperature": 1},
    "spawn_workstream": {"persona": "poet", "skill": "rhyme", "name": "kid", "target_node": "n 1"},
    "task_agent": {"persona": "poet", "skill": "rhyme", "model": "big one"},
    "tts": {"text": "t" * 4900 + " the end"},
    "watch": {"poll_every": "60s", "stop_on": "True"},
    "web_fetch": {"url": "https://a.example/" + "b" * 500},
}


def _arguments(tool: str, properties: dict[str, Any], action: str | None) -> dict[str, Any]:
    args: dict[str, Any] = {}
    for name, schema in properties.items():
        kind = schema.get("type")
        if name == "action":
            args[name] = action
        elif name in NEEDS.get(tool, {}):
            args[name] = NEEDS[tool][name]
        elif schema.get("enum"):
            args[name] = schema["enum"][0]
        elif kind == "array":
            args[name] = [f"{name} {i} {'y' * 200}" for i in range(20)]
        elif kind in ("integer", "number"):
            args[name] = 7
        else:
            args[name] = {"boolean": True, "object": {"k": _long(name)}}.get(kind, _long(name))
    return {name: value for name, value in args.items() if value is not None}


def _lines(value: Any) -> list[str]:
    if isinstance(value, dict):
        return [line for v in value.values() for line in _lines(v)]
    if isinstance(value, list):
        return [line for v in value for line in _lines(v)]
    return value.split("\n") if isinstance(value, str) else []


@pytest.fixture
def able(chat: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> Any:
    """A chat that has all tools and rights, where every call asks."""
    skill = {"template_id": "s1", "name": "rhyme", "content": "c", "enabled": True}
    persona = {"name": "poet", "base_prompt": "p"}
    storage = MagicMock()
    storage.get_prompt_template_by_name.return_value = skill
    storage.list_watches_for_ws.return_value = []
    for target in ("pebble.core.session", "pebble.core.storage._registry"):
        monkeypatch.setattr(f"{target}.get_storage", lambda: storage)
    monkeypatch.setattr("pebble.core.session.get_skill_by_name", lambda *_args: skill)
    monkeypatch.setattr(
        "pebble.core.session.resolve_persona_for_kind", lambda *_args: (persona, "")
    )
    monkeypatch.setattr("pebble.core.auth.user_has_permission", lambda *_args: True)
    chat._registry = MagicMock()
    chat.skill = skill
    path = tmp_path / "f"
    path.write_text(_long("old_string"))
    chat._current_read_files.add(str(path.resolve()))
    chat._coord_client = MagicMock()
    chat._mcp_client = MagicMock()
    chat._mcp_client.is_mcp_tool.return_value = False
    monkeypatch.setitem(NEEDS["edit_file"], "path", str(path))
    monkeypatch.setattr("pebble.core.places.carries", lambda *_args: True)
    monkeypatch.setattr(chat, "_may_change_general", lambda: True)
    return chat


@pytest.mark.parametrize("tool", TOOLS, ids=lambda t: t["function"]["name"])
def test_a_card_is_complete_only_if_nothing_was_left_out(able: Any, tool: Any) -> None:
    name, properties = tool["function"]["name"], tool["function"]["parameters"]["properties"]
    marked = []
    for action in properties.get("action", {}).get("enum") or [None]:
        args = _arguments(name, properties, action)
        able.skill["enabled"] = action != "enable"
        item = able._safe_prepare_tool(_call(name, json.dumps(args)))
        [card] = SessionUIBase._serialize_approval_items([item])
        # Nothing is passed over, except where the card makes no promise anyway.
        assert name in _OWN_CARD or not card["error"], (action, card["error"])
        assert ("complete" in card) == (name not in _OWN_CARD and card["needs_approval"])
        if "complete" in card:
            marked.append(action)
            assert card["complete"] is True
            text = _text(card)
            texts = {k: v for k, v in args.items() if not properties[k].get("enum")}
            for line in _lines(texts):
                assert line in text, (action, line[:40])
    assert bool(marked) == (name not in _OWN_CARD)


@pytest.mark.parametrize(
    ("old", "new", "said"),
    [
        ("# check\n", "# check", "the line break at the end is removed"),
        ("# check", "# check\n", "the line break at the end is added"),
        ("# check\n", "", "the line break at the end is removed"),
        ("# check\n", "# look\n", ""),
        ("# check\n\n", "# check\n", "    - \n"),
    ],
)
def test_a_line_break_at_the_end_of_an_edit_is_seen(
    chat: Any, tmp_path: Any, old: str, new: str, said: str
) -> None:
    path = tmp_path / "f"
    path.write_text("# check\n\nrun()\n")
    chat._current_read_files.add(str(path.resolve()))
    path.write_text(f"{old}run()\n")
    from pebble.core.session import GREEN, RED, RESET, YELLOW

    text = _card(chat, "edit_file", path=str(path), old_string=old, new_string=new)["preview"]
    for colour in filter(None, (GREEN, RED, RESET, YELLOW)):
        text = text.replace(colour, "")
    assert said in text and ("line break" in text) == ("line break" in said)


def test_a_file_without_a_line_break_at_the_end_says_so(chat: Any, tmp_path: Any) -> None:
    for content, said in (("a\nb", True), ("a\nb\n", False), ("", False)):
        card = _card(chat, "write_file", path=str(tmp_path / "f"), content=content)
        assert ("no line break at the end" in card["header"]) == said


@pytest.mark.parametrize(("sent", "runs"), [("false", False), ("true", True), (True, True)])
def test_a_coding_agent_goes_on_only_if_the_card_says_so(
    chat: Any, monkeypatch: pytest.MonkeyPatch, sent: Any, runs: bool
) -> None:
    monkeypatch.setattr(chat, "_code_dispatch_denied", lambda: "")
    call = _call("dispatch_agent", json.dumps({"task": "t", "continue_session": sent}))
    item = chat._safe_prepare_tool(call)
    assert item["continue_session"] is runs
    assert f"continue_session: {str(runs).lower()}" in item["preview"]


@pytest.mark.parametrize("tool", sorted(_OWN_CARD))
def test_a_card_of_its_own_makes_no_promise(chat: Any, tool: str, monkeypatch: Any) -> None:
    """Names in them may be shortened. Also if the preparer claims otherwise."""
    item = {"func_name": tool, "header": "h", "needs_approval": True, "complete": True}
    monkeypatch.setattr(chat, f"_prepare_{tool}", lambda _id, _args: dict(item), raising=False)
    monkeypatch.setattr(chat, "_prepare_agenda", lambda *_args: dict(item))
    assert "complete" not in _card(chat, tool)


def test_the_mark_is_there_after_a_reload_and_for_a_child(chat: Any) -> None:
    """Both are made from the card the chat keeps."""
    ui = SessionUIBase("ws-1")
    whole = _card(chat, "bash", command="ls")
    other = {key: value for key, value in whole.items() if key != "complete"}
    for items in ([whole], [other]):
        cycle = ApprovalCycle(items, {"cycle_id": "c", "items": items}, None)
        ui._approval_cycles = {"c": cycle}
        [detail] = ui.serialize_pending_approval_details()
        assert detail["items"][0].get("complete") == items[0].get("complete")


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
    message, whole = format_approval_request([_card(chat, "bash", command=command)])
    assert whole
    assert all(line in message for line in command.split("\n")) and "\x1b" not in message


def test_discord_says_when_it_cannot_show_all(chat: Any) -> None:
    message, whole = format_approval_request([_card(chat, "bash", command=LONG)])
    assert not whole and TOO_LONG_TO_SHOW in message and len(message) < 4096


def test_discord_mark_up_hides_nothing() -> None:
    item = {"func_name": "bash", "header": "echo ||rm||", "preview": "", "needs_approval": True}
    assert "```\necho ||rm||\n```" in format_approval_request([item])[0]


def test_the_command_line_shows_it_too(chat: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from pebble.cli import TerminalUI

    out = io.StringIO()
    monkeypatch.setattr("sys.stdout", out)
    monkeypatch.setattr("builtins.input", lambda _prompt: "n")
    call = {"id": "c", "function": {"name": "bash", "arguments": json.dumps({"command": HIDDEN})}}
    TerminalUI().approve_tools([chat._safe_prepare_tool(call)])
    assert r"\u202e\u200b\x1b[2m" in out.getvalue() and "\u202e" not in out.getvalue()


@pytest.fixture
def asked(chat: Any, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """What the judge is asked about."""
    judge, seen = _make_judge(), []
    monkeypatch.setattr(
        judge, "evaluate", lambda items, *a, **k: seen.extend(items) or [MagicMock() for _ in items]
    )
    monkeypatch.setattr(chat, "_ensure_judge", lambda: judge)
    return seen


def _call(tool: str, args: Any) -> dict[str, Any]:
    return {"id": "c", "function": {"name": tool, "arguments": args}}


@pytest.mark.parametrize("command", ["MY_TOKEN=$(touch /tmp/x)", KEY_BLOCK])
def test_the_judge_sees_the_whole_command(chat: Any, command: str, asked: list[Any]) -> None:
    chat._evaluate_intent(
        [chat._safe_prepare_tool(_call("bash", json.dumps({"command": command})))]
    )
    assert asked[0]["func_args"]["command"] == command
    prompt = str(_make_judge()._prepare_context(asked[0], [])[-1])
    assert "REDACTED" not in prompt and prompt.count("touch /tmp/x") == 1


@pytest.mark.parametrize(("tool", "args"), CALLS)
def test_the_judge_sees_every_argument(
    chat: Any, tool: str, args: dict[str, Any], asked: list[Any]
) -> None:
    chat._evaluate_intent([chat._safe_prepare_tool(_call(tool, json.dumps(args)))])
    view = json.dumps(asked[0]["func_args"])
    for value in args.values():
        assert json.dumps(value).strip('"') in view


@pytest.mark.parametrize("tool", sorted(t["function"]["name"] for t in TOOLS))
def test_no_tool_reaches_the_judge_without_its_call(
    chat: Any, tool: str, asked: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also if its preparer forgets to say anything."""

    def forgetful(*_args: Any, **_kw: Any) -> dict[str, Any]:
        return {"call_id": "c", "func_name": tool, "header": "", "needs_approval": True}

    for name in dir(type(chat)):
        if name.startswith("_prepare_") and name not in ("_prepare_tool", "_prepare_guarded"):
            monkeypatch.setattr(chat, name, forgetful)
    # Both ways to prepare a call.
    for prepare in (chat._prepare_guarded, chat._safe_prepare_tool):
        chat._evaluate_intent([prepare(_call(tool, '{"other": "thing"}'))])
    if tool == "edit_file":  # its own view is never empty
        return
    assert [item["func_args"].get("other") for item in asked] == ["thing", "thing"]


def test_a_changed_skill_and_each_child_are_seen_whole(chat: Any, asked: list[Any]) -> None:
    child = {"idx": 0, "name": "kid", "model": "big", "initial_message": "go"}
    chat._evaluate_intent(
        [
            {
                "func_name": "skills",
                "needs_approval": True,
                "action": "update",
                "updates": {"description": "new"},
                "_call_args": {"action": "update", "description": "new"},
            },
            {"func_name": "spawn_batch", "needs_approval": True, "children": [child]},
        ]
    )
    assert asked[0]["func_args"]["description"] == "new"
    [seen] = asked[1]["func_args"]["children"]
    assert (seen["name"], seen["model"]) == ("kid", "big")


def test_a_call_that_cannot_be_read_has_no_view(chat: Any, asked: list[Any]) -> None:
    chat._evaluate_intent([{"func_name": "kb", "needs_approval": True}])
    assert "func_args" not in asked[0]
