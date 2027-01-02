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
_FRAME = _ROOT / "shared_static/settings_frame.js"
_RAIL = _ROOT / "shared_static/rail.js"
_AUTH = _ROOT / "shared_static/auth.js"


def _node(source: str) -> Any:
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    # Not as an argument: Linux takes no single one above 128 KB.
    # Strict, as the pages' own files are: a name nobody declares is an error.
    source = '"use strict";\n' + source
    run = subprocess.run(["node", "-"], input=source, capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


# Which right each page needs, written out: a change in the page has to be meant.
_RIGHTS = {
    "users": "admin.users",
    "tokens": "admin.users",
    "channels": "admin.users",
    "coding-jobs": "admin.users",
    "knowledge": "admin.users",
    "skills-graph": "admin.users",
    "schedules": "admin.schedules",
    "watches": "admin.watches",
    "projects": "project.read",
    "personas": "persona.read",
    "roles": "admin.roles",
    "policies": "admin.policies",
    "prompt-policies": "admin.prompt_policies",
    "judge": "admin.judge",
    "skills": "admin.skills",
    "mcp": "admin.mcp",
    "usage": "admin.usage",
    "audit": "admin.audit",
    "memories": "admin.memories",
    "models": "admin.models",
    "node-metadata": "admin.nodes",
    "settings": "admin.settings",
    "tls": "admin.settings",
}


def _pages(rights: str, steps: str, before: str = "") -> Any:
    return _node(
        f"""
        globalThis.window = globalThis;
        {before}
        globalThis.sessionStorage = {{
          getItem: (k) => (k === "turnstone_permissions" ? {json.dumps(rights)} : null),
        }};
        {_PAGES.read_text("utf-8")}
        const T = window.TS_SETTINGS;
        const ids = T.groups().map((g) => [g.title, g.pages.map((p) => p.id)]);
        console.log(JSON.stringify({steps}));
        """
    )


_OWN = ["general", "voice", "approvals", "devices", "browser-logins", "github", "account"]


@pytest.mark.parametrize("rights", ["", "read", "read,write,approve"])
def test_without_admin_rights_there_is_no_administration(rights: str) -> None:
    assert _pages(rights, "ids") == [["", _OWN]]
    tabs = list(_RIGHTS)
    assert len(tabs) > 20
    asked = [*tabs, "users", "server", "everyones-voices", "nonsense"]
    assert _pages(rights, f"{json.dumps(asked)}.filter((id) => T.find(id))") == []


def test_every_admin_tab_is_reached_through_the_settings() -> None:
    """There is no other way to them, and the old names still lead there."""
    tabs = list(_RIGHTS)
    found = _pages(
        ",".join(_RIGHTS.values()), f"{json.dumps(tabs)}.map((id) => T.find(id)?.tabs?.[id] || id)"
    )
    assert len(tabs) > 20 and not set(tabs) & set(found)
    shell = (_ROOT / "shared_static/shell.js").read_text("utf-8")
    assert 'manageSec = window.TS_SETTINGS ? null : section("Manage"' in shell


def test_each_tab_opens_with_its_right_and_with_no_other() -> None:
    # Personas also need an administration right or "approve", as on the server.
    for right in sorted(set(_RIGHTS.values())):
        found = _pages(
            f"approve,{right}", f"{json.dumps(list(_RIGHTS))}.filter((id) => T.find(id))"
        )
        assert found == [tab for tab, needs in _RIGHTS.items() if needs == right], right


def test_nothing_of_the_old_admin_screens_is_left() -> None:
    static = _ROOT / "console/static"
    index = (static / "index.html").read_text("utf-8")
    assert not (static / "admin.js").exists() and not (static / "governance.js").exists()
    for old in ("view-admin", "admin-btn", "admin.js", "governance.js"):
        assert old not in index, old
    for page in static.glob("*.js"):
        code = page.read_text("utf-8")
        assert "TS_ADMIN" not in code and "showAdmin" not in code, page.name


def test_an_entry_needs_its_own_right() -> None:
    assert _pages("read,admin.judge", "ids") == [["", _OWN], ["Administration", ["safety"]]]
    assert _pages("read,admin.judge", "T.find('users')") is None


def test_projects_alone_are_no_administration() -> None:
    assert _pages("read,project.read", "ids") == [["", _OWN], ["Agents", ["agents"]]]


def test_every_tab_of_an_entry_has_a_right() -> None:
    code = _PAGES.read_text("utf-8")
    entries = code[code.index("const ADMIN = [") :]
    entries = entries[: entries.index("\n  ];")]
    tabs = [
        name
        for block in re.findall(r"tabs: \{(.*?)\}", entries, flags=re.S)
        for name in re.findall(r'"?([\w-]+)"?: "', block)
    ]
    assert sorted(tabs) == sorted(_RIGHTS)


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
        const known = ["general", "voice", "users", "user-ben", "tokens-ben"];
        const f = Object.create(SettingsFrame.prototype);
        Object.assign(f, {{ phone: {{ matches: {json.dumps(phone)} }}, depth: 0, after: null,
          page: null, content: {{ find: (id) => ({{ parent: {{ "user-ben": "users",
            "tokens-ben": "tokens" }}[id] }}) }} }});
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


def test_desktop_one_step_back_from_a_person_is_the_list() -> None:
    out = _frame(
        "f.open('users'); f.open('user-ben'); out.push(seen());"
        "history.back(); settle(); out.push(seen()); history.back(); settle(); out.push(seen());"
    )
    assert out == [["user-ben", "#settings/user-ben", 2], ["users", "#settings/users", 1]] + [
        [None, "", 0]
    ]


@pytest.mark.parametrize("phone", [False, True])
def test_the_way_up_from_a_person_takes_that_step_back(phone: bool) -> None:
    """Else each visit would leave one more step behind."""
    steps = "f.open('users'); f.open('user-ben'); f.open('users'); settle(); out.push(seen());"
    out = _frame(steps, phone=phone)
    assert out == [["users", "#settings/users", 1]]


def test_from_one_page_of_a_person_to_another_and_back() -> None:
    out = _frame(
        "f.open('users'); f.open('user-ben'); f.open('tokens-ben'); out.push(seen());"
        "history.back(); settle(); out.push(seen()); f.leave(); settle(); out.push(seen());"
    )
    assert out == [["tokens-ben", "#settings/tokens-ben", 3]] + [
        ["user-ben", "#settings/user-ben", 2],
        [None, "", 0],
    ]


def test_closing_a_person_opened_by_the_address_clears_it() -> None:
    out = _frame(
        "f.openFromAddress(); f.open('user-ben'); f.leave(); settle(); out.push(seen());",
        address="#settings/users",
    )
    assert out == [[None, "", 0]]


def test_the_way_up_still_works_after_a_reload() -> None:
    out = _frame(
        "f.open('users'); f.open('user-ben'); f.page = null; f.openFromAddress();"
        "f.open('users'); settle(); out.push(seen());"
    )
    assert out == [["users", "#settings/users", 1]]


def test_phone_goes_from_a_page_to_the_list_and_out() -> None:
    out = _frame(
        "f.open(); f.open('voice'); out.push(seen()); f.toList(); settle(); out.push(seen());"
        "history.back(); settle(); out.push(seen());",
        phone=True,
    )
    assert out == [["voice", "#settings/voice", 2], ["", "#settings", 1], [None, "", 0]]


@pytest.mark.parametrize("page", ["voice", "user-ben"])
def test_turning_a_phone_keeps_the_page(page: str) -> None:
    """What is typed there would be lost."""
    frame = re.sub(r"^export ", "", _FRAME.read_text("utf-8"), flags=re.M)
    out = _node(
        f"""
        globalThis.window = globalThis;
        {_DOM}
        El.prototype.contains = () => false;
        const width = new El("media");
        width.matches = true;
        globalThis.matchMedia = () => width;
        globalThis.location = {{ pathname: "/", search: "" }};
        globalThis.history = {{ state: {{}}, pushState() {{}}, replaceState() {{}} }};
        {frame}
        const pages = ["general", "voice", "users"].map((id) => ({{ id, label: id }}));
        pages.push({{ id: "user-ben", label: "Ben", parent: "users" }});
        for (const p of pages) p.render = (root) => root.append(new El("input"));
        const f = new SettingsFrame({{ find: (id) => pages.find((p) => p.id === id),
          groups: () => [{{ title: "", pages: pages.slice(0, 3) }}] }}, {{ dock: new El("div") }});
        const input = () => f.main.all().find((e) => e.tag === "input");
        const marked = () =>
          f.side.all().filter((e) => e.attrs["aria-current"]).map((e) => e.dataset.page);
        f.open({json.dumps(page)});
        const typed = input(), menu = f.side.lastChild, out = [];
        for (const phone of [false, true]) {{
          width.matches = phone;
          width.on.change();
          out.push(input() === typed && f.side.lastChild !== menu, marked());
        }}
        f.show("", 1);
        out.push(f.page);
        width.matches = false;
        width.on.change();
        console.log(JSON.stringify([...out, f.page]));
        """
    )
    mark = ["users" if page == "user-ben" else page]
    assert out == [True, mark, True, mark, "", "general"]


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


@pytest.mark.parametrize("address", ["#settings/roles", "#settings/nonsense"])
def test_an_address_one_may_not_open_shows_general(address: str) -> None:
    out = _frame("f.openFromAddress(); out.push(seen());", address=address)
    assert out == [["general", "#settings/general", 0]]


def test_the_app_keeps_its_own_steps_back() -> None:
    out = _frame("out.push(f.onPopState({ view: 'home' }), f.openFromAddress());")
    assert out == [False, False]


def test_only_an_admin_right_makes_an_administrator() -> None:
    shown = "(() => { let out; const r = { append: (c) => (out = c) };"
    shown += "T.find('account').render(r); return out.text(); })()"
    for rights, word in (("read,project.read", "Member"), ("read,admin.judge", "Administrator")):
        assert word in _pages(rights, shown, before=_DOM)


# Just enough of a page.
_DOM = """
const listeners = {};
globalThis.addEventListener = (k, f) => (listeners[k] ??= []).push(f);
const fire = (k) => listeners[k].forEach((f) => f());
class El {
  constructor(tag) {
    Object.assign(this, { tag, kids: [], on: {}, dataset: {}, attrs: {}, own: "", value: "" });
    this.classList = { add() {} };
  }
  set textContent(t) { this.own = t; this.kids = []; }
  get textContent() { return this.own; }
  append(...k) { this.kids.push(...k); }
  replaceChildren(...k) { this.own = ""; this.kids = k; }
  insertBefore(k, next) { this.kids.splice(this.kids.indexOf(next), 0, k); }
  get firstChild() { return this.kids[0]; }
  get lastChild() { return this.kids[this.kids.length - 1]; }
  get childElementCount() { return this.kids.length; }
  setAttribute(k, v) { this.attrs[k] = v; }
  getAttribute(k) { return this.attrs[k]; }
  addEventListener(k, f) { this.on[k] = f; }
  all() { return [this, ...this.kids.flatMap((k) => (k.all ? k.all() : []))]; }
  text() { return this.all().map((e) => e.own).join("|"); }
  querySelector(q) {
    const page = /data-page="(.*)"/.exec(q)[1];
    return this.all().find((e) => e.dataset.page === page) || null;
  }
  showModal() { this.open = true; }
  close() { this.open = false; this.on.close?.(); }
  focus() {}
  remove() { document.body.kids = document.body.kids.filter((k) => k !== this); }
}
globalThis.document = {
  createElement: (t) => new El(t), createElementNS: (_, t) => new El(t), body: new El("body"),
};
"""


def test_a_yes_to_a_far_reaching_token_is_for_that_token_only() -> None:
    sent = _node(
        f"""
        globalThis.window = globalThis;
        {_DOM}
        globalThis.sessionStorage = {{ getItem: () => "read,write" }};
        const sent = [];
        globalThis.showToast = () => {{}};
        globalThis.authFetch = async (url, o) => {{
          if (o.method === "GET")
            return {{ ok: true, json: async () => ({{ linked: false, host: "github.com",
              storage_ready: true }}) }};
          const body = JSON.parse(o.body);
          sent.push([body.token, body.accept_wide_scopes]);
          return {{ ok: false, json: async () => ({{ wide_scopes: ["delete_repo"] }}) }};
        }};
        {_PAGES.read_text("utf-8")}
        const wait = () => new Promise((done) => setTimeout(done, 5));
        (async () => {{
          const root = new El("div");
          TS_SETTINGS.find("github").render(root);
          await wait();
          const form = root.all().find((e) => e.tag === "form");
          const input = root.all().find((e) => e.tag === "input");
          const save = async (token) => {{
            if (token) {{ input.value = token; input.on.input(); }}
            form.on.submit({{ preventDefault() {{}} }});
            await wait();
          }};
          await save("one");
          await save();
          await save("two");
          console.log(JSON.stringify(sent));
        }})();
        """
    )
    assert sent == [["one", False], ["one", True], ["two", False]]


@pytest.mark.parametrize("linked", [True, False])
def test_who_may_only_read_gets_no_form(linked: bool) -> None:
    text, tags = _node(
        f"""
        globalThis.window = globalThis;
        {_DOM}
        globalThis.sessionStorage = {{ getItem: () => "read" }};
        globalThis.authFetch = async () => ({{ ok: true, json: async () => ({{
          linked: {json.dumps(linked)}, host: "github.com", login: "octo", hint: "1234",
          updated: "", storage_ready: true }}) }});
        {_PAGES.read_text("utf-8")}
        const root = new El("div");
        TS_SETTINGS.find("github").render(root);
        setTimeout(() => console.log(JSON.stringify(
          [root.text(), root.all().map((e) => e.tag)])), 5);
        """
    )
    assert "may only read" in text and ("octo" in text) == linked
    assert not {"form", "input", "button"} & set(tags)


def _real_frame(steps: str) -> Any:
    frame = re.sub(r"^export ", "", _FRAME.read_text("utf-8"), flags=re.M)
    return _node(
        f"""
        globalThis.window = globalThis;
        {_DOM}
        globalThis.matchMedia = () => ({{ matches: false, addEventListener() {{}} }});
        globalThis.location = {{ pathname: "/", search: "", hash: "" }};
        globalThis.history = {{ pushState() {{}}, replaceState() {{}}, go() {{}} }};
        {frame}
        const page = {{ id: "general", label: "General", icon: "", lead: "",
          render: (root) => root.append(new El("input")) }};
        const content = {{ groups: () => [{{ title: "", pages: [page] }}], find: () => page }};
        const f = new SettingsFrame(content, {{ dock: new El("div"), signOut() {{}} }});
        const out = [];
        const seen = () => out.push([f.dialog.open, f.main.kids.length]);
        {steps}
        console.log(JSON.stringify(out));
        """
    )


def test_closing_leaves_nothing_typed_behind() -> None:
    assert _real_frame("f.open(); seen(); f.leave(); seen();") == [[True, 1], [False, 0]]


@pytest.mark.parametrize("what", ["keydown", "pointerdown"])
def test_just_opened_no_entry_wears_a_focus_ring(what: str) -> None:
    """It comes with the first key, and is away again after the next opening."""
    fresh = "out.push('fresh' in f.dialog.dataset);"
    steps = f"f.open(); {fresh} f.dialog.on.{what}(); {fresh} f.show('general', 1); {fresh}"
    again = f"f.leave(); f.after = null; f.open(); {fresh}"
    assert _real_frame(steps + again) == [True, False, False, True]
    css = (_ROOT / "shared_static/settings.css").read_text("utf-8")
    assert re.search(r"\.settings\[data-fresh\] :focus-visible \{\s*outline: none;", css)


def test_signing_out_closes_it() -> None:
    out = _real_frame("f.open(); fire('pebble:signed-out'); seen();")
    assert out == [[False, 0]]


def test_it_opens_again_after_signing_out_while_it_closed() -> None:
    out = _real_frame("f.open(); f.leave(); fire('pebble:signed-out'); f.open(); seen();")
    assert out == [[True, 1]]


def _menu_follows(steps: str) -> Any:
    rail = _RAIL.read_text("utf-8")
    start = rail.index("export function followRights(")
    follow = rail[start + len("export ") : rail.index("/**", start)]
    return _node(
        f"""
        globalThis.window = globalThis;
        {_DOM}
        let rights = null;
        globalThis.sessionStorage = {{ getItem: () => rights }};
        window.TS_ADMIN = {{ isTabAllowed: (t) => (rights || "").split(",").includes(t),
          getActiveTab: () => "users" }};
        const mountManage = (root) => {{
          root.replaceChildren(...(rights || "").split(",").filter(Boolean).map(() => new El("g")));
        }};
        let pane = {{ id: "admin" }};
        const pm = {{ getPane: () => pane, close: () => (pane = null) }};
        const label = new El("div"), root = Object.assign(new El("div"), {{ previousElementSibling: label }});
        const out = [];
        const seen = () => out.push([root.kids.length, label.hidden, Boolean(pane)]);
        {follow}
        followRights(root, pm);
        seen();
        {steps}
        console.log(JSON.stringify(out));
        """
    )


_ANN = "rights = 'users,roles'; fire('pebble:rights'); seen();"


def test_the_menu_waits_for_rights_and_keeps_an_admins_page() -> None:
    assert _menu_follows(_ANN) == [[0, True, True], [2, False, True]]


def test_signing_out_takes_the_admin_page_and_the_menu_away() -> None:
    out = _menu_follows(_ANN + "fire('pebble:signed-out'); seen();")
    assert out[-1] == [0, True, False]
    # The same person again gets the menu back.
    out = _menu_follows(_ANN + "fire('pebble:signed-out'); fire('pebble:rights'); seen();")
    assert out[-1] == [2, False, False]


def test_other_rights_take_an_open_page_away() -> None:
    out = _menu_follows(_ANN + "rights = 'projects'; fire('pebble:rights'); seen();")
    assert out[-1] == [1, False, False]


def test_auth_forgets_the_rights_and_tells_the_menu() -> None:
    auth = _AUTH.read_text("utf-8")
    login = auth[auth.index("export function showLogin(") :]
    login = login[: login.index("// Check auth status")]
    assert login.index("pebble:signed-out") < login.index("_storePermissions(null);")
    store = auth[auth.index("function _storePermissions(") :]
    assert 'new Event("pebble:rights")' in store[: store.index("\n}\n")]


def _logins(presses: list[str], rights: str = "read,write", failing: str = "") -> Any:
    """What the page shows first, what it sends, and what it shows after *presses*."""
    logins = (_ROOT / "console/static/browser_logins.js").read_text("utf-8")
    return _node(
        f"""
        globalThis.window = globalThis;
        {_DOM}
        globalThis.sessionStorage = {{ getItem: () => {json.dumps(rights)} }};
        const sent = [], toasts = [];
        globalThis.showToast = (text) => toasts.push(text);
        const sites = ["a.example", "b.example"].map((site) => ({{ site, saved: 1 }}));
        globalThis.authFetch = async (_, o) => {{
          sent.push(o.body ? JSON.parse(o.body) : o.method);
          const left = o.body ? sites.slice(1) : sites;
          return {{ ok: o.method !== {json.dumps(failing)},
            json: async () => ({{ on: true, sites: left }}) }};
        }};
        {_PAGES.read_text("utf-8")}
        {logins}
        const wait = () => new Promise((done) => setTimeout(done, 5));
        (async () => {{
          const root = new El("div");
          TS_SETTINGS.find("browser-logins").render(root);
          await wait();
          const first = root.text();
          for (const name of {json.dumps(presses)}) {{
            root.all().find((e) => (e.attrs["aria-label"] || e.own) === name).on.click();
            await wait();
          }}
          console.log(JSON.stringify([first, sent, root.text(), toasts]));
        }})();
        """
    )


def test_browser_logins_forget_and_switch_off() -> None:
    first, sent, then, _ = _logins(["Forget: a.example", "Switch off and forget all"])
    assert "a.example" in first and "b.example" in first and "a.example" not in then
    assert sent == ["GET", {"action": "forget", "site": "a.example"}, {"action": "off"}]


def test_browser_logins_only_to_look_at_for_who_may_only_read() -> None:
    first = _logins([], rights="read")[0]
    assert "a.example" in first and "may only read" in first
    assert "Forget" not in first and "Switch off" not in first


def test_browser_logins_are_read_again_after_a_failed_change() -> None:
    _, sent, then, toasts = _logins(["Forget: a.example"], failing="POST")
    assert sent[-1] == "GET" and "a.example" in then
    assert toasts == ["Could not change this"]


def test_browser_logins_say_when_the_browser_is_not_reachable() -> None:
    assert "The browser is not reachable." in _logins([], failing="GET")[0]


def test_each_settings_page_has_its_script() -> None:
    html = (_ROOT / "console/static/index.html").read_text("utf-8")
    scripts = re.findall(r'<script src="/static/(\w+\.js)"', html)
    after = scripts[scripts.index("settings_pages.js") + 1 :]
    code = "".join((_ROOT / "console/static" / name).read_text("utf-8") for name in after)
    pages = _PAGES.read_text("utf-8")
    loaders = re.findall(
        r"window\.(load\w+)\(root|\": \"(load\w+)\"|\w: \"(load\w+)\"|window\.(\w+Page)[(,\]]",
        pages,
    )
    loaders = ["".join(found) for found in loaders]
    assert "loadPeople" in loaders and "rolePage" in loaders
    assert "loadBrowserLogins" in loaders
    assert [name for name in loaders if f"window.{name} = " not in code] == []
