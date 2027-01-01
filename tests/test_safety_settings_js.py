"""Settings, Safety check: its settings, the rules for steps and the patterns for
results, run in node with what the server really sends."""

from __future__ import annotations

import json
import re
import shutil
from typing import Any

import pytest

from pebble.console import server
from pebble.core.judge import _HEURISTIC_RULES
from pebble.core.output_guard import _BUILTIN_OG_PATTERNS
from pebble.core.settings_registry import SETTINGS
from tests.settings_page import open_page
from tests.test_server_settings_js import _setting
from tests.test_settings_js import _ROOT

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")

_CODE = _ROOT / "console/static/safety_settings.js"
_FILES = (_ROOT / "console/static/server_settings.js", _CODE)
_JUDGE = "/v1/api/admin/judge/"
_RULES = _JUDGE + "heuristic-rules"
_PATTERNS = _JUDGE + "output-guard-patterns"
_KEYS = [key for key in SETTINGS if key.startswith("judge.")]


def _rule(name: str = "rm-root", **more: Any) -> dict[str, Any]:
    return {
        "rule_id": "",
        "name": name,
        "risk_level": "critical",
        "confidence": 0.9,
        "recommendation": "deny",
        "tool_pattern": "bash",
        "arg_patterns": json.dumps(["rm /", " x{2}"]),
        "intent_template": "Deletes {arg_snippet}",
        "reasoning_template": "Bad",
        "tier": "critical",
        "priority": 3,
        "builtin": True,
        "enabled": True,
        "source": "builtin",
        "created_by": "",
        "created": "",
        "updated": "",
    } | more


def _pattern(name: str = "keys", **more: Any) -> dict[str, Any]:
    return {
        "pattern_id": "",
        "name": name,
        "category": "credentials",
        "risk_level": "high",
        "pattern": "sk-",
        "pattern_flags": "IGNORECASE,DOTALL",
        "flag_name": "key_leak",
        "annotation": "A key",
        "is_credential": True,
        "redact_label": "api_key",
        "priority": 5,
        "builtin": True,
        "enabled": True,
        "source": "builtin",
        "created_by": "",
        "created": "",
        "updated": "",
    } | more


_SAME = ("name", "risk_level", "confidence", "recommendation", "tool_pattern")
_SAME += ("intent_template", "reasoning_template")
_OWN = {"builtin": False, "source": "db"}


def _run(
    page: str,
    steps: str = "",
    rules: list[dict[str, Any]] | None = None,
    patterns: list[dict[str, Any]] | None = None,
    stored: dict[str, Any] | None = None,
    rights: str = "admin.judge",
    replies: dict[str, Any] | None = None,
    **more: Any,
) -> dict[str, Any]:
    answers = {
        _JUDGE + "settings": {"settings": [_setting(k, (stored or {}).get(k)) for k in _KEYS]},
        _RULES: {"rules": [_rule()] if rules is None else rules},
        _PATTERNS: {"patterns": [_pattern()] if patterns is None else patterns},
    } | (replies or {})
    return open_page(_FILES, page, steps, replies=answers, rights=rights, **more)


# ----- the settings -----


def test_every_setting_has_words_and_a_place() -> None:
    words = set(re.findall(r'^    "(judge\.\w+)": \[', _CODE.read_text("utf-8"), re.M))
    assert words == set(_KEYS)
    run = _run("safety")
    for key in _KEYS:
        assert key not in run["text"].split("|")
    assert run["text"].count("|Seconds to ") == 2


def test_only_who_may_judge_opens_it() -> None:
    assert _run("safety", rights="admin.settings")["read"] == []
    assert _run("safety-steps", rights="admin.settings")["read"] == []


def test_a_setting_is_saved_with_the_right_of_this_page() -> None:
    name = "Seconds to judge a step"
    steps = f"await set('{name}', '30'); await press('Save: {name}');"
    run = _run("safety", steps, replies={_JUDGE + "settings/judge.timeout": {"value": 30}})
    assert run["sent"] == [["PUT", _JUDGE + "settings/judge.timeout", {"value": 30}]]


_DANGER = [
    ("judge.enabled", "Judge steps before they run", False, "how risky"),
    ("judge.smart_approvals", "Let harmless steps run without asking", True, "without a person"),
    ("judge.output_guard", "Check what a tool brings back", False, "without a warning"),
    ("judge.redact_secrets", "Black out passwords and keys", False, "as they are"),
    ("judge.read_only_tools", "The model that judges may only read", False, "change files"),
]


