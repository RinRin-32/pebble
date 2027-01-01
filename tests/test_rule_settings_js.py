"""Settings, Tool rules and Prompt rules: what is shown and what a change sends."""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING, Any

import pytest

from pebble.core.storage._sqlite import SQLiteBackend
from tests.settings_page import open_page
from tests.test_settings_js import _ROOT, _node

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")

_CODE = _ROOT / "console/static/rule_settings.js"
_TOOL = "/v1/api/admin/policies"
_PROMPT = "/v1/api/admin/prompt-policies"


def _tool(id_: str, priority: int, **more: Any) -> dict[str, Any]:
    return {
        "policy_id": id_,
        "name": id_.upper(),
        "tool_pattern": "bash*",
        "action": "deny",
        "priority": priority,
        "enabled": True,
    } | more


_TOOLS = [
    _tool("a", 9),
    _tool("b", 5, action="ask", enabled=False),
    _tool("c", 1, action="allow", tool_pattern="*"),
]
_PROMPTS = [
    {"policy_id": "p", "name": "care", "content": "Be careful", "tool_gate": "", "priority": 0}
    | {"enabled": True},
    {"policy_id": "q", "name": "web", "content": "Cite", "tool_gate": "web_search", "priority": 2}
    | {"enabled": True},
]


def _run(page: str, steps: str = "", **more: Any) -> dict[str, Any]:
    replies = {_TOOL: {"policies": _TOOLS}, _PROMPT: {"policies": _PROMPTS}}
    rights = more.pop("rights", "admin.policies,admin.prompt_policies")
    return open_page(
        _CODE, page, steps, replies=more.pop("replies", replies), rights=rights, **more
    )


def test_the_lists_say_in_words_what_a_rule_does() -> None:
    text = _run("policies")["text"]
    for words in ("A|Forbids bash*", "B|Off · Asks as usual before bash*", "C|Allows *"):
        assert words in text
    text = _run("prompt-policies")["text"]
    assert "care|Told to every agent" in text and "Told to agents that have web_search" in text
    nothing = {_TOOL: {"policies": []}, _PROMPT: {"policies": []}}
    assert "There is no rule yet" in _run("policies", replies=nothing)["text"]
    assert "Could not load the rules" in _run("policies", refuse=_TOOL)["text"]


def test_each_list_and_its_pages_need_their_own_right() -> None:
    probe = (
        "out.found = ['policies', 'tool-rule-a', 'prompt-policies', 'prompt-rule-p']"
        ".filter((id) => TS_SETTINGS.find(id));"
    )
    found = _run("policies", probe, rights="admin.policies")["found"]
    assert found == ["policies", "tool-rule-a"]
    found = _run("policies", probe, rights="admin.prompt_policies")["found"]
    assert found == ["prompt-policies", "prompt-rule-p"]


def test_a_new_tool_rule() -> None:
    steps = (
        'await set("Name", " No shell "); await set("Which tools", " bash* ");'
        'await set("What it does", "deny"); await set("Order", "7"); await press("Add");'
    )
    run = _run("tool-rule-new", steps)
    body = {"name": "No shell", "tool_pattern": "bash*", "action": "deny", "priority": 7}
    assert run["sent"] == [["POST", _TOOL, body]] and run["opened"] == ["policies"]
    asks = 'await set("Name", "x"); await set("Which tools", "y"); await press("Add");'
    assert _run("tool-rule-new", asks)["sent"][0][2]["action"] == "ask"
    run = _run("tool-rule-new", steps, refuse="POST")
    assert "No, not this" in run["text"] and run["opened"] == []


def test_changing_a_rule_sends_all_of_it_but_not_the_switch() -> None:
    run = _run("tool-rule-a", 'await set("What it does", "allow"); await press("Save");')
    body = {"name": "A", "tool_pattern": "bash*", "action": "allow", "priority": 9}
    assert run["sent"] == [["PUT", _TOOL + "/a", body]] and run["opened"] == ["policies"]
    assert run["heads"] == [{"label": "A", "lead": "Forbids bash*"}]
    run = _run("prompt-rule-q", 'await set("Only with this tool", " "); await press("Save");')
    body = {"name": "web", "content": "Cite", "tool_gate": "", "priority": 2}
    assert run["sent"] == [["PUT", _PROMPT + "/q", body]]


