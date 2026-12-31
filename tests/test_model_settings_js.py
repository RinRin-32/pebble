"""Settings, Models: what the page shows and what a change sends, run in node."""

from __future__ import annotations

import json
import shutil
from types import SimpleNamespace
from typing import Any

import pytest

from pebble.console.server import _MODEL_USE_KEYS
from pebble.core import audio
from pebble.core.settings_registry import SETTINGS
from tests.test_settings_js import _DOM, _PAGES, _ROOT, _menu, _node

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")

_CODE = _ROOT / "console/static/model_settings.js"
_MODELS = "/v1/api/admin/model-definitions"
_SETTINGS = "/v1/api/admin/settings"
_LADDER = "/v1/api/admin/models/effort-ladder"


def _model(alias: str, caps: dict[str, Any] | None = None, **more: Any) -> dict[str, Any]:
    return {
        "definition_id": alias,
        "alias": alias,
        "model": alias + "-1",
        "provider": "openai",
        "base_url": "",
        "api_key": "***",
        "context_window": 128000,
        "capabilities": json.dumps(caps or {}),
        "enabled": True,
        "source": "db",
    } | more


def _run(
    page: str,
    steps: str = "",
    *models: dict[str, Any],
    rights: str = "admin.models,admin.settings",
    stored: dict[str, str] | None = None,
    known: dict[str, Any] | None = None,
    refuse: str = "",
    picked: str = "",
    **answers: Any,
) -> dict[str, Any]:
    """Opens *page*, does *steps*; what was sent, said, opened and is shown."""
    listed = [*models] or [_model("big")]
    replies: dict[str, Any] = {
        _MODELS: {
            "models": listed,
            "default_alias": listed[0]["alias"],
            "chosen_default_alias": picked,
        },
        _SETTINGS: {
            "settings": [
                {"key": key, "value": (stored or {}).get(key, d.default)}
                for key, d in SETTINGS.items()
            ]
        },
        _SETTINGS + "/schema": {
            "schema": [{"key": key, "choices": d.choices} for key, d in SETTINGS.items()]
        },
        _MODELS + "/reload": {"results": {"one": {"status": "ok"}}},
    }
    replies |= {f"{_MODELS}/{m['definition_id']}": m for m in listed if m["definition_id"]}
    replies |= {f"{_MODELS}/{name}": data for name, data in answers.items()}
    return _node(  # type: ignore[no-any-return]
        f"""
        globalThis.window = globalThis;
        {_DOM}
        El.prototype.replaceWith = function (other) {{
          for (const e of root.all()) {{
            const i = e.kids.indexOf(this);
            if (i >= 0) e.kids[i] = other;
          }}
        }};
        El.prototype.removeAttribute = function (k) {{ delete this.attrs[k]; }};
        El.prototype.closest = function () {{
          return root.all().find((e) => e.tag === "details" && e.all().includes(this));
        }};
        Object.defineProperty(El.prototype, "children", {{ get() {{ return this.kids; }} }});
        Object.defineProperty(El.prototype, "isConnected", {{ get() {{ return this === root; }} }});
        document.getElementById = () => null;
        globalThis.sessionStorage = {{ getItem: () => {json.dumps(rights)} }};
        const said = [], sent = [], opened = [], ladders = [];
        globalThis.showToast = (t) => said.push(t);
        const asked = [];
        globalThis.confirm = (t) => (asked.push(t), true);
        globalThis._annotateEffortSelect = (_, ladder) => ladders.push(ladder);
        const replies = {json.dumps(replies)}, known = {json.dumps(known or {})};
        const quiet = {json.dumps(_LADDER)};
        globalThis.authFetch = async (url, o) => {{
          if (url === quiet) return {{ ok: true, json: async () => ({{ ladder: JSON.parse(o.body) }}) }};
          if (o.method !== "GET") sent.push([o.method, url, o.body ? JSON.parse(o.body) : null]);
          const bad = {json.dumps(refuse)} && (o.method + " " + url).includes({json.dumps(refuse)});
          const q = /model-capabilities\\?provider=(.*)&model=(.*)/.exec(url);
          const data = q
            ? {{ known: q[2] in known, capabilities: known[q[2]] || {{}} }}
            : replies[url] || {{}};
          return {{ ok: !bad, json: async () => (bad ? {{ error: "No, not this" }} : data) }};
        }};
        window.TS_SHELL = {{ settings: {{ open: (id) => opened.push(id), describe() {{}} }} }};
        {_menu()}
        window.TS_ADMIN = {{ meta: _adminTabMeta }};
        {_PAGES.read_text("utf-8")}
        {_CODE.read_text("utf-8")}
        const wait = (ms = 5) => new Promise((done) => setTimeout(done, ms));
        const root = new El("div");
        const visible = (e) => e.hidden ? [] : [e, ...e.kids.flatMap((k) => (k.all ? visible(k) : []))];
        const press = async (name) => {{
          const b = visible(root).find((e) => e.tag === "button" && (e.attrs["aria-label"] || e.own) === name);
          if (!b) throw new Error("no button " + name);
          b.on.click();
          await wait();
        }};
        const named = (label) => visible(root).find((e) => e.attrs["aria-label"] === label);
        const set = async (label, value) => {{
          const i = named(label);
          i.value = value;
          i.on.input?.();
          await i.on.change?.();
          await wait();
        }};
        const tick = async (label) => {{
          const row = root.all().find((e) => e.tag === "label" && e.text().includes("|" + label + "|"));
          const i = row.all().find((e) => e.tag === "input");
          i.checked = !i.checked;
          i.on.change?.();
          await wait();
        }};
        const options = (label) => named(label).kids.map((o) => o.value);
        const out = {{}};
        (async () => {{
          TS_SETTINGS.find({json.dumps(page)})?.render(root);
          await wait();
          {steps}
          const text = visible(root).map((e) => e.own).join("|");
          console.log(JSON.stringify({{ ...out, sent, said, opened, ladders, asked, text }}));
          process.exit(0);
        }})();
        """
    )