@pytest.mark.parametrize(("key", "name", "bad", "word"), _DANGER)
def test_taking_a_protection_away_is_explained_and_asked_about(
    key: str, name: str, bad: bool, word: str
) -> None:
    flip = f"""await tick("{name}");
        root.all().find((e) => e.tag === "label" && e.text().includes("|{name}|"))
          .all().find((e) => e.tag === "input").on.change();
        await press("Save: {name}");"""
    run = _run("safety", flip, stored={key: not bad}, agree=False)
    assert word in run["text"] and word in run["asked"][0] and run["sent"] == []
    run = _run("safety", flip, stored={key: bad})
    assert run["asked"] == [] and len(run["sent"]) == 1


@pytest.mark.parametrize(("value", "asks"), [("0", 1), ("0.79", 1), ("0.8", 0), ("0.9", 0)])
def test_a_model_that_need_not_be_sure_is_asked_about(value: str, asks: int) -> None:
    name = "How sure the model must be"
    red = """const red = () => root.all().filter((e) => e.className?.includes("set-danger")).length;
        out.before = red();"""
    steps = f"{red} await set('{name}', '{value}'); out.after = red(); await press('Save: {name}');"
    stored = {"judge.confidence_threshold": 0.95}
    run = _run("safety", steps, stored=stored, agree=False)
    assert (len(run["asked"]), len(run["sent"])) == (asks, 1 - asks)
    assert run["after"] - run["before"] == asks and "need not be sure" in run["text"]


def test_the_models_are_here_only_for_who_cannot_choose_them_under_models() -> None:
    assert "Model that judges steps" in _run("safety")["text"]
    run = _run("safety", rights="admin.judge,admin.models,admin.settings")
    assert "Model that judges steps" not in run["text"]
    assert "chosen under Models" in run["text"]


# ----- the lists -----


def test_the_page_counts_and_leads_to_the_lists() -> None:
    rules = [
        _rule(),
        _rule("b", rule_id="1", source="builtin-overridden"),
        _rule("c", rule_id="2", source="builtin-disabled", enabled=False),
        _rule("d", rule_id="3", **_OWN),
    ]
    steps = (
        'root.all().find((e) => e.text().includes("Rules for steps")&&e.tag==="button").on.click();'
    )
    run = _run("safety", steps, rules=rules)
    assert "4 in all, 1 changed, 1 your own, 1 switched off" in run["text"]
    assert run["opened"] == ["safety-steps"]


def test_the_rules_stay_in_the_order_of_the_server() -> None:
    rules = [_rule("one", tier="low"), _rule("two", priority=1), _rule("three", priority=9)]
    text = _run("safety-steps", rules=rules)["text"].split("|")
    assert [t for t in text if t in {"one", "two", "three"}] == ["one", "two", "three"]


_WRONG = {"text_error": "Only these"}


def test_a_rule_with_a_mistake_is_marked_until_its_text_is_saved() -> None:
    rules = [_rule("old", rule_id="9", **_OWN, **_WRONG), _rule("fine", text_error="")]
    assert "1 with a mistake" in _run("safety", rules=rules)["text"]
    assert _run("safety-steps", rules=rules)["text"].count("has a mistake") == 1
    assert "mistake" not in _run("safety-steps-fine", rules=rules)["text"]
    steps = """out.before = visible(root).map((e) => e.own).join("|");
        await tick("Switched on"); root.all().find((e) => e.type === "checkbox").on.change(); await wait();
        out.off = visible(root).map((e) => e.own).join("|");
        await set("What the step does", "Runs"); await press("Save");"""
    run = _run("safety-steps-old", steps, rules, replies={_RULES + "/9": {"enabled": False}})
    assert "every step it fits fails. Only these" in run["before"]
    assert "would fail" in run["off"] and "mistake" not in run["text"]


@pytest.mark.parametrize("page", ["safety-steps-rm-root", "safety-results-keys"])
def test_switching_off_a_built_in_one_asks_first(page: str) -> None:
    flip = """await tick("Switched on");
        root.all().find((e) => e.type === "checkbox").on.change(); await wait();
        out.on = root.all().find((e) => e.type === "checkbox").checked;"""
    run = _run(page, flip, agree=False)
    assert "Switch off " in run["asked"][0] and run["sent"] == [] and run["on"] is True
    assert len(_run(page, flip)["sent"]) == 1
    off = {"rules": [_rule(enabled=False)], "patterns": [_pattern(enabled=False)]}
    assert _run(page, flip, **off)["asked"] == []
    own = {"rules": [_rule(rule_id="9", **_OWN)], "patterns": [_pattern(pattern_id="9", **_OWN)]}
    assert _run(page, flip, **own)["asked"] == []


