"""Settings, Server settings: what each kind of setting shows and sends, run in node."""

from __future__ import annotations

import re
import shutil
from typing import Any

import pytest

from pebble.core.settings_registry import SETTINGS
from tests.settings_page import open_page
from tests.test_settings_js import _ROOT

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")

_CODE = _ROOT / "console/static/server_settings.js"
_URL = "/v1/api/admin/settings"
_MODELS = "/v1/api/admin/model-definitions"
_ROLES = 'window.MODEL_ROLE_KEYS = ["model.task_alias"];\n'


def _setting(key: str, value: Any = None, **more: Any) -> dict[str, Any]:
    d = SETTINGS[key]
    return {
        "key": key,
        "value": d.default if value is None else value,
        "source": "default" if value is None else "storage",
        "type": d.type,
        "description": d.description,
        "section": d.section,
        "is_secret": d.is_secret,
        "restart_required": d.restart_required,
        "default": d.default,
        "min_value": d.min_value,
        "max_value": d.max_value,
        "choices": d.choices,
        "help": d.help,
        "reference_url": d.reference_url,
    } | more


def _run(
    *settings: dict[str, Any],
    steps: str = "",
    rights: str = "admin.settings,admin.models",
    after: dict[str, Any] | None = None,
    **more: Any,
) -> dict[str, Any]:
    split = ("value", "source")
    replies: dict[str, Any] = {
        _URL: {"settings": [{k: v for k, v in s.items() if k != "default"} for s in settings]},
        _URL + "/schema": {
            "schema": [{k: v for k, v in s.items() if k not in split} for s in settings]
        },
        _MODELS: {
            "models": [{"alias": "big", "enabled": True}, {"alias": "off", "enabled": False}]
        },
        **{f"{_URL}/{s['key']}": after or {} for s in settings},
    }
    return open_page(_CODE, "settings", steps, replies=replies, rights=rights, **more)


@pytest.fixture(autouse=True)
def _roles(monkeypatch: pytest.MonkeyPatch) -> None:
    """The page asks for the keys while it is drawn, before any step."""
    monkeypatch.setattr("tests.settings_page._PAGES", _Before(_ROLES))


class _Before:
    """The real list of pages, with a line before it."""

    def __init__(self, line: str) -> None:
        self.line = line

    def read_text(self, encoding: str) -> str:
        return self.line + (_ROOT / "console/static/settings_pages.js").read_text(encoding)


def test_a_number_is_saved_and_can_go_back() -> None:
    timeout = _setting("tools.timeout")
    run = _run(
        timeout,
        steps="""
        const has = () => ["Save", "Back to usual"].map((b) => Boolean(named(b + ": Seconds a tool may take")));
        out.before = has();
        const i = named("Seconds a tool may take"); i.value = "60"; i.on.input(); out.changed = has();
        await press("Save: Seconds a tool may take"); out.after = has();
        out.value = named("Seconds a tool may take").value;
        out.limits = [i.attrs.min, i.attrs.max, i.attrs.step];
        """,
        after={"value": 60},
    )
    assert run["before"] == [False, False]
    assert run["changed"] == [True, False] and run["after"] == [False, True]
    assert run["value"] == "60" and run["limits"] == ["1", "3600", "1"]
    assert run["sent"] == [["PUT", _URL + "/tools.timeout", {"value": 60}]]
    assert run["said"] == ["Saved"]


def test_back_to_usual_asks_and_names_the_value() -> None:
    timeout = _setting("tools.timeout", 60)
    press = 'await press("Back to usual: Seconds a tool may take");'
    value = 'out.value = named("Seconds a tool may take").value;'
    run = _run(timeout, steps=press + value, after={"default": 120})
    assert "It is: 120." in run["asked"][0]
    assert run["sent"] == [["DELETE", _URL + "/tools.timeout", None]] and run["value"] == "120"
    assert _run(timeout, steps=press, agree=False)["sent"] == []


@pytest.mark.parametrize("typed", ["", " ", "x"])
def test_a_number_that_is_none_is_not_sent(typed: str) -> None:
    steps = f"""await set("Seconds a tool may take", "{typed}");
                await press("Save: Seconds a tool may take");"""
    run = _run(_setting("tools.timeout"), steps=steps)
    assert run["sent"] == [] and "Enter a number" in run["text"]