def _saved(result: dict[str, Any]) -> dict[str, Any]:
    """The one model that was sent."""
    ((method, _url, body),) = result["sent"]
    assert method in ("PUT", "POST")
    return body  # type: ignore[no-any-return]


def _edit(caps: dict[str, Any], steps: str = "", **more: Any) -> dict[str, Any]:
    """Opens a model with *caps*, does *steps* and saves it."""
    known = more.pop("known", None)
    run = _run(
        "model-big", steps + 'await press("Save");', _model("big", caps, **more), known=known
    )
    return _saved(run)


# ----- the list -----


def test_the_list_says_what_is_special_about_a_model() -> None:
    text = _run(
        "models",
        "",
        _model("big", {"verbosity": "low"}, temperature=0.5, replay_reasoning_to_model=True),
        _model("old", enabled=False, provider="anthropic-compatible", max_tokens=900),
        _model("file", definition_id="", source="config", reasoning_effort="xhigh"),
    )["text"]
    assert (
        "Default, big-1, OpenAI, 128k tokens, temperature 0.5, length of answers: short, "
        "gets its old thoughts back" in text
    )
    assert "Switched off, old-1, Own server, speaks like Anthropic" in text
    assert "answers up to 900 tokens" in text
    assert "from the server's config file, thinking: very high" in text


def test_a_model_from_the_config_file_has_no_page() -> None:
    out = _run(
        "models",
        'out.links = root.all().filter((e) => e.className === "set-row set-link").map((e) => e.text());',
        _model("mine"),
        _model("file", definition_id="", source="config"),
    )
    assert "|mine|" in out["links"][0]
    assert [t.split("|")[2] for t in out["links"][1:]] == ["Voices for everyone"]