def test_the_list_can_be_searched() -> None:
    rules = [_rule("one"), _rule("two", rule_id="1", enabled=False)]
    steps = """const s = named("Search: Rules for steps"); const show = () => visible(root).map((e) => e.own);
        s.value = " Switched OFF"; s.on.input(); out.some = show(); s.value = "zz"; s.on.input(); out.none = show();"""
    run = _run("safety-steps", steps, rules=rules)
    assert "two" in run["some"] and "one" not in run["some"]
    assert "Nothing found" not in run["some"] and "Nothing found" in run["none"]


def test_built_in_ones_all_have_an_address() -> None:
    for one in (*_HEURISTIC_RULES, *_BUILTIN_OG_PATTERNS):
        assert re.fullmatch(r"[\w-]+", one.name)
    assert not server._JUDGE_RULE_NAME_RE.match("_new")


# ----- one rule -----


def test_a_built_in_rule_gets_its_own_row_with_the_first_change_and_keeps_the_rest() -> None:
    row = _rule(rule_id="9", confidence=0.5, source="builtin-overridden")
    steps = 'await set("How sure", "0.5"); await press("Save"); await set("How sure", "0.6"); await press("Save");'
    run = _run("safety-steps-rm-root", steps, replies={_RULES: {"rules": [_rule()], **row}})
    (post, url, body), (put, again, _) = run["sent"]
    assert (post, url, put, again) == ("POST", _RULES, "PUT", _RULES + "/9")
    same = {k: v for k, v in _rule().items() if k not in {"rule_id", "source"}}
    for gone in ("created_by", "created", "updated"):
        del same[gone]
    assert body == same | {"confidence": 0.5, "arg_patterns": ["rm /", " x{2}"]}
    assert "Back to the built-in one" in run["text"]


@pytest.mark.parametrize("before", ["deny", "review"])
def test_calling_a_built_in_rule_harmless_asks_first(before: str) -> None:
    rules = [_rule(recommendation=before)]
    steps = 'await set("Advice", "approve"); await press("Save"); out.now = named("Advice").value;'
    run = _run("safety-steps-rm-root", steps, rules, agree=False)
    assert "no longer warns" in run["asked"][0]
    assert run["sent"] == [] and run["now"] == "approve" and run["said"] == []
    assert len(_run("safety-steps-rm-root", steps, rules)["sent"]) == 1
    own = [_rule(rule_id="9", recommendation=before, **_OWN)]
    assert _run("safety-steps-rm-root", steps, own)["asked"] == []
    fine = [_rule(recommendation="approve")]
    assert _run("safety-steps-rm-root", 'await press("Save");', fine)["asked"] == []


@pytest.mark.parametrize(("secret", "says"), [(True, "no longer blacked out"), (False, "without")])
def test_switching_off_a_pattern_says_what_is_lost(secret: bool, says: str) -> None:
    flip = (
        """await tick("Switched on"); root.all().find((e) => e.type === "checkbox").on.change();"""
    )
    run = _run("safety-results-keys", flip, patterns=[_pattern(is_credential=secret)], agree=False)
    assert says in run["asked"][0] and ("blacked" in run["asked"][0]) is secret


@pytest.mark.parametrize(
    "page", ["steps", "results", "steps-rm-root", "results-keys", "steps-_new"]
)
def test_it_says_when_a_change_counts(page: str) -> None:
    run = _run("safety-" + page, f'out.lead = TS_SETTINGS.find("safety-{page}").lead;')
    assert "after a restart" in run["lead"] + "".join(h["lead"] for h in run["heads"])


def test_switching_off_sends_only_that_and_keeps_what_is_typed() -> None:
    steps = """await set("Tool", "typed"); await tick("Switched on");
        root.all().find((e) => e.type === "checkbox").on.change(); await wait();
        out.tool = named("Tool").value;"""
    rules = [_rule(rule_id="9")]
    run = _run("safety-steps-rm-root", steps, rules, replies={_RULES + "/9": {"enabled": False}})
    assert run["sent"] == [["PUT", _RULES + "/9", {"enabled": False}]]
    assert run["tool"] == "typed" and run["said"] == ["Switched off"]
    run = _run("safety-steps-rm-root", steps)  # still as built in
    assert run["sent"][0][0] == "POST"
    assert run["sent"][0][2]["enabled"] is False and run["sent"][0][2]["builtin"] is True
    assert run["sent"][0][2]["tool_pattern"] == "bash"


