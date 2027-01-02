"""The person's name for their agent on the page."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.settings_page import open_page

_TESTS = Path(__file__).resolve().parent
_ROOT = _TESTS.parent / "pebble"
_SHARED = _ROOT / "shared_static"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not available")

_PAGE = """
import { installFakeDom, FakeElement } from "file://TESTS/_fake_dom.mjs";
const doc = installFakeDom();
const heard = {};
const on = (type, fn) => (heard[type] ||= []).push(fn);
const tell = (type) => (heard[type] || []).forEach((fn) => fn({ type }));
doc.addEventListener = globalThis.addEventListener = on;
doc.getElementById = () => null;
doc.querySelectorAll = (s) => doc.body.querySelectorAll(s);
doc.documentElement = new FakeElement("html");
doc.documentElement.toggleAttribute = function (k, v) {
  if (v) this.setAttribute(k, ""); else this.removeAttribute(k);
};
const store = { "ts.user_id": "ann" };
globalThis.sessionStorage = { getItem: (k) => store[k] ?? null, setItem() {}, removeItem() {} };
globalThis.localStorage = { getItem: () => null, setItem() {}, removeItem() {} };
globalThis.matchMedia = () => ({ matches: false, addEventListener() {} });
globalThis.location = { href: "https://pebble.example/" };
globalThis.ResizeObserver = globalThis.MutationObserver = globalThis.IntersectionObserver =
  class { observe() {} unobserve() {} disconnect() {} };
globalThis.Event = class { constructor(type) { this.type = type; } };
FakeElement.prototype.setSelectionRange = function () {};
FakeElement.prototype.getContext = () => ({ drawImage() {} });
globalThis.EventSource = class { close() {} addEventListener() {} };
globalThis.fetch = async () => ({ status: 200, ok: true, headers: new Map(), json: async () => ({}) });
const A = await import("file://SHARED/agent_name.js");
const wait = () => new Promise((r) => setTimeout(r, 2));
const out = [];
"""


def _run(steps: str) -> Any:
    setup = _PAGE.replace("TESTS", str(_TESTS)).replace("SHARED", str(_SHARED))
    steps = steps.replace("SHARED", str(_SHARED))
    run = subprocess.run(
        ["node", "--input-type=module", "-"],
        input=f"{setup}{steps}\nconsole.log(JSON.stringify(out)); process.exit(0);",
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def test_it_comes_with_the_person_and_goes_with_them() -> None:
    out = _run("""
const answers = []; const asked = [];
delete store["ts.user_id"];
A.followAgentName((url) => (asked.push(url), new Promise((r) => answers.push((name, ok = true) =>
  r({ ok, json: async () => ({ name }) })))));
const html = doc.documentElement;
const now = () => out.push([A.agentName(), html.hasAttribute("data-agent-named"), html.style["--agent-name"]]);
out.push(asked.length); store["ts.user_id"] = "ann";
tell("pebble:rights"); answers.shift()("Mika"); await wait(); now();
doc.hidden = true; tell("visibilitychange"); out.push(asked.length);
doc.hidden = false; tell("visibilitychange"); answers.shift()("Nova"); await wait(); now();
// An answer for somebody who has signed out meanwhile.
tell("visibilitychange"); tell("pebble:signed-out"); answers.shift()("Nova"); await wait(); now();
delete store["ts.user_id"]; tell("pebble:rights"); out.push(asked.length);
store["ts.user_id"] = "ben"; tell("pebble:rights"); answers.shift()("Mika", false); await wait(); now();
out.push(asked[0]);
""")
    nobody = ["", False, '""']
    assert out == [
        0,
        ["Mika", True, '"Mika"'],
        1,
        ["Nova", True, '"Nova"'],
        nobody,
        3,
        nobody,
        "/v1/api/agent-name",
    ]


def test_it_comes_also_if_the_person_was_known_before() -> None:
    out = _run("""
A.followAgentName(async () => ({ ok: true, json: async () => ({ name: "Mika" }) }));
await wait(); out.push(A.agentName());
""")
    assert out == ["Mika"]


def test_a_chat_says_it() -> None:
    out = _run("""
