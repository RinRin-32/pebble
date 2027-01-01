"""Settings, Skills: what the pages show and what a change sends, run in node."""

from __future__ import annotations

import json
import shutil
from typing import Any

import pytest

from pebble.core.skill_field_validation import SKILL_RUNTIME_CONFIG_FIELDS
from tests.settings_page import open_page
from tests.test_settings_js import _ROOT

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")

_CODE = _ROOT / "console/static/skill_settings.js"
_SKILLS = "/v1/api/admin/skills"


def _skill(name: str = "review", **more: Any) -> dict[str, Any]:
    """As the server answers: some lists are lists, some are JSON in a string."""
    return {
        "template_id": name + "1",
        "name": name,
        "description": "Reviews code",
        "content": "Look at {{model}}",
        "category": "general",
        "tags": ["a", "b"],
        "activation": "named",
        "is_default": False,
        "origin": "manual",
        "readonly": False,
        "enabled": True,
        "risk_level": "safe",
        "scan_report": "{}",
        "allowed_tools": '["bash"]',
        "arguments": '["issue"]',
        "paths": "[]",
        "notify_on_complete": "[]",
        "version": "1.0.0",
        "token_budget": 0,
        "model": "",
        "reasoning_effort": "",
    } | more


def _installed(**more: Any) -> dict[str, Any]:
    return _skill(origin="source", readonly=True, source_url="https://github.com/x/y") | more


def _run(
    page: str,
    steps: str = "",
    *skills: dict[str, Any],
    replies: dict[str, Any] | None = None,
    files: tuple[dict[str, Any], ...] = (),
    rights: str = "admin.skills",
    **more: Any,
) -> dict[str, Any]:
    answers: dict[str, Any] = {
        _SKILLS: {"skills": [*skills]},
        "/v1/api/models?all=true": {
            "models": [{"alias": "big", "effort_ladder": [{"value": "low"}]}]
        },
    }
    for s in skills:
        answers[f"{_SKILLS}/{s['template_id']}"] = s
        answers[f"{_SKILLS}/{s['template_id']}/resources"] = {"resources": [*files]}
    return open_page(_CODE, page, steps, replies=answers | (replies or {}), rights=rights, **more)


def _saved(skill: dict[str, Any], steps: str = "") -> dict[str, Any]:
    run = _run("skill-review1", steps + 'await press("Save");', skill)
    ((method, url, body),) = run["sent"]
    assert (method, url) == ("PUT", _SKILLS + "/review1") and run["opened"] == ["skills"]
    return body  # type: ignore[no-any-return]


# ----- the list -----


@pytest.mark.parametrize(
    ("skill", "words"),
    [
        (_skill(enabled=False), "Switched off"),
        (_skill(risk_level="high"), "High risk"),
        (_skill(risk_level=""), "Not checked"),
        (_skill(is_default=True), "In every new chat"),
        (_skill(activation="default"), "In every new chat"),
        (_skill(activation="search"), "Found by agents"),
        (_skill(origin="mcp", mcp_server="files"), "From the MCP server files"),
        (_installed(), "Installed · Reviews code"),
        (_installed(readonly=False), "Installed, now your own"),
        (_skill(resource_count=1), "1 file · Reviews code"),
        (_skill(category="support"), "support · Reviews code"),
    ],
)
def test_the_list_says_what_is_special(skill: dict[str, Any], words: str) -> None:
    assert words in _run("skills", "", skill)["text"]


def test_a_harmless_skill_has_no_word_about_risk() -> None:
    assert "risk" not in _run("skills", "", _skill(), _skill("b", risk_level="low"))["text"]


def test_a_long_list_can_be_searched() -> None:
    many = [_skill(f"skill{i}") for i in range(9)]
    steps = 'const i = named("Search skills"); i.value = "SKILL3"; i.on.input();'
    text = _run("skills", steps, *many)["text"]
    assert "skill3" in text and "skill4" not in text


@pytest.mark.parametrize("page", ["skills", "skill-new", "skill-find", "skill-review1"])
def test_without_the_right_there_is_nothing(page: str) -> None:
    run = _run(page, "", _skill(), rights="admin.mcp")
    assert run["read"] == [] and run["text"] == ""


# ----- the form -----


def test_a_kind_the_page_does_not_know_keeps_its_name() -> None:
    skill = _skill(category="own kind")
    run = _run(f"skill-{skill['template_id']}", "", skill)
    assert "own kind" in run["text"] and "own kind (not available" not in run["text"]