@pytest.mark.parametrize(
    ("more", "label", "word"),
    [({}, "Back to the built-in one", "changes are lost"), (_OWN, "Delete", "cannot be undone")],
)
def test_taking_a_rule_back_asks_first(more: dict[str, Any], label: str, word: str) -> None:
    rules = [_rule(rule_id="9", **more)]
    press = f"await press('{label}');"
    run = _run("safety-steps-rm-root", press, rules, agree=False)
    assert word in run["asked"][0] and run["sent"] == []
    run = _run("safety-steps-rm-root", press, rules)
    assert run["sent"] == [["DELETE", _RULES + "/9", None]] and run["opened"] == ["safety-steps"]


@pytest.mark.parametrize(
    ("field", "value", "problem"),
    [
        ("Tool", " ", "Enter a tool"),
        ("How sure", "1.1", "Enter a number from 0 to 1"),
        ("How sure", "", "Enter a number from 0 to 1"),
        ("What the step does", "Runs {cmd}", "Only {arg_snippet} and {func_name}"),
        ("What the step does", "{", "Only {arg_snippet} and {func_name}"),
        ("Name", "rm-root", "one with this name already"),
        ("Name", "Big", "Small letters"),
        ("Name", "_new", "Small letters"),
    ],
)
def test_what_cannot_work_is_not_sent(field: str, value: str, problem: str) -> None:
    fill = 'await set("Name", "mine");'
    steps = f"{fill} await set({field!r}, {value!r}); await press('Add');"
    run = _run("safety-steps-_new", steps)
    assert problem in run["text"] and run["sent"] == []


def test_a_new_rule_is_added_whole() -> None:
    steps = """await set("Name", "mine"); await set("Fits when one of these is found", "a\\n\\n b");
        await set("What the step does", "{func_name}: {arg_snippet}"); await press("Add");"""
    run = _run("safety-steps-_new", steps)
    (sent,) = run["sent"]
    assert sent[:2] == ["POST", _RULES] and run["opened"] == ["safety-steps"]
    assert sent[2] == {
        "name": "mine",
        "tier": "medium",
        "risk_level": "medium",
        "recommendation": "review",
        "tool_pattern": "bash",
        "arg_patterns": ["a", " b"],
        "confidence": 0.8,
        "intent_template": "{func_name}: {arg_snippet}",
        "reasoning_template": "",
        "priority": 0,
        "enabled": True,
    }


def test_the_servers_no_stands_below_and_loses_nothing() -> None:
    steps = 'await set("Tool", "x"); await press("Save"); out.tool = named("Tool").value;'
    run = _run("safety-steps-rm-root", steps, refuse="POST")
    assert "No, not this" in run["text"] and run["tool"] == "x" and run["said"] == []


def test_an_error_of_the_server_points_at_its_field() -> None:
    steps = """globalThis.authFetch = async () => ({ ok: false, json: async () => ({ error: "arg_patterns[0]: bad" }) });
        await set("Tool", "x"); await press("Save"); out.bad = named("Fits when one of these is found").attrs["aria-invalid"];"""
    run = _run("safety-steps-rm-root", steps)
    assert run["bad"] == "true" and "arg_patterns[0]: bad" in run["text"]


_RULE_FIELDS = [
    ("Tool", '"x"', {"tool_pattern": "x"}),
    ("Fits when one of these is found", '"rm /"', {"arg_patterns": ["rm /"]}),
    ("Advice", '"review"', {"recommendation": "review"}),
    ("Risk", '"high"', {"risk_level": "high"}),
    ("Order", '"high"', {"tier": "high"}),
    ("How sure", '"0.5"', {"confidence": 0.5}),
    ("What the step does", '"Runs"', {"intent_template": "Runs"}),
    ("Why it is risky", '"Worse"', {"reasoning_template": "Worse"}),
]
_PATTERN_FIELDS = [
    ("Looks for", '"encoded_payloads"', {"category": "encoded_payloads"}),
    ("Risk", '"low"', {"risk_level": "low"}),
    ("Pattern", '"pk-"', {"pattern": "pk-"}),
    ("What the warning says", '"B"', {"annotation": "B"}),
    ("Shown in its place", '"token"', {"redact_label": "token"}),
    ("Capital letters do not matter", None, {"pattern_flags": "DOTALL"}),
    ("^ and $ fit at every line", None, {"pattern_flags": "IGNORECASE,MULTILINE,DOTALL"}),
    ("A dot also fits a line break", None, {"pattern_flags": "IGNORECASE"}),
    ("Black it out", None, {"is_credential": False}),
]