@pytest.mark.parametrize(
    ("page", "field", "value", "problem"),
    [
        ("tool-rule-a", "Name", " ", "It needs a name"),
        ("tool-rule-a", "Which tools", " ", "Say for which tools"),
        ("tool-rule-a", "Order", "", "The order is a whole number"),
        ("tool-rule-a", "Order", "1.5", "The order is a whole number"),
        ("prompt-rule-p", "What agents are told", " ", "Say what agents are told"),
        ("prompt-rule-p", "Name", "web", "There is a rule with this name already"),
        ("prompt-rule-new", "Name", "web", "There is a rule with this name already"),
    ],
)
def test_what_is_missing_is_said_beside_the_field(
    page: str, field: str, value: str, problem: str
) -> None:
    press = "Add" if page.endswith("new") else "Save"
    steps = f'await set("{field}", "{value}"); await press("{press}");'
    steps += f'out.marked = named("{field}").attrs["aria-invalid"];'
    run = _run(page, steps)
    assert problem in run["text"] and run["marked"] == "true" and run["sent"] == []


def test_tool_rules_may_share_a_name() -> None:
    run = _run("tool-rule-a", 'await set("Name", "B"); await press("Save");')
    assert len(run["sent"]) == 1


@pytest.mark.parametrize(
    ("order", "words"),
    [
        ("10", "Before A (9)."),
        ("5", "After B (5), before C (1)."),
        ("3", "After B (5), before C (1)."),
        ("0", "After C (1)."),
    ],
)
def test_the_order_says_between_which_rules(order: str, words: str) -> None:
    steps = f'const i = named("Order"); i.value = "{order}"; i.on.input();'
    assert words in _run("tool-rule-new", steps)["text"].split("|")


def test_a_rule_is_not_beside_itself_and_prompts_have_no_place() -> None:
    assert "After A (9), before C (1)." in _run("tool-rule-b")["text"]
    assert "web (2)" not in _run("prompt-rule-p")["text"]


@pytest.mark.parametrize("refuse", ["", "PUT"])
def test_the_switch_saves_at_once(refuse: str) -> None:
    steps = """
        const box = root.all().find((e) => e.attrs.role === "switch");
        box.checked = false; box.on.change(); await wait();
        out.now = [box.checked, box.disabled];
    """
    run = _run("tool-rule-a", steps, refuse=refuse)
    assert run["sent"] == [["PUT", _TOOL + "/a", {"enabled": False}]]
    assert run["now"] == [bool(refuse), False]
    assert run["said"] == ["No, not this" if refuse else "Rule is off"]


def test_deleting_asks_first() -> None:
    run = _run("prompt-rule-p", 'await press("Delete");')
    assert "care" in run["asked"][0]
    assert run["sent"] == [["DELETE", _PROMPT + "/p", None]]
    assert run["opened"] == ["prompt-policies"]
    assert _run("prompt-rule-p", 'await press("Delete");', agree=False)["sent"] == []
    run = _run("prompt-rule-p", 'await press("Delete");', refuse="DELETE")
    assert run["said"] == ["No, not this"] and run["opened"] == []


def test_a_rule_that_is_gone() -> None:
    assert "not there any more" in _run("tool-rule-zz")["text"]
    assert "Could not load this rule" in _run("tool-rule-a", refuse=_TOOL)["text"]