def test_saving_without_a_change_keeps_everything() -> None:
    skill = _skill(
        temperature=0,
        max_tokens=900,
        token_budget=5000,
        agent_max_turns=4,
        model="gone",
        reasoning_effort="minimal",
        category="own kind",
        license="MIT",
        notify_on_complete='[{"channel_type":"slack","channel_id":"C1"}]',
    )
    body = _saved(skill)
    lists = {"tags", "arguments", "paths", "allowed_tools", "notify_on_complete"}
    for key, value in body.items():
        if key in lists:
            stored = skill[key]
            assert json.loads(value) == (stored if isinstance(stored, list) else json.loads(stored))
        elif key == "variables":
            assert json.loads(value) == ["model"]
        elif key in skill:
            assert value == skill[key], key
    assert {"temperature", "model", "reasoning_effort", "category"} <= set(body)


def test_of_an_installed_skill_only_how_it_runs_is_sent() -> None:
    body = _saved(_installed(), 'await tick("Switched on"); await set("Model", "big");')
    assert set(body) <= SKILL_RUNTIME_CONFIG_FIELDS
    assert body["enabled"] is False and body["model"] == "big"


def test_an_installed_skill_can_be_read_but_not_written() -> None:
    steps = 'out.locked = named("Text").readOnly; out.name = Boolean(named("Name"));'
    steps += (
        'out.deletes = root.all().filter((e) => e.own === "Delete" && e.tag === "button").length;'
    )
    run = _run("skill-review1", steps, _installed(), files=({"path": "scripts/a", "size": 2048},))
    assert run["locked"] is True and run["name"] is False
    assert "2.0 KB" in run["text"] and "Add a file" not in run["text"]
    assert run["deletes"] == 1  # the skill itself, not its file


def test_making_it_your_own_asks_and_unlocks() -> None:
    steps = 'await press("Change it");'
    assert _run("skill-review1", steps, _installed(), agree=False)["sent"] == []
    run = _run("skill-review1", steps, _installed())
    assert run["sent"] == [["POST", _SKILLS + "/review1/unlock", None]]
    assert "no longer gets updates" in run["asked"][0]
    assert "Change it" not in _run("skill-review1", "", _installed(readonly=False))["text"]


def test_making_it_your_own_does_not_drop_what_was_typed() -> None:
    change = 'await press("Change it");'
    for typed in (
        'await set("Longest answer", "99");',
        'await set("Whom to tell when it is done", "[");',
    ):
        run = _run("skill-review1", typed + change, _installed())
        assert run["sent"] == [] and run["asked"] == []
        assert run["said"] == ["Save what you changed below first"]
    undone = 'await set("Longest answer", "99"); await set("Longest answer", "");'
    assert len(_run("skill-review1", undone + change, _installed())["sent"]) == 1


def test_in_every_chat_is_one_choice_and_leaves_with_it() -> None:
    skill = _skill(activation="default", is_default=True)
    assert "In every new chat too" not in _run("skill-review1", "", skill)["text"]
    assert _saved(skill)["is_default"] is True
    body = _saved(skill, 'await set("When it is used", "named");')
    assert (body["activation"], body["is_default"]) == ("named", False)
    body = _saved(_skill(), 'await tick("In every new chat too");')
    assert (body["activation"], body["is_default"]) == ("named", True)


def test_tools_without_asking_step_back_when_all_may() -> None:
    run = _run("skill-review1", "", _skill(auto_approve=True))
    assert "Tools that may run without asking" not in run["text"]
    assert "allowed_tools" not in _saved(_skill(auto_approve=True))


def test_lists_are_only_sent_when_somebody_changed_them() -> None:
    """A pattern or a tool may have a comma in it, and a save must not split it."""
    lists = {
        "paths": json.dumps(["src/**/*.{ts,tsx}"]),
        "allowed_tools": json.dumps(["Bash(git add:*, git commit:*)", "bash"]),
        "tags": ["a, b", "c"],
    }
    assert not {*lists, "arguments"} & set(_saved(_skill(**lists)))
    more = """for (const l of ["Only for these files", "Tools that may run without asking"])
                await set(l, named(l).value + "\\nsecond, one \\n");"""
    body = _saved(_skill(**lists), more)
    assert json.loads(body["paths"]) == ["src/**/*.{ts,tsx}", "second, one"]
    assert json.loads(body["allowed_tools"]) == [
        "Bash(git add:*, git commit:*)",
        "bash",
        "second, one",
    ]
    assert json.loads(_saved(_skill(), 'await set("Tags", "x, y,");')["tags"]) == ["x", "y"]
    assert json.loads(_saved(_skill(), 'await set("Tags", "");')["tags"]) == []


