"""The settings page: who gets which entries, and how it opens and closes."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parent.parent / "pebble"
_PAGES = _ROOT / "console/static/settings_pages.js"
_ADMIN = _ROOT / "console/static/admin.js"
_FRAME = _ROOT / "shared_static/settings_frame.js"


def _node(source: str) -> Any:
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    run = subprocess.run(["node", "-e", source], capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def _menu() -> str:
    """The admin tabs and their rights, as admin.js has them."""
    admin = _ADMIN.read_text("utf-8")
    start = admin.index("const ADMIN_IA = [")
    end = admin.index("// The rail's Manage groups subscribe here")
    return admin[start:end]


def _pages(rights: str, steps: str) -> Any:
    return _node(
        f"""
        globalThis.window = globalThis;
        globalThis.sessionStorage = {{
          getItem: (k) => (k === "turnstone_permissions" ? {json.dumps(rights)} : null),
        }};
        {_menu()}
        window.TS_ADMIN = {{ meta: _adminTabMeta }};
        {_PAGES.read_text("utf-8")}
        const T = window.TS_SETTINGS;
        const ids = T.groups().map((g) => [g.title, g.pages.map((p) => p.id)]);
        console.log(JSON.stringify({steps}));
        """
    )


_OWN = ["general", "voice", "approvals", "devices", "github", "account"]


@pytest.mark.parametrize("rights", ["", "read", "read,write,approve"])
def test_without_admin_rights_there_is_no_administration(rights: str) -> None:
    assert _pages(rights, "ids") == [["", _OWN]]
    tabs = re.findall(r'tab: "([\w-]+)"', _menu())
    assert len(tabs) > 20
    asked = [*tabs, "users", "server", "everyones-voices", "nonsense"]
    assert _pages(rights, f"{json.dumps(asked)}.filter((id) => T.find(id))") == []


def test_an_entry_needs_its_own_right() -> None:
    assert _pages("read,admin.judge", "ids") == [["", _OWN], ["Administration", ["safety"]]]
    assert _pages("read,admin.judge", "T.find('users')") is None


def test_projects_alone_are_no_administration() -> None:
    assert _pages("read,project.read", "ids") == [["", _OWN], ["Agents", ["agents"]]]


def test_every_page_of_the_admin_area_has_an_entry() -> None:
    menu = _menu()
    rights = ",".join(sorted(set(re.findall(r'perm: "([\w.]+)"', menu))))
    tabs = re.findall(r'tab: "([\w-]+)"', menu)
    assert "null" not in menu.split("function")[0], "every admin tab needs a right"
    found = _pages(rights, f"{json.dumps(tabs)}.map((t) => [t, T.find(t)?.tabs?.[t]])")
    assert [t for t, label in found if not label] == []


def _frame(steps: str, *, phone: bool = False, address: str = "") -> Any:
    """Runs the steps on a frame that draws nothing."""
    frame = re.sub(r"^export ", "", _FRAME.read_text("utf-8"), flags=re.M)
    return _node(
        f"""
        const entries = [{{ state: {{ view: "home" }}, url: {json.dumps(address)} }}];
        let at = 0;
        const log = [];
        globalThis.location = {{ pathname: "/", search: "",
          get hash() {{ return entries[at].url.replace("/x", ""); }} }};
        const nextPop = [];
        globalThis.history = {{
          get state() {{ return entries[at].state; }},
          pushState(state, _, url) {{ entries.splice(++at, 99, {{ state, url }}); }},
          replaceState(state, _, url) {{ entries[at] = {{ state, url: url === "/" ? "" : url }}; }},
          go(n) {{ nextPop.push(n); }}, back() {{ nextPop.push(-1); }},
        }};
        {frame}
        const known = ["general", "voice"];
        const f = Object.create(SettingsFrame.prototype);
        Object.assign(f, {{ phone: {{ matches: {json.dumps(phone)} }}, depth: 0, after: null,
          page: null }});
        f.show = (id, depth) => {{
          f.page = known.includes(id) ? id : id || !f.phone.matches ? "general" : "";
          f.depth = depth;
        }};
        f.hide = () => {{ f.page = null; f.depth = 0; }};
        // The browser goes back only after the running code is done.
        const settle = () => {{
          while (nextPop.length) {{
            at += nextPop.shift();
            log.push(f.onPopState(entries[at].state) ? "ours" : "app");
          }}
        }};
        const seen = () => [f.page, location.hash, at];
        const out = [];
        {steps}
        console.log(JSON.stringify(out));
        """
    )


def test_desktop_one_step_back_leaves_it() -> None:
    out = _frame(
        "f.open(); out.push(seen()); f.open('voice'); out.push(seen());"
        "history.back(); settle(); out.push(seen(), log);"
    )
    assert out == [["general", "#settings/general", 1], ["voice", "#settings/voice", 1]] + [
        [None, "", 0],
        ["ours"],
    ]


def test_phone_goes_from_a_page_to_the_list_and_out() -> None:
    out = _frame(
        "f.open(); f.open('voice'); out.push(seen()); f.toList(); settle(); out.push(seen());"
        "history.back(); settle(); out.push(seen());",
        phone=True,
    )
    assert out == [["voice", "#settings/voice", 2], ["", "#settings", 1], [None, "", 0]]


def test_what_follows_waits_until_the_address_is_back() -> None:
    out = _frame(
        "f.open(); f.open('voice');"
        "f.leave(() => { history.pushState({ view: 'home' }, '', ''); out.push(seen()); });"
        "out.push('left'); settle(); out.push(seen(), log);",
        phone=True,
    )
    assert out == ["left", [None, "", 1], [None, "", 1], ["ours"]]


def test_an_address_opens_its_page_and_closing_clears_it() -> None:
    out = _frame(
        "out.push(f.openFromAddress(), seen()); f.leave(); settle(); out.push(seen());",
        address="#settings/voice",
    )
    assert out == [True, ["voice", "#settings/voice", 0], [None, "", 0]]


@pytest.mark.parametrize("address", ["#settings/users", "#settings/nonsense"])
def test_an_address_one_may_not_open_shows_general(address: str) -> None:
    out = _frame("f.openFromAddress(); out.push(seen());", address=address)
    assert out == [["general", "#settings/general", 0]]


def test_the_app_keeps_its_own_steps_back() -> None:
    out = _frame("out.push(f.onPopState({ view: 'home' }), f.openFromAddress());")
    assert out == [False, False]