def test_the_page_of_a_model_needs_the_right() -> None:
    assert _run("model-big", rights="admin.settings")["text"] == ""
    assert "Try it" in _run("model-big", rights="admin.models")["text"]


def test_without_the_right_for_settings_nothing_of_them_is_offered() -> None:
    out = _run("models", 'out.select = Boolean(named("Default model"));', rights="admin.models")
    assert not out["select"]
    assert "Used for" not in out["text"]
    assert "Default model|big" in out["text"]


def test_another_default_model() -> None:
    out = _run(
        "models",
        'out.offered = options("Default model"); await set("Default model", "small");',
        _model("big"),
        _model("small"),
        _model("off", enabled=False),
    )
    assert out["offered"] == ["", "big", "small"]
    assert out["sent"] == [["PUT", f"{_SETTINGS}/model.default_alias", {"value": "small"}]]
    assert "The nodes do not have your changes yet" in out["text"]


def test_the_default_model_can_go_back_to_the_usual_one() -> None:
    look = 'const s = named("Default model"); out.now = [s.value, s.kids[0].own];'
    out = _run("models", look, _model("big"))
    assert out["now"] == ["", "As usual: big"]
    steps = look + 'await set("Default model", "");'
    out = _run("models", steps, _model("big"), _model("small"), picked="big")
    assert out["now"] == ["big", "As usual"]
    assert out["sent"] == [["DELETE", f"{_SETTINGS}/model.default_alias", None]]
    assert "The nodes do not have your changes yet" in out["text"]


def test_sending_to_the_nodes_says_which_did_not_take_it() -> None:
    answer = {"results": {"one": {"status": "ok"}, "two": {"error": "x"}, "three": {}}}
    out = _run("models", 'await press("Send: to the nodes");', reload=answer)
    assert out["said"] == ["These did not take it: two, three"]
    assert "The nodes do not have your changes yet" in out["text"]
    assert _run("models", 'await press("Send: to the nodes");')["said"] == ["All nodes have it"]


def test_every_use_of_a_model_is_a_setting_there_is() -> None:
    keys = _run("models", "out.keys = MODEL_ROLE_KEYS;")["keys"]
    assert len(keys) == 11
    assert [k for k in keys if k not in SETTINGS] == []


def test_a_model_for_a_use_is_saved_and_taken_back_when_refused() -> None:
    steps = 'await set("Safety check", "big"); out.now = named("Safety check").value;'
    out = _run("models", steps)
    assert out["sent"] == [["PUT", f"{_SETTINGS}/judge.model", {"value": "big"}]]
    assert out["now"] == "big"
    out = _run("models", steps, refuse="PUT", stored={"judge.model": "other"})
    assert out["said"] == ["No, not this"]
    assert out["now"] == "other"


def test_a_chosen_model_that_is_gone_stays_visible() -> None:
    out = _run("models", stored={"coordinator.model_alias": "gone"})
    assert "gone (not available now)" in out["text"]


_SPEECH = [
    _model(f"m{i}", caps, model=name, provider=provider)
    for i, (name, provider, caps) in enumerate(
        (name, provider, caps)
        for name in ("whisper-1", "tts-1", "x-tts", "Qwen3-ASR", "gpt-4o-transcribe", "gpt-5")
        for provider in ("openai", "anthropic", "anthropic-compatible", "xai", "google")
        for caps in (
            {},
            {"supports_audio_input": True},
            {"supports_transcription": False},
            {"supports_transcription": True},
            {"supports_speech_synthesis": True},
            {"supports_speech_synthesis": False},
        )
    )
]


@pytest.mark.parametrize(("label", "role"), [("Listening", "stt"), ("Reading aloud", "tts")])
def test_speech_offers_exactly_the_models_the_server_takes(label: str, role: str) -> None:
    out = _run("models", f"out.offered = options({json.dumps(label)});", *_SPEECH)
    takes = [
        m["alias"]
        for m in _SPEECH
        if audio.model_supports_role(
            SimpleNamespace(**m | {"capabilities": json.loads(m["capabilities"])}), role
        )
    ]
    assert 0 < len(takes) < len(_SPEECH)
    assert out["offered"] == ["", *takes]