def test_a_text_the_server_would_cut_is_refused() -> None:
    steps = 'await set("Text", " " + "%s".repeat(%d)); await press("Save");'
    # Letters count as the server counts them, also those that are two for JavaScript.
    run = _run("skill-review1", steps % ("\U0001f600", 32769), _skill())
    assert "The text is too long: 32,769 letters, at most 32,768" in run["text"]
    assert run["sent"] == []
    assert len(_run("skill-review1", steps % ("a", 32768), _skill())["sent"]) == 1


@pytest.mark.parametrize(
    ("steps", "problem"),
    [
        ('await set("Name", "");', "A name is needed"),
        ('await set("What it is for", " ");', "what it is for"),
        ('await set("Text", " ");', "has no text yet"),
        ('await set("Whom to tell when it is done", "{}");', "not a JSON list"),
        ('await set("Whom to tell when it is done", "[");', "not a JSON list"),
    ],
)
def test_what_is_missing_is_said_before_anything_is_sent(steps: str, problem: str) -> None:
    run = _run("skill-review1", steps + 'await press("Save");', _skill())
    assert problem in run["text"] and run["sent"] == [] and run["opened"] == []


def test_a_new_skill_opens_so_that_files_can_be_added() -> None:
    steps = (
        'await set("Name", "x"); await set("What it is for", "y");'
        'await set("Text", "{{a}} {{b}} {{a}}"); await press("Add");'
    )
    run = _run("skill-new", steps, replies={_SKILLS: {"template_id": "n1"}})
    ((method, url, body),) = run["sent"]
    assert (method, url) == ("POST", _SKILLS) and run["opened"] == ["skill-n1"]
    assert json.loads(body["variables"]) == ["a", "b"]
    assert "version" not in body  # the server has a first one
    run = _run("skill-new", steps, refuse="POST")
    assert "No, not this" in run["text"] and run["opened"] == []


# ----- a pasted SKILL.md -----

_PASTE = """
    const paste = async (text) => {
      const i = named("Text");
      let stopped = false;
      i.on.paste({ clipboardData: { getData: () => text },
        preventDefault: () => (stopped = true) });
      await wait();
      return stopped;
    };
"""


def test_a_pasted_skill_md_fills_in_what_is_still_empty() -> None:
    read = {
        "name": "theirs",
        "description": "For x",
        "content": "Body",
        "tags": ["t"],
        "license": "MIT",
        "allowed_tools": ["bash", "Bash(a, b)"],
        "arguments": ["issue"],
        "user_invocable": False,
    }
    steps = (
        _PASTE
        + 'await set("Name", "mine"); out.stopped = await paste("---\\nname: theirs\\n---\\nBody");'
        + 'await press("Add");'
    )
    run = _run("skill-new", steps, replies={_SKILLS + "/parse": read})
    assert run["stopped"] is True
    body = run["sent"][1][2]
    assert (body["name"], body["description"], body["content"]) == ("mine", "For x", "Body")
    assert body["license"] == "MIT" and body["hidden_from_menu"] is True
    assert json.loads(body["allowed_tools"]) == ["bash", "Bash(a, b)"]


def test_the_last_paste_counts() -> None:
    """The answer to the first one comes last here, and changes nothing any more."""
    steps = (
        _PASTE
        + """
        const answers = [];
        const server = globalThis.authFetch;
        globalThis.authFetch = (url, o) => url.endsWith("/parse")
          ? new Promise((done) => answers.push((read) => done({ ok: true, json: async () => read })))
          : server(url, o);
        await paste("---\\nname: first\\n---"); await paste("---\\nname: second\\n---");
        answers[1]({ name: "second", content: "Second" }); await wait();
        answers[0]({ name: "first", content: "First", license: "MIT" }); await wait();
        out.now = ["Name", "Text", "License"].map((l) => named(l).value);
        """
    )
    run = _run("skill-new", steps)
    assert run["now"] == ["second", "Second", ""]
    assert run["said"] == ["Filled in from the SKILL.md"]


def test_other_text_is_pasted_as_always_and_a_bad_one_stays() -> None:
    run = _run("skill-new", _PASTE + 'out.stopped = await paste("just text");')
    assert run["stopped"] is False and run["sent"] == []
    steps = (
        _PASTE + 'await paste("---\\nx"); out.now = [named("Text").value, named("Text").readOnly];'
    )
    run = _run("skill-new", steps, refuse="parse")
    assert run["now"] == ["---\nx", False]
    assert "Could not read the SKILL.md: No, not this" in run["said"]


# ----- the check, files, delete -----


def test_the_check_says_what_it_found() -> None:
    found = {
        "details": {
            "supply_chain": {"score": 2.5, "flags": ["pipe_to_shell", "unknown_tool(read_file)"]},
            "content": {},
        }
    }
    skill = _skill(risk_level="medium", scan_report=json.dumps(found))
    replies = {_SKILLS + "/review1/rescan": {"risk_level": "high"}}
    run = _run("skill-review1", 'await press("Check again");', skill, replies=replies)
    assert "High risk" in run["text"]
    assert "What it downloads|2.5 of 4, pipe to shell, unknown tool(read_file)" in run["text"]
    assert "Ways to misuse it" not in run["text"]
    assert run["sent"] == [["POST", _SKILLS + "/review1/rescan", None]]