def test_a_whole_number_is_not_cut() -> None:
    steps = """await set("Seconds a tool may take", "%s");
               await press("Save: Seconds a tool may take");"""
    run = _run(_setting("tools.timeout"), steps=steps % "1.5")
    assert run["sent"] == [] and "Enter a whole number" in run["text"]
    assert len(_run(_setting("tools.timeout"), steps=steps % "2")["sent"]) == 1


# The value that takes the protection away, and a word of the warning.
_DANGER = [
    ("tools.skip_permissions", "Never ask before a tool runs", True, "without anybody"),
    (
        "tools.auto_approve_requires_full_access",
        "Full access needs an extra right",
        False,
        "never asks",
    ),
    (
        "tools.allow_private_network",
        "Reach addresses in the own network",
        True,
        "devices and pages",
    ),
    ("agents.dispatch_requires_grant", "Only with an extra right", False, "coding agents"),
]


@pytest.mark.parametrize(("key", "name", "bad", "word"), _DANGER)
def test_a_dangerous_value_is_explained_openly_and_asked_about(
    key: str, name: str, bad: bool, word: str
) -> None:
    flip = """const i = root.all().find((e) => e.tag === "input" && e.type === "checkbox");
              i.checked = %s; i.on.change(); await press("Save: %s");"""
    safe = _setting(key, not bad)
    assert word in _run(safe)["text"]
    red = 'out.red = root.all().some((e) => /set-danger/.test(e.className));'
    assert _run(safe, steps=red)["red"] is False
    assert _run(_setting(key, bad), steps=red)["red"] is True
    steps = flip % (str(bad).lower(), name)
    run = _run(safe, steps=steps, agree=False)
    assert len(run["asked"]) == 1 and word in run["asked"][0] and run["sent"] == []
    run = _run(safe, steps=steps, after={"value": bad})
    assert run["sent"] == [["PUT", f"{_URL}/{key}", {"value": bad}]]
    # The way back to safety asks nothing.
    run = _run(_setting(key, bad), steps=flip % (str(not bad).lower(), name))
    assert run["asked"] == [] and len(run["sent"]) == 1


def test_a_usual_value_that_is_dangerous_is_named_as_that() -> None:
    back = 'await press("Back to usual: %s");'
    for key, name, bad, word in _DANGER:
        run = _run(_setting(key, not bad), steps=back % name, agree=False)
        assert (word in run["asked"][0]) is (SETTINGS[key].default == bad)


def test_the_default_model_is_here_only_for_who_cannot_open_the_models() -> None:
    default = _setting("model.default_alias", "big")
    assert "Default model" not in _run(default)["text"]
    steps = 'await set("Default model", "small"); await press("Save: Default model");'
    run = _run(default, rights="admin.settings", steps=steps, after={"value": "small"})
    assert run["sent"] == [["PUT", _URL + "/model.default_alias", {"value": "small"}]]


def test_the_temperature_may_be_empty() -> None:
    steps = 'await set("Temperature", ""); await press("Save: Temperature");'
    run = _run(_setting("model.temperature", 0.5), steps=steps, after={"default": None})
    assert run["sent"] == [["DELETE", _URL + "/model.temperature", None]]
    # Never set: typing something and taking it out again sends nothing.
    steps = """await set("Temperature", "1"); const b = named("Save: Temperature");
               named("Temperature").value = ""; b.on.click(); await wait();"""
    assert _run(_setting("model.temperature"), steps=steps)["sent"] == []


def test_on_and_off_waits_for_save_and_can_be_cancelled() -> None:
    name = "Never ask before a tool runs"
    flip = f'const i = root.all().find((e) => e.tag === "input" && e.type === "checkbox"); i.checked = true; i.on.change(); await press("%s: {name}");'
    run = _run(_setting("tools.skip_permissions"), steps=flip % "Save", after={"value": True})
    assert run["sent"] == [["PUT", _URL + "/tools.skip_permissions", {"value": True}]]
    run = _run(_setting("tools.skip_permissions"), steps=flip % "Cancel")
    assert run["sent"] == [] and f"Save: {name}" not in run["text"]


def test_a_refusal_is_shown_where_it_happened_and_nothing_is_lost() -> None:
    steps = """await set("Web search", "x"); await set("Voice", "y"); await press("Save: Web search");
               out.now = ["Web search", "Voice"].map((l) => named(l).value);"""
    settings = [_setting("tools.web_search_backend"), _setting("audio.tts_voice")]
    run = _run(*settings, steps=steps, refuse="PUT")
    assert run["now"] == ["x", "y"] and "No, not this" in run["text"]