def test_only_a_model_that_sorts_is_offered_for_sorting() -> None:
    out = _run(
        "models",
        'out.offered = options("Sorting search results");',
        _model("big"),
        _model("sorts", {"supports_rerank": True}, provider="anthropic-compatible"),
    )
    assert out["offered"] == ["", "sorts"]


# ----- one model -----

_EVERYTHING: dict[str, Any] = {
    "supports_tools": False,
    "supports_vision": True,
    "thinking_mode": "manual",
    "thinking_param": "thinking",
    "effort_param": "reasoning",
    "verbosity": "high",
    "reasoning_mode": "pro",
    "rerank_threshold": 0.4,
    "rerank_scale": "logit",
    "rerank_separated": True,
    "max_output_tokens": 32000,
    "server_compat": {
        "server_type": "vllm",
        "api_surface": "responses",
        "extra_body": {"a": 1},
        "later": "x",
    },
}


def test_saving_without_a_change_loses_nothing() -> None:
    stored = _model(
        "big",
        _EVERYTHING,
        provider="openai-compatible",
        base_url="http://x/v1",
        temperature=0,
        max_tokens=5,
        reasoning_effort="low",
        surface_persisted_reasoning=False,
        replay_reasoning_to_model=True,
        enabled=False,
    )
    out = _run("model-big", 'await press("Save");', stored)
    body = _saved(out)
    assert body.pop("capabilities") == _EVERYTHING
    assert out["sent"][0][:2] == ["PUT", f"{_MODELS}/big"]
    assert out["opened"] == ["models"]
    left_out = ("definition_id", "api_key", "source", "capabilities")
    assert body == {k: v for k, v in stored.items() if k not in left_out}


@pytest.mark.parametrize(
    "caps",
    [
        {"thinking_mode": "odd", "thinking_param": "p"},
        {"thinking_param": "p"},
        {"effort_param": "e"},
        {"verbosity": "odd"},
        {"supports_verbosity": False, "verbosity": "low"},
    ],
)
def test_values_without_a_control_stay(caps: dict[str, Any]) -> None:
    assert _edit(caps)["capabilities"] == caps


def test_what_pebble_knows_is_shown_but_not_stored() -> None:
    known = {"big-1": {"supports_vision": True, "supports_tools": False, "context_window": 9}}
    model = _model("big", context_window=0)
    out = _run("model-big", 'await press("Save");', model, known=known)
    assert "pebble knows big-1" in out["text"]
    assert "|See pictures, Take a temperature|" in out["text"]
    assert _saved(out)["capabilities"] == {}
    assert _saved(out)["context_window"] == 9


def test_a_switch_that_was_moved_is_stored() -> None:
    assert _edit({}, 'await tick("See pictures");')["capabilities"] == {"supports_vision": True}


_CAN = {"supports_verbosity": True}


def test_length_of_answers_only_where_the_model_takes_it() -> None:
    choose = 'await set("Length of answers", "low");'
    assert _edit(_CAN, choose)["capabilities"] == {**_CAN, "verbosity": "low"}
    shown = 'out.shown = Boolean(named("Length of answers"));'
    assert not _run("model-big", shown, _model("big"))["shown"]
    assert not _run("model-big", shown, _model("big", _CAN, provider="google"))["shown"]


def test_a_stored_length_stays_though_the_list_says_the_model_cannot() -> None:
    known = {"big-1": {"supports_verbosity": False}}
    assert _edit({"verbosity": "low"}, known=known)["capabilities"] == {"verbosity": "low"}


def test_a_stored_length_goes_with_the_model_and_comes_back() -> None:
    caps = {**_CAN, "verbosity": "low"}
    other = 'await set("Model", "other");'
    assert _edit(caps, other)["capabilities"] == _CAN
    assert _edit(caps, other + 'await set("Model", "big-1");')["capabilities"] == caps