const { InteractivePane: Pane } = await import("file://SHARED/interactive.js");
const pane = new Pane("ws");
doc.body.appendChild(pane.el);
pane.showEmptyState(); pane.addThinkingIndicator();
const now = () => out.push([pane.inputEl.placeholder.replace(/ \\(.*/, ""),
  pane.messagesEl.querySelector(".empty-state").textContent,
  pane.messagesEl.querySelector(".thinking-indicator").textContent]);
now(); A.setAgentName("$& Mika"); now(); A.setAgentName(""); now();
pane.composer.setBusy(true); A.setAgentName("Mika"); out.push(pane.inputEl.placeholder);
pane.composer.setBusy(false); out.push(pane.inputEl.placeholder.slice(0, 13));
""")
    usual = ["Type a message…", "Type a message to start", "Thinking"]
    assert out == [
        usual,
        ["Message $& Mika…", "Type a message to $& Mika to start", "$& Mika is thinking"],
        usual,
        "Queue a message… (!!! for urgent)",
        "Message Mika…",
    ]


def test_voice_mode_says_it_but_not_when_it_asks() -> None:
    out = _run("""
const { statusText } = await import("file://SHARED/voice.js");
for (const s of ["listening", "hearing", "thinking", "speaking", "approval", "muted"])
  out.push([statusText(s, ""), statusText(s, "Mika")]);
""")
    assert out == [
        ["Listening", "Mika is listening"],
        ["Listening", "Mika is listening"],
        ["Thinking…", "Mika is thinking…"],
        ["Tap to interrupt"] * 2,
        ["Needs your approval"] * 2,
        ["Microphone off"] * 2,
    ]


def test_the_other_lines_that_name_the_agent() -> None:
    """The coordinator, the start page and the live view take it from the same place."""
    page = (_ROOT / "console/static/coordinator/coordinator.js").read_text("utf-8")
    assert 'composer.setPlaceholder(`Message ${name || "the coordinator"}\\u2026`)' in page
    assert 'el.setAttribute("aria-label", name || "assistant")' in page
    start = (_ROOT / "console/static/app.js").read_text("utf-8")
    assert '`Ask ${agent ? agent + " " : ""}anything`' in start
    shell = (_SHARED / "shell.js").read_text("utf-8")
    assert shell.index("followAgentName(authFetch);") < shell.index("window.TS_APP.boot();")
    for name, count in {
        "live_view": 2,
        "browser_view": 2,
        "preview": 1,
        "composer_queue": 1,
    }.items():
        code = (_SHARED / f"{name}.js").read_text("utf-8")
        assert len(re.findall(r'(?:agentName\(\)|name) \|\| "[Tt]he a', code)) == count, name


_LOOKS = """
globalThis.themeChoice = () => ""; globalThis.setThemeChoice = () => {};
window.TS_SHELL.sideMenuOpen = () => true;
const heardNames = []; window.TS_AGENT = { set: (n) => heardNames.push(n) };
"""
_NAME = "/v1/api/agent-name"
_STATE = {"ok": True, "name": "Mika", "default": "pebble", "max_length": 30, "may_change": True}


def _general(tmp_path: Path, steps: str = "", **more: Any) -> dict[str, Any]:
    looks = tmp_path / "looks.js"
    looks.write_text(_LOOKS)
    return open_page(
        looks,
        "general",
        steps + "; out.names = heardNames;",
        rights="",
        replies={_NAME: _STATE},
        **more,
    )


def test_the_setting(tmp_path: Path) -> None:
    out = _general(
        tmp_path,
        'out.was = named("Agent name").value; await set("Agent name", " Nova "); await press("Save");',
    )
    assert out["was"] == "Mika" and out["sent"] == [["PUT", _NAME, {"name": " Nova "}]]
    # What the server made of it counts, at once in the open chats.
    assert out["names"] == ["Mika"] and out["said"] == ["Saved"]
    assert (
        "up to 30 characters. Empty: pebble." in out["text"]
        and "For this browser only." in out["text"]
    )


def test_who_only_reads_sees_that_at_once(tmp_path: Path) -> None:
    steps = 'out.off = named("Agent name").disabled; out.was = named("Agent name").value'
    _STATE["may_change"] = False
    try:
        out = _general(tmp_path, steps)
    finally:
        _STATE["may_change"] = True
    assert out["off"] is True and out["was"] == "Mika"
    assert "for reading only" in out["text"] and "|Save" not in out["text"]


def test_a_refused_name_stays_in_the_field(tmp_path: Path) -> None:
    steps = 'await set("Agent name", "[x]"); await press("Save"); out.kept = named("Agent name").value; out.bad = named("Agent name").attrs["aria-invalid"]'
    out = _general(tmp_path, steps, refuse="PUT")
    assert out["kept"] == "[x]" and out["bad"] == "true" and "No, not this" in out["text"]
    assert out["names"] == [] and out["said"] == []


def test_the_rest_of_the_page_is_there_without_it(tmp_path: Path) -> None:
    out = _general(tmp_path, refuse=_NAME)
    assert "Appearance" in out["text"] and "Could not load the name of your agent" in out["text"]