def test_the_words_about_the_place_are_the_servers_order(tmp_path: Path) -> None:
    """Equal numbers are the usual case: each new rule starts with 0."""
    db = SQLiteBackend(str(tmp_path / "rules.db"))
    actions = ("allow", "deny", "ask", "deny", "allow", "ask")
    for i, action in enumerate(actions):
        db.create_tool_policy(f"{9 - i}", f"N{i}", "*", action, priority=i // 5)

    def words(rule: dict[str, Any]) -> str:
        rows = db.list_tool_policies()
        at = [r["policy_id"] for r in rows].index(rule["policy_id"])
        near = [("after", at - 1), ("before", at + 1)]
        said = [
            f"{w} {rows[i]['name']} ({rows[i]['priority']})" for w, i in near if 0 <= i < len(rows)
        ]
        text = ", ".join(said) + "."
        return text[0].upper() + text[1:]

    for rule in db.list_tool_policies():
        run = _run(
            "tool-rule-" + rule["policy_id"], replies={_TOOL: {"policies": db.list_tool_policies()}}
        )
        assert words(rule) in run["text"].split("|")
    for action in ("allow", "ask", "deny"):
        steps = f'await set("What it does", "{action}");'
        before = {_TOOL: {"policies": db.list_tool_policies()}}
        said = _run("tool-rule-new", steps, replies=before)["text"].split("|")
        # Younger than all others, also when the clock did not move on.
        db.create_tool_policy("zz", "New", "*", action, priority=0)
        assert words({"policy_id": "zz"}) in said, action
        db.delete_tool_policy("zz")
    db.close()


_FLIP = """
    const box = root.all().find((e) => e.attrs.role === "switch");
    box.checked = !box.checked; box.on.change(); await wait(); out.on = box.checked;
"""
_SAVE = 'await set("{}", "{}"); await press("Save");'


@pytest.mark.parametrize(
    ("rule", "steps", "asks"),
    [
        (_tool("x", 5), _FLIP, "no longer forbids bash*"),
        (_tool("x", 5), _SAVE.format("What it does", "allow"), "no longer forbids bash*"),
        (_tool("x", 5), _SAVE.format("What it does", "allow"), "bash* then runs without asking"),
        (_tool("x", 5), _SAVE.format("What it does", "ask"), "no longer forbids bash*"),
        (_tool("x", 5), _SAVE.format("Which tools", "zsh"), "no longer forbids bash*"),
        (_tool("x", 5), _SAVE.format("Order", "4"), "counts later"),
        (_tool("x", 5, action="ask"), _SAVE.format("What it does", "allow"), "runs without asking"),
        (_tool("x", 5, action="allow", enabled=False), _FLIP, "runs without asking"),
        (_tool("x", 5, action="allow"), _SAVE.format("Which tools", "*"), "Every tool"),
        (_tool("x", 5), 'await press("Delete");', "no longer forbids bash*"),
    ],
)
def test_loosening_asks_first(rule: dict[str, Any], steps: str, asks: str) -> None:
    replies = {_TOOL: {"policies": [rule]}}
    run = _run("tool-rule-x", steps, replies=replies, agree=False)
    assert len(run["asked"]) == 1 and asks in run["asked"][0]
    assert run["sent"] == [] and run["opened"] == [] and run["said"] == []
    assert run.get("on", rule["enabled"]) == rule["enabled"]
    assert len(_run("tool-rule-x", steps, replies=replies)["sent"]) == 1


def test_a_new_rule_asks_only_when_it_allows_everything() -> None:
    steps = (
        'await set("Name", "n"); await set("Which tools", "{}");'
        'await set("What it does", "{}"); await press("Add");'
    )
    for pattern, action, asked in (("*", "allow", 1), ("bash", "allow", 0), ("*", "deny", 0)):
        run = _run("tool-rule-new", steps.format(pattern, action), agree=False)
        assert (len(run["asked"]), len(run["sent"])) == (asked, 1 - asked)


@pytest.mark.parametrize(
    ("rule", "steps"),
    [
        (_tool("x", 5), _SAVE.format("Name", "other")),
        (_tool("x", 5), _SAVE.format("Order", "6")),
        (_tool("x", 5, enabled=False), _SAVE.format("What it does", "allow")),
        (_tool("x", 5, enabled=False), _FLIP),
        (_tool("x", 5, action="allow"), _FLIP),
        (_tool("x", 5, action="allow"), _SAVE.format("What it does", "deny")),
        (_tool("x", 5, action="allow"), _SAVE.format("Name", "other")),
    ],
)
def test_what_loosens_nothing_does_not_ask(rule: dict[str, Any], steps: str) -> None:
    run = _run("tool-rule-x", steps, replies={_TOOL: {"policies": [rule]}})
    assert run["asked"] == [] and len(run["sent"]) == 1


def test_the_switch_counts_for_the_form_below_it() -> None:
    steps = _FLIP + _SAVE.format("What it does", "allow")
    run = _run("tool-rule-x", steps, replies={_TOOL: {"policies": [_tool("x", 5)]}})
    assert len(run["asked"]) == 1 and len(run["sent"]) == 2


_ASK, _ALLOW = {"action": "ask"}, {"action": "allow"}
_NEW = 'await set("Name", "n"); await set("Which tools", "{}"); await set("What it does", "{}");'
_NEW += 'await set("Order", "{}"); await press("Add");'


@pytest.mark.parametrize(
    ("other", "rule", "steps", "asks"),
    [
        (_tool("o", 3), None, _NEW.format("bash", "ask", 4), "before “O”, which forbids bash*"),
        (_tool("o", 3), None, _NEW.format("bash", "allow", 4), "before “O”, which forbids"),
        (_tool("o", 3), _tool("x", 1, **_ASK), _SAVE.format("Order", "4"), "before “O”"),
        (_tool("o", 3), _tool("x", 4, **_ASK, enabled=False), _FLIP, "before “O”"),
        (_tool("o", 3, **_ASK), _tool("x", 1, **_ALLOW), _SAVE.format("Order", "4"), "asks as"),
        (_tool("o", 3, **_ALLOW), _tool("x", 4, **_ASK), _FLIP, "“O”, which allows bash*"),
        (_tool("o", 3, **_ALLOW), _tool("x", 4, **_ASK), 'await press("Delete");', "allows bash*"),
        (_tool("o", 3, **_ALLOW), _tool("x", 4, **_ASK), _SAVE.format("Order", "2"), "allows"),
    ],
)
def test_loosening_by_the_order_asks_too(
    other: dict[str, Any], rule: dict[str, Any] | None, steps: str, asks: str
) -> None:
    page = "tool-rule-x" if rule else "tool-rule-new"
    replies = {_TOOL: {"policies": [r for r in (rule, other) if r]}}
    run = _run(page, steps, replies=replies, agree=False)
    assert len(run["asked"]) == 1 and asks in run["asked"][0] and run["sent"] == []


@pytest.mark.parametrize(
    ("pattern", "action", "order"),
    [("bash", "allow", 2), ("read_*", "ask", 4), ("bash", "deny", 4)],
)
def test_a_new_rule_that_overrules_nothing_does_not_ask(
    pattern: str, action: str, order: int
) -> None:
    replies = {_TOOL: {"policies": [_tool("o", 3)]}}
    run = _run("tool-rule-new", _NEW.format(pattern, action, order), replies=replies)
    assert run["asked"] == [] and len(run["sent"]) == 1


def test_no_loosening_goes_unasked() -> None:
    """Many made-up lists and changes: if any tool ends up freer, there is a question."""
    code = _CODE.read_text("utf-8")
    code = code[code.index("  const strict = ") : code.index("  const TOOLS = {")]
    out = _node(
        code
        + """
        let seed = 7;
        const any = (list) => list[(seed = (seed * 48271) % 2147483647) % list.length];
        const patterns = ["*", "bash", "bash*", "b?sh", "[bz]?sh*", "read_*", "*_file", "zash"];
        const tools = ["bash", "bash_output", "zash", "read_file", "write_file", "other"];
        const fits = (p, t) =>
          new RegExp("^" + p.replaceAll("*", ".*").replaceAll("?", ".") + "$").test(t);
        const rule = (id) => ({ policy_id: id, name: id, created: any(["1", "2"]), enabled: any([true, true, false]),
          tool_pattern: any(patterns), action: any(["deny", "ask", "allow"]), priority: any([0, 0, 1, 2]) });
        // Without a rule it asks as usual.
        const answer = (rules, tool) => {
          const first = rules.filter((r) => r && r.enabled && fits(r.tool_pattern, tool))
            .sort((a, b) => (isBefore(a, b) ? -1 : 1))[0];
          return first ? strict(first) : 1;
        };
        const missed = [];
        let freer = 0, quiet = 0;
        for (let i = 0; i < 20000; i++) {
          const others = [rule("b"), rule("c"), rule("d")];
          const was = any([null, 1, 1, 1]) && rule("a");
          const now = was
            ? any([null, { ...was, enabled: !was.enabled }, { ...was, priority: any([0, 1, 2]) },
                { ...was, ...rule("a"), created: was.created }])
            : { ...rule(""), enabled: true };
          const loose = tools.filter((t) => answer([was, ...others], t) < answer([now, ...others], t));
          const asks = loosens(was, now, others);
          // A new rule that allows a tool nobody has a rule for says so itself.
          const own = !was && loose.every((t) => !others.some((o) => o.enabled && fits(o.tool_pattern, t)));
          if (loose.length && !own) freer++;
          if (!asks) quiet++;
          if (loose.length && !own && !asks) missed.push([was, now, others, loose]);
        }
        console.log(JSON.stringify({ missed: missed.slice(0, 2), freer, quiet }));
        """
    )
    assert out["missed"] == [] and out["freer"] > 1000 and out["quiet"] > 1000


@pytest.mark.parametrize(
    ("other", "rule", "steps"),
    [
        # It was before the other one already, and as free.
        (_tool("o", 3), _tool("x", 4, **_ASK), _SAVE.format("Name", "n")),
        (_tool("o", 3, **_ALLOW), _tool("x", 4, **_ASK), _SAVE.format("Name", "n")),
        # Nothing below it allows the same.
        (_tool("o", 3), _tool("x", 4, **_ASK), _FLIP),
        (_tool("o", 3, **_ALLOW, tool_pattern="read_*"), _tool("x", 4, **_ASK), _FLIP),
        # The other one is off.
        (_tool("o", 3, enabled=False), _tool("x", 1, **_ASK), _SAVE.format("Order", "4")),
    ],
)
def test_the_order_asks_only_when_it_matters(
    other: dict[str, Any], rule: dict[str, Any], steps: str
) -> None:
    run = _run("tool-rule-x", steps, replies={_TOOL: {"policies": [rule, other]}})
    assert run["asked"] == [] and len(run["sent"]) == 1