def test_a_save_leaves_the_other_settings_alone() -> None:
    steps = """await set("Web search", "x"); await set("Voice", "y"); await press("Save: Web search");
               out.now = named("Voice").value;"""
    settings = [_setting("tools.web_search_backend"), _setting("audio.tts_voice")]
    assert _run(*settings, steps=steps, after={"value": "x"})["now"] == "y"


def test_a_restart_is_named_before_and_after() -> None:
    steps = """await set("Trusted proxies", "a"); await press("Save: Trusted proxies");"""
    run = _run(_setting("ratelimit.trusted_proxies"), steps=steps, after={"value": "a"})
    assert "Counts after a restart." in run["text"]
    assert run["said"] == ["Saved. It counts after a restart."]


def test_a_secret_is_never_shown_and_only_sent_when_typed() -> None:
    secret = _setting("tools.browser_url", "***", is_secret=True)
    steps = """const i = named("Address of the browser");
               out.field = [i.type, i.value, i.attrs.placeholder];
               await press("Back to usual: Address of the browser");"""
    run = _run(secret, steps=steps, agree=False)
    assert run["field"] == ["password", "", "Stored"]
    assert "***" not in run["text"] and "It is" not in run["asked"][0]


def test_models_are_chosen_and_unknown_ones_stay() -> None:
    coder = _setting("agents.coder_model_alias", "gone")
    look = """const i = named("Model for writing code");
              out.offer = [i.tag, i.value, i.kids.map((o) => o.own)];"""
    offer = _run(coder, steps=look)["offer"]
    assert offer == ["select", "gone", ["As usual", "big", "gone (not available now)"]]
    # Without the right for models the name is typed.
    run = _run(coder, steps=look, rights="admin.settings")
    assert run["offer"][:2] == ["input", "gone"] and _MODELS not in run["read"]


def test_what_is_chosen_elsewhere_is_left_out() -> None:
    keys = (
        "model.default_alias",
        "model.task_alias",
        "judge.enabled",
        "interface.theme",
        "tools.timeout",
    )
    run = _run(*[_setting(k) for k in keys])
    assert "Seconds a tool may take" in run["text"]
    assert not [k for k in keys[:4] if SETTINGS[k].description in run["text"]]


def test_a_setting_without_a_name_or_a_place_is_still_there() -> None:
    new = _setting("tools.timeout") | {
        "key": "new.thing",
        "section": "new",
        "description": "Brand new",
    }
    assert "new|" in _run(new)["text"] and "new.thing|Brand new" in _run(new)["text"]


def test_every_setting_has_a_name_and_a_place() -> None:
    code = _CODE.read_text("utf-8")
    roles = (_ROOT / "console/static/model_settings.js").read_text("utf-8")
    names = set(re.findall(r'"([a-z_]+\.[a-z_0-9]+)":', code))
    mine = {
        k
        for k, d in SETTINGS.items()
        if d.section not in ("judge", "interface") and f'"{k}"' not in roles
    }
    # The default model is only here for people without the right for models.
    assert names - mine == {"model.default_alias"} and mine <= names
    groups = re.search(r"GROUPS = \[(.*?)\n  \];", code, re.S)
    assert groups
    assert {SETTINGS[k].section for k in mine} <= set(re.findall(r'\[\s*"(\w+)"', groups[1]))


def test_search_opens_what_fits() -> None:
    search = """const s = named("Search server settings"); s.value = "%s"; s.on.input();
        out.open = root.all().filter((e) => e.tag === "details" && e.open && !e.hidden).length;"""
    settings = [_setting("tools.timeout"), _setting("audio.tts_voice")]
    run = _run(*settings, steps=search % " VOICE ")
    assert run["open"] == 1 and "Seconds a tool" not in run["text"] and "Voice" in run["text"]
    assert "Nothing found" in _run(*settings, steps=search % "zzz")["text"]
    run = _run(*settings, steps=search % "")
    assert run["open"] == 0 and "Nothing found" not in run["text"]


def test_help_is_shown_when_asked_for() -> None:
    ask = 'await press("More about it: Seconds a tool may take");'
    timeout = _setting("tools.timeout", help="The long story")
    assert "The long story" not in _run(timeout)["text"]
    assert "The long story" in _run(timeout, steps=ask)["text"]
    assert "The long story" not in _run(timeout, steps=ask + ask)["text"]


def test_a_refusal_and_the_right() -> None:
    assert "Could not load the server settings" in _run(refuse="schema")["text"]
    assert _run(rights="admin.models")["read"] == []
