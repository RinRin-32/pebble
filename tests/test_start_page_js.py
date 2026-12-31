"""The start page begins with Chat and keeps what somebody chose."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

_STATIC = Path(__file__).resolve().parent.parent / "pebble/console/static"


def _launcher(rights: str, steps: str) -> list[list[str]]:
    """Run the page's own code; `now()` notes the mode, the kind and the persona."""
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    app = (_STATIC / "app.js").read_text("utf-8")

    def part(start: str, end: str) -> str:
        at = app.index(start)
        return app[at : app.index(end, at)]

    source = f"""
        globalThis.window = globalThis;
        let rights = {json.dumps(rights)}, personas = null, asked = [];
        globalThis.sessionStorage = {{ getItem: () => rights }};
        const buttons = {{}};
        const el = (id) => (buttons[id] ??= {{ style: {{}}, on: {{}}, hidden: false,
          classList: {{ toggle() {{}} }}, setAttribute() {{}}, focus() {{}},
          addEventListener(k, f) {{ this.on[k] = f; }} }});
        globalThis.document = {{ getElementById: el }};
        let persona = "";
        const _homeCoordComposer = {{
          getOptionValue: () => persona, setOptionValue: (_, v) => (persona = v),
          setOptionChoices: () => (persona = ""), setPlaceholder() {{}}, setOptionFieldVisible() {{}},
        }};
        window.TurnstonePersonas = {{
          personasLoaded: () => personas !== null,
          personaChoices: (kind) => (kind === "interactive" ? personas || [] : ["lead"])
            .map((value) => ({{ value }})),
          defaultPersona: () => null,
          refreshPersonas: () => new Promise((done) => asked.push(done)),
        }};
        const out = [];
        const now = () => out.push([_launcherMode, _launcherKind, persona]);
        const arrive = async (...names) => {{
          personas = names; asked.splice(0).forEach((f) => f()); await null; await null;
        }};
        const click = (mode) => el("kind-" + mode).on.click();
        {part("function _hasCoordPermission(", chr(10) + "}")}
        }}
        {part("function _hasInteractivePermission(", "// Reflect the active kind")}
        {part("function _applyLauncherFields(", "// Populate the launcher's")}
        {part("function _wireLauncherToggle(", "// POST /v1/api/cluster")}
        {part("function _refreshAndPopulatePersonas(", "// Refresh the shared projects")}
        {part("function _refreshHomeComposerVisibility(", "function submitHomeCoord(")}
        {part("function _newChatMode(", "// Ctrl/Cmd+Enter")}
        _wireLauncherToggle();
        _refreshAndPopulatePersonas();
        _refreshHomeComposerVisibility();
        now();
        (async () => {{ {steps}; console.log(JSON.stringify(out)); }})();
    """
    run = subprocess.run(["node", "-e", source], capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr
    result: list[list[str]] = json.loads(run.stdout)
    return result


_ALL = "admin.coordinator,workstreams.create"
_CHAT = ["chat", "interactive", "chat"]


def test_it_begins_with_chat_and_does_not_jump() -> None:
    out = _launcher(_ALL, "await arrive('chat', 'engineer'); now()")
    assert [seen[:2] for seen in out] == [_CHAT[:2]] * 2 and out[-1] == _CHAT
    # The rights may come after everything else.
    late = (
        f"await arrive('chat'); now(); rights = '{_ALL}'; _refreshHomeComposerVisibility(); now()"
    )
    assert _launcher("", late)[-1] == _CHAT


def test_without_chat_it_is_interactive_then_coordinator() -> None:
    assert _launcher(_ALL, "await arrive('engineer'); now()")[-1][:2] == ["interactive"] * 2
    out = _launcher("admin.coordinator", "await arrive('chat'); now()")
    assert [seen[0] for seen in out] == ["coordinator"] * 2


@pytest.mark.parametrize("mode", ["coordinator", "interactive", "dispatcher"])
def test_a_choice_stays_until_a_new_chat(mode: str) -> None:
    steps = f"""
        click('{mode}'); await arrive('chat', 'dispatcher'); now();
        _refreshAndPopulatePersonas(); await arrive('chat', 'dispatcher');
        _refreshHomeComposerVisibility(); now();
        _newChatMode(); now();
    """
    out = _launcher(_ALL, steps)
    assert [seen[0] for seen in out] == ["chat", mode, mode, "chat"] and out[-1] == _CHAT


def test_a_choice_goes_with_its_right() -> None:
    steps = """
        await arrive('chat'); click('coordinator'); now();
        rights = 'workstreams.create'; _refreshHomeComposerVisibility(); now();
    """
    assert _launcher(_ALL, steps)[1:] == [["coordinator", "coordinator", ""], _CHAT]


def test_the_page_itself_begins_with_chat() -> None:
    html = (_STATIC / "index.html").read_text("utf-8")
    kinds = html[html.index('id="launcher-kinds"') : html.index('id="home-coord-composer')]
    chosen = re.findall(r'id="kind-(\w+)"[^>]*aria-checked="true"', kinds)
    assert chosen == ["chat"]
