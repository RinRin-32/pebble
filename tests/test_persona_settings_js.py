"""Settings, Personas: what the pages show and what a change sends, run in node."""

from __future__ import annotations

import shutil
from typing import Any

import pytest

from pebble.core.auth import _permissions_to_scopes
from tests.settings_page import open_page
from tests.test_settings_js import _ROOT

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")

_CODE = _ROOT / "console/static/persona_settings.js"
_PERSONAS = "/v1/api/admin/personas"
_ALL = "read,write,approve,persona.read,persona.create,persona.write"
_TOOLS = {"interactive": ["bash", "memory"], "coordinator": ["memory", "spawn"]}


def _persona(**more: Any) -> dict[str, Any]:
    return {
        "persona_id": "x1",
        "name": "writer",
        "display_name": "Writer",
        "description": "Writes",
        "base_prompt": "You write.",
        "base_prompt_file": None,
        "tool_allowlist": None,
        "mcp_enabled": True,
        "memory_enabled": True,
        "applies_to_kinds": ["interactive"],
        "is_default": False,
        "enabled": True,
    } | more


def _run(
    page: str, steps: str = "", *personas: dict[str, Any], rights: str = _ALL, **more: Any
) -> dict[str, Any]:
    replies = {_PERSONAS: {"personas": [*personas], "tool_inventory": _TOOLS}}
    return open_page(_CODE, page, steps, replies=replies, rights=rights, **more)


def test_the_texts_stop_where_the_server_cuts() -> None:
    steps = """out.most = ["Shown as", "What it is for"].map((label) => visible(root)
        .find((e) => e.tag === "label" && e.kids[0]?.own === label || e.attrs["aria-label"] === label));
        out.most = out.most.map((e) => (e.kids[1] || e).attrs.maxlength);"""
    assert _run("persona-new", steps)["most"] == ["128", "1024"]
    code = (_ROOT / "console/server.py").read_text("utf-8")
    assert '(body.get("display_name") or "").strip()[:128]' in code
    assert '(body.get("description") or "").strip()[:1024]' in code


def _saved(persona: dict[str, Any], steps: str) -> dict[str, Any]:
    run = _run("persona-x1", steps + 'await press("Save");', persona)
    ((method, url, body),) = run["sent"]
    assert (method, url) == ("PATCH", _PERSONAS + "/x1") and run["opened"] == ["personas"]
    return body  # type: ignore[no-any-return]


@pytest.mark.parametrize(
    ("more", "words"),
    [
        ({}, "Writer|Chats and sub-agents · Writes"),
        ({"display_name": "", "enabled": False}, "writer|Archived"),
        ({"is_default": True}, "Used when nobody chose one"),
        ({"base_prompt_file": "w.md", "base_prompt": None}, "built in · Writes"),
        ({"base_prompt_file": "w.md"}, "built in, with your text"),
        ({"tool_allowlist": ["bash"]}, "1 tool · "),
        ({"tool_allowlist": ["bash", "tool_search"]}, "2 tools, and can find more"),
        ({"tool_allowlist": []}, "no tools"),
        ({"mcp_enabled": False, "memory_enabled": False}, "no MCP servers · no memory"),
        ({"applies_to_kinds": ["interactive", "coordinator"]}, "Both"),
    ],
)
def test_the_list_says_what_is_special(more: dict[str, Any], words: str) -> None:
    assert words in _run("personas", "", _persona(**more))["text"]


def test_a_new_one_needs_a_name_and_a_text() -> None:
    run = _run("persona-new", 'await set("Name", "My One"); await press("Add");')
    assert "The name begins with a small letter" in run["text"] and run["sent"] == []
    run = _run("persona-new", 'await set("Name", "one"); await press("Add");')
    assert "It needs a text" in run["text"] and run["sent"] == []
    steps = 'await set("Name", "one"); await set("Text", "Hi"); await press("Add");'
    assert _run("persona-new", steps)["sent"] == [
        [
            "POST",
            _PERSONAS,
            {
                "name": "one",
                "display_name": "",
                "description": "",
                "base_prompt": "Hi",
                "tool_allowlist": None,
                "mcp_enabled": True,
                "memory_enabled": True,
                "applies_to_kinds": ["interactive"],
            },
        ]
    ]
    assert "Add a persona" not in _run("personas", "", rights="approve,persona.read")["text"]


@pytest.mark.parametrize(
    "more",
    [
        {},
        {"tool_allowlist": []},
        {"tool_allowlist": ["x__y", "memory"], "applies_to_kinds": ["interactive", "coordinator"]},
        {"base_prompt_file": "w.md", "base_prompt": None, "display_name": None},
    ],
)
def test_saving_without_a_change_sends_nothing(more: dict[str, Any]) -> None:
    run = _run("persona-x1", 'await press("Save");', _persona(**more))
    assert run["sent"] == [] and run["opened"] == ["personas"]


def test_only_what_changed_is_sent() -> None:
    assert _saved(_persona(), 'await set("Shown as", "Author");') == {"display_name": "Author"}
    assert _saved(_persona(), 'await tick("Memory");') == {"memory_enabled": False}
    assert _saved(_persona(), 'await set("For", "coordinator");') == {
        "applies_to_kinds": ["coordinator"]
    }