def test_switching_the_ability_off_takes_the_length_away() -> None:
    caps = {**_CAN, "verbosity": "low"}
    assert _edit(caps, 'await tick("Take a length of answers");')["capabilities"] == {
        "supports_verbosity": False
    }


def test_the_last_of_json_and_choice_counts() -> None:
    typed = """await set("Other values", '{"verbosity": "high"}');"""
    choice = 'await set("Length of answers", "low");'
    assert _edit(_CAN, choice + typed)["capabilities"]["verbosity"] == "high"
    assert _edit(_CAN, typed + choice)["capabilities"]["verbosity"] == "low"


def test_what_belongs_to_an_own_server_is_not_sent_for_a_provider() -> None:
    body = _edit(
        {"server_compat": {"server_type": "vllm"}, "effort_param": "e"},
        'await set("Provider", "anthropic");',
        provider="openai-compatible",
    )
    assert body["capabilities"] == {}


@pytest.mark.parametrize(
    ("steps", "words"),
    [
        ('await set("Name", "");', "A name is needed"),
        ('await set("Name", "a b");', "letters, digits"),
        ('await set("Model", " ");', "Which model"),
        ('await set("Temperature", "3");', "from 0 to 2"),
        ('await set("Longest answer", "0");', "at least 1"),
        ('await set("Longest answer", "1.5");', "at least 1"),
        ('await set("Tokens at once", "-1");', "whole number"),
        ('await set("Other values", "[1]");', "JSON object"),
        ('await set("Other values", "{");', "JSON object"),
    ],
)
def test_what_is_wrong_is_said_and_not_sent(steps: str, words: str) -> None:
    out = _run("model-big", steps + 'await press("Save");')
    assert out["sent"] == []
    assert out["opened"] == []
    assert words in out["text"]


def test_the_servers_no_is_shown() -> None:
    out = _run("model-big", 'await press("Save");', refuse="PUT")
    assert "No, not this" in out["text"]
    assert out["opened"] == []


def test_a_new_model() -> None:
    out = _run(
        "model-new",
        'await set("Name", "fresh"); await set("Provider", "xai"); await set("Model", "grok-9");'
        'await set("API key", "k"); await press("Add");',
    )
    assert out["sent"][0][:2] == ["POST", _MODELS]
    assert _saved(out) == {
        "alias": "fresh",
        "model": "grok-9",
        "provider": "xai",
        "base_url": "",
        "context_window": 0,
        "capabilities": {},
        "enabled": True,
        "temperature": None,
        "max_tokens": None,
        "reasoning_effort": None,
        "surface_persisted_reasoning": True,
        "replay_reasoning_to_model": False,
        "api_key": "k",
    }


def test_deleting_a_model() -> None:
    out = _run("model-big", 'await press("Delete");')
    assert out["sent"] == [["DELETE", f"{_MODELS}/big", None]]
    assert out["opened"] == ["models"]
    assert out["asked"] == ["Delete the model big? This cannot be undone."]


def test_deleting_a_model_says_what_it_is_used_for() -> None:
    used = _model("big", used_for=["model.default_alias", "audio.stt_model_alias"])
    (question,) = _run("model-big", 'await press("Delete");', used)["asked"]
    assert "in use for: The default model, Listening." in question


def test_the_page_and_the_server_know_the_same_uses() -> None:
    run = _run("models", "out.keys = window.MODEL_ROLE_KEYS;")
    efforts = {"coordinator.reasoning_effort", "model.task_effort"}
    assert {*run["keys"], "model.default_alias"} - efforts == set(_MODEL_USE_KEYS)


def test_a_deleted_model_still_on_the_nodes_is_called_that() -> None:
    gone = _model("old", definition_id="", source="removed", enabled=False)
    out = _run("models", 'out.default = options("Default model");', _model("big"), gone)
    assert "old|Deleted, but still on the nodes until you send" in out["text"]
    assert "The nodes do not have your changes yet" in out["text"]
    assert out["default"] == ["", "big"]