def test_checking_again_keeps_what_somebody_typed() -> None:
    rescan = _SKILLS + "/review1/rescan"
    steps = """await set("Text", "Typed"); await press("Check again");
               out.typed = named("Text").value;"""
    found = {"risk_level": "critical", "scan_report": "{}"}
    run = _run("skill-review1", steps, _skill(), replies={rescan: found})
    assert run["typed"] == "Typed" and run["said"] == ["Very high risk"]
    assert "Very high risk|The saved text was checked" in run["text"]
    assert run["read"].count(_SKILLS + "/review1") == 1
    run = _run("skill-review1", steps + 'await press("Check again");', _skill(), refuse="rescan")
    assert run["said"] == ["No, not this"] * 2 and "No risk found" in run["text"]


def test_a_broken_report_does_not_break_the_page() -> None:
    assert "Save" in _run("skill-review1", "", _skill(scan_report="{"))["text"]


def test_a_file_is_added_only_where_files_may_be() -> None:
    fill = 'await set("Path", "%s"); await set("Content", "echo"); await press("Add the file");'
    run = _run("skill-review1", fill % "setup.sh", _skill())
    assert "The path begins with scripts/" in run["text"] and run["sent"] == []
    run = _run("skill-review1", fill % "scripts/a b.sh", _skill())
    ((_, url, body),) = run["sent"]
    assert url == _SKILLS + "/review1/resources"
    assert body == {"path": "scripts/a b.sh", "content": "echo", "content_type": "text/plain"}


def test_deleting_asks_first() -> None:
    file = {"path": "scripts/a b.sh", "size": 5}
    for button in ("Delete", "Delete: scripts/a b.sh"):
        steps = f'await press("{button}");'
        assert _run("skill-review1", steps, _skill(), files=(file,), agree=False)["sent"] == []
    run = _run("skill-review1", steps, _skill(), files=(file,))
    assert run["sent"] == [["DELETE", _SKILLS + "/review1/resources/scripts/a%20b.sh", None]]


# ----- finding one -----


def _find(steps: str, **replies: Any) -> dict[str, Any]:
    found = [
        {"id": "s/1", "name": "Tidy", "source": "skills.sh", "source_url": "javascript:x"},
        {"id": "g", "name": "Hub", "source": "github", "source_url": "https://github.com/a/b"},
        {"id": "i", "name": "Here", "installed": True, "template_id": "h1", "risk_level": "low"},
    ]
    answers = {_SKILLS + "/discover?limit=20&q=code": {"skills": found}} | replies
    go = 'await set("Search the public list", "code"); await press("Search");'
    return _run("skill-find", go + steps, replies=answers)


_ADDED = {_SKILLS + "/install": {"installed": [_skill("new", risk_level="high")]}}


def test_the_public_list_warns_and_adds_from_the_right_place() -> None:
    run = _find('await press("Add: Tidy");', **_ADDED)
    assert "nobody of pebble has checked them" in run["text"]
    assert run["sent"][0][2] == {"source": "skills.sh", "skill_id": "s/1"}
    assert run["said"] == ["new is added: High risk"] and run["opened"] == ["skill-new1"]
    run = _find('await press("Add: Hub");', **_ADDED)
    assert run["sent"][0][2] == {"source": "github", "url": "https://github.com/a/b"}


def test_only_web_addresses_become_links() -> None:
    steps = 'out.links = root.all().filter((e) => e.tag === "a").map((e) => e.href);'
    assert _find(steps)["links"] == ["https://github.com/a/b"]


def test_one_that_is_there_already_can_be_opened() -> None:
    assert _find('await press("Open: Here");')["opened"] == ["skill-h1"]


def test_a_repository_with_many_skills_says_what_was_left_out() -> None:
    two = {"installed": [_skill("a"), _skill("b")], "skipped": [{"name": "c"}]}
    steps = 'await set("Address", "https://github.com/a/b"); await press("Add");'
    run = _run("skill-find", steps, replies={_SKILLS + "/install": two})
    assert run["said"] == ["2 skills are added. c left out, there already"]
    assert run["opened"] == ["skills"]


def test_another_address_than_github_is_refused() -> None:
    steps = 'await set("Address", "https://example.com/a"); await press("Add");'
    run = _run("skill-find", steps)
    assert run["sent"] == [] and "no address on GitHub" in run["text"]