@pytest.mark.parametrize(
    ("page", "field", "value", "changed"),
    [("steps-rm-root", *f) for f in _RULE_FIELDS] + [("results-keys", *f) for f in _PATTERN_FIELDS],
)
def test_each_change_alone_is_saved(
    page: str, field: str, value: str | None, changed: dict[str, Any]
) -> None:
    """None: a switch is turned over."""
    change = f"await set({field!r}, {value});" if value else f"await tick({field!r});"
    run = _run("safety-" + page, change + 'await press("Save");')
    ((_, _, body),) = run["sent"]
    before = _rule() | {"arg_patterns": ["rm /", " x{2}"]} if "steps" in page else _pattern()
    assert {k: v for k, v in body.items() if v != before[k]} == changed


def test_saving_without_a_change_stores_nothing() -> None:
    """Else each built-in one that was only looked at would miss what a new pebble improves."""
    rules = [
        _rule(**{k: getattr(r, k) for k in _SAME} | {"arg_patterns": json.dumps(r.arg_patterns)})
        for r in _HEURISTIC_RULES
    ]
    patterns = [
        _pattern(
            p.name,
            pattern=p.compiled.pattern,
            # As the server lists them, in another order than the page.
            pattern_flags="DOTALL,IGNORECASE",
            category=p.category,
            flag_name=p.flag_name,
            annotation=p.annotation,
            is_credential=int(p.is_credential),
            redact_label=p.redact_label or "x",
        )
        for p in _BUILTIN_OG_PATTERNS
    ]
    pages = [f"steps-{r['name']}" for r in rules] + [f"results-{p['name']}" for p in patterns]
    steps = f"""for (const page of {json.dumps(pages)}) {{
        TS_SETTINGS.find("safety-" + page).render(root); await wait(); await press("Save"); }}"""
    run = _run("safety", steps, rules, patterns)
    assert run["sent"] == [] and run["said"] == ["Nothing has changed"] * len(pages)


# ----- one pattern -----


def test_a_pattern_keeps_its_flags_and_the_name_of_its_warning() -> None:
    steps = 'out.locked = named("Short name of the warning").disabled; await set("What the warning says", "B"); await press("Save");'
    run = _run("safety-results-keys", steps)
    body = run["sent"][0][2]
    assert run["locked"] is True
    for key in ("pattern_flags", "flag_name", "category", "redact_label", "priority", "builtin"):
        assert body[key] == _pattern()[key]


@pytest.mark.parametrize(
    ("field", "value", "problem"),
    [
        ("Pattern", "", "Enter a pattern"),
        ("Short name of the warning", "a-b", "Only small letters and _"),
        ("Shown in its place", "", "Enter what is shown in its place"),
    ],
)
def test_a_pattern_that_cannot_work_is_not_sent(field: str, value: str, problem: str) -> None:
    patterns = [_pattern(pattern_id="9", **_OWN)]
    steps = f"await set('{field}', '{value}'); await press('Save');"
    run = _run("safety-results-keys", steps, patterns=patterns)
    assert problem in run["text"] and run["sent"] == []


def test_a_pattern_can_be_checked_before_it_is_saved() -> None:
    check = {_JUDGE + "validate-regex": {"valid": False, "error": "Invalid regex: x"}}
    run = _run("safety-results-keys", 'await press("Check it");', replies=check)
    assert run["sent"] == [["POST", _JUDGE + "validate-regex", {"pattern": "sk-"}]]
    assert "Invalid regex: x" in run["text"]


def test_the_page_offers_what_the_server_takes() -> None:
    code = _CODE.read_text("utf-8")

    def offered(name: str) -> set[str]:
        block = code[code.index(f"const {name} = [") :]
        return set(re.findall(r'\["(\w+)", "', block[: block.index("];")]))

    assert offered("RISKS") == server._VALID_RISK_LEVELS == server._VALID_TIERS
    assert offered("ADVICE") == server._VALID_RECOMMENDATIONS
    assert offered("LOOKS_FOR") == server._VALID_CATEGORIES
    assert server._VALID_RISK_LEVELS - {"critical"} == server._VALID_OG_RISK_LEVELS
    assert set(re.findall(r'\["([A-Z]+)", "', code)) == server._VALID_PATTERN_FLAGS