def test_an_empty_choice_names_the_default_model() -> None:
    assert "The default model: big" in _run("models")["text"]


def test_trying_fills_in_what_is_empty_only() -> None:
    found = {
        "reachable": True,
        "model_found": False,
        "available_models": ["a", "b"],
        "context_window": 4096,
        "server_type": "vllm",
        "suggested_capabilities": {"thinking_mode": "manual", "thinking_param": "thinking"},
        "suggested_server_compat": {"api_surface": "odd", "extra_body": {"b": 2}},
    }
    model = _model(
        "big",
        {"server_compat": {"extra_body": {"a": 1}}},
        provider="openai-compatible",
        context_window=0,
    )
    out = _run(
        "model-big",
        'await press("Try"); out.text2 = root.text(); await press("Save");',
        model,
        detect=found,
    )
    tried, saved = out["sent"]
    assert tried[2] == {
        "provider": "openai-compatible",
        "base_url": "",
        "model": "big-1",
        "definition_id": "big",
    }
    assert "big-1 is not there. There are a, b." in out["text2"]
    assert saved[2]["context_window"] == 4096
    assert saved[2]["capabilities"] == {
        "thinking_mode": "manual",
        "thinking_param": "thinking",
        "server_compat": {"server_type": "vllm", "extra_body": {"a": 1}},
    }


def test_an_answer_about_another_address_is_not_used() -> None:
    out = _run(
        "model-big",
        """
        const b = visible(root).find((e) => e.own === "Try" && e.tag === "button");
        b.on.click();
        named("Address").value = "http://other";
        named("Address").on.input();
        await wait();
        """,
        detect={"reachable": True},
    )
    assert "It answers" not in out["text"]


def test_trying_a_model_that_sorts_measures_it() -> None:
    measured = {"rerank_threshold": 0.3, "rerank_scale": "logit", "rerank_separated": True}
    out = _run(
        "model-big",
        'await press("Try"); await press("Save");',
        _model("big", {"supports_rerank": True}),
        detect={"reachable": True, "capabilities": {"supports_rerank": True, **measured}},
    )
    tried, saved = out["sent"]
    assert tried[2]["supports_rerank"] is True
    assert saved[2]["capabilities"] == {"supports_rerank": True, **measured}
    assert "Results below 0.30" in out["text"]


def test_measuring_again_keeps_the_old_result_when_it_fails() -> None:
    old = {"rerank_threshold": 0.4, "rerank_scale": "logit", "rerank_separated": True}
    model = _model("big", {"supports_rerank": True, **old})
    new = {"raw_scale": "prob", "separated": False, "suggested_threshold": None, "error": ""}
    steps = 'await press("Measure again"); await press("Save");'
    out = _run("model-big", steps, model, **{"big/calibrate": new})
    assert out["sent"][1][2]["capabilities"] == {
        "supports_rerank": True,
        "rerank_threshold": 0,
        "rerank_scale": "prob",
        "rerank_separated": False,
    }
    out = _run("model-big", steps, model, **{"big/calibrate": {"error": "No answer"}})
    assert out["said"][0] == "No answer"
    assert out["sent"][1][2]["capabilities"] == {"supports_rerank": True, **old}


def test_the_thinking_levels_are_explained_for_what_would_be_stored() -> None:
    out = _run(
        "model-big",
        'await tick("Take a thinking level"); await wait(600);',
        _model("big", {"max_output_tokens": 7}),
    )
    assert out["ladders"][-1]["capabilities"] == {"max_output_tokens": 7, "supports_effort": True}


def test_the_open_list_follows_changes_of_others() -> None:
    out = _run(
        "models",
        'replies["/v1/api/admin/model-definitions"].models[0].alias = "neu";'
        "modelsChanged(); await wait();",
    )
    assert "|neu|" in out["text"]