def test_a_text_the_server_would_cut_is_refused() -> None:
    steps = 'await set("Text", "a".repeat(%d)); await press("Save");'
    run = _run("persona-x1", steps % 32769, _persona())
    assert "The text is too long, at most 32,768 letters" in run["text"] and run["sent"] == []
    assert len(_run("persona-x1", steps % 32768, _persona())["sent"]) == 1


def test_tools_can_be_all_none_or_some() -> None:
    assert _saved(_persona(), 'await set("Tools", "none");') == {"tool_allowlist": []}
    some = _persona(tool_allowlist=["bash", "x__y"])
    run = _run("persona-x1", 'await set("Tools", "list"); await press("Save");', _persona())
    assert "Choose at least one tool, or None" in run["text"] and run["sent"] == []
    assert _saved(some, 'await set("Tools", "all");') == {"tool_allowlist": None}
    assert _saved(some, 'await tick("memory");') == {"tool_allowlist": ["bash", "memory", "x__y"]}
    assert "bash" not in _run("persona-x1", "", _persona())["text"].split("|")
    assert "bash" in _run("persona-x1", "", some)["text"].split("|")


def test_another_kind_keeps_the_chosen_tools() -> None:
    some = _persona(tool_allowlist=["bash", "memory"])
    body = _saved(some, 'await set("For", "coordinator");')
    assert body == {"applies_to_kinds": ["coordinator"]}  # the names are the same
    # What was ticked just before counts too.
    body = _saved(some, 'await tick("memory"); await set("For", "coordinator");')
    assert body["tool_allowlist"] == ["bash"]
    run = _run("persona-x1", 'await set("For", "coordinator");', some)
    assert "spawn" in run["text"].split("|") and "bash" not in run["text"].split("|")


def test_the_text_of_a_built_in_one_can_be_cleared_and_no_other() -> None:
    steps = 'await set("Text", " ");'
    assert _saved(_persona(base_prompt_file="w.md"), steps) == {"base_prompt": None}
    run = _run("persona-x1", steps + 'await press("Save");', _persona())
    assert "It needs a text" in run["text"] and run["sent"] == []


@pytest.mark.parametrize(
    ("more", "offered"),
    [
        ({}, {"Use it", "Archive"}),
        ({"base_prompt_file": "w.md"}, {"Use it"}),
        ({"is_default": True}, set()),
        ({"enabled": False}, {"Bring it back"}),
        ({"applies_to_kinds": ["interactive", "coordinator"]}, {"Archive"}),
    ],
)
def test_what_the_server_refuses_is_not_offered(more: dict[str, Any], offered: set[str]) -> None:
    steps = """out.buttons = visible(root).filter((e) => e.tag === "button").map((e) => e.own);
               out.kind = named("For").disabled; out.name = named("Name").disabled;"""
    run = _run("persona-x1", steps, _persona(**more))
    assert set(run["buttons"]) & {"Use it", "Archive", "Bring it back"} == offered
    assert run["kind"] == bool(more.get("is_default")) and run["name"] is True


@pytest.mark.parametrize(
    ("press", "more", "body"),
    [
        ("Use it", {}, {"is_default": True}),
        ("Archive", {}, {"enabled": False}),
        ("Bring it back", {"enabled": False}, {"enabled": True}),
    ],
)
def test_use_and_archive(press: str, more: dict[str, Any], body: dict[str, Any]) -> None:
    run = _run("persona-x1", f'await press("{press}");', _persona(**more))
    assert run["sent"] == [["PATCH", _PERSONAS + "/x1", body]] and run["opened"] == ["personas"]
    run = _run("persona-x1", f'await press("{press}");', _persona(**more), refuse="PATCH")
    assert run["said"] == ["No, not this"] and run["opened"] == []


def test_who_may_only_look_can_read_but_not_change() -> None:
    steps = """out.off = ["Shown as", "What it is for", "For", "Text", "Tools", "Other tools"]
                 .every((l) => named(l).disabled);"""
    some = _persona(tool_allowlist=["bash"])
    run = _run("persona-x1", steps, some, rights="approve,persona.read")
    assert run["off"] is True
    assert not {"Save", "Use it", "Archive"} & set(run["text"].split("|"))


def test_the_page_says_that_the_tools_are_no_lock() -> None:
    assert "This guides the agent and is no lock" in _run("persona-x1", "", _persona())["text"]


@pytest.mark.parametrize(
    ("rights", "offered"),
    [
        ("read,persona.read", False),
        ("read,write,persona.read", False),
        ("approve,persona.read", True),
        ("admin.users,persona.read", True),
        ("approve", False),
    ],
)
def test_personas_are_offered_only_to_whom_the_server_answers(rights: str, offered: bool) -> None:
    """The server's own rule for its admin addresses says who that is."""
    held = set(rights.split(","))
    may = "approve" in _permissions_to_scopes(held) and "persona.read" in held
    assert may is offered
    for page in ("personas", "persona-x1"):
        assert bool(_run(page, "", _persona(), rights=rights)["read"]) is offered
