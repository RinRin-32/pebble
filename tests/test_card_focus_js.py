"""A new approval card never takes the keys from somebody who types, run under node."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent

_SETUP = """
import { installFakeDom, FakeElement } from "file://ROOT/tests/_fake_dom.mjs";
const doc = installFakeDom();
doc.getElementById = () => null;
doc.activeElement = doc.body;
FakeElement.prototype.focus = function () { if (!this.disabled) doc.activeElement = this; };
FakeElement.prototype.blur = function () { doc.activeElement = doc.body; };
FakeElement.prototype.setSelectionRange = function () {};
FakeElement.prototype.getContext = () => ({ drawImage() {} });
globalThis.sessionStorage = globalThis.localStorage = { getItem: () => null, setItem() {}, removeItem() {} };
globalThis.matchMedia = () => ({ matches: false, addEventListener() {} });
globalThis.location = { href: "https://pebble.example/" };
globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} };
const seen = [], sockets = [];
globalThis.IntersectionObserver = class { constructor(cb) { this.cb = cb; seen.push(this); } observe() {} };
globalThis.WebSocket = class {
  constructor() { this.readyState = 1; sockets.push(this); }
  send() {} close() {}
};
const heard = {};
globalThis.addEventListener = (type, fn) => (heard[type] ||= []).push(fn);
globalThis.dispatchEvent = (e) => (heard[e.type] || []).forEach((fn) => fn(e));
globalThis.EventSource = class { close() {} addEventListener() {} };
globalThis.MutationObserver = class { observe() {} disconnect() {} };
let now = 0;
globalThis.performance = { now: () => now };
globalThis.fetch = async () => ({ status: 200, ok: true, headers: new Map(), json: async () => ({}) });
const { InteractivePane: Pane, createInteractivePane } = await import("file://ROOT/pebble/shared_static/interactive.js");
const { BrowserView } = await import("file://ROOT/pebble/shared_static/browser_view.js");
function eq(a, b, m) { if (a !== b) throw new Error(m + ": " + String(a) + " is not " + String(b)); }
const tick = () => new Promise((r) => setTimeout(r, 5));

const pane = new Pane("ws");
doc.body.appendChild(pane.el);
const box = pane.inputEl;
const answers = [];
const resolve = pane.resolveApproval;
pane.resolveApproval = function (yes, always, text, skip, id) {
  answers.push([yes, text].join());
  return resolve.call(this, yes, always, text, skip, id);
};
async function card(id = "c1") {
  const items = [{ call_id: id, func_name: "bash", header: "bash", preview: "rm", needs_approval: true, approval_label: "bash" }];
  pane.showInlineToolBlock(items, false, null, id);
  await tick();
  return pane.approvalCycles.get(id).blockEls[0].querySelector(".conv-feedback");
}
function press(key, more = {}) {
  const e = { type: "keydown", key, target: doc.activeElement, ...more };
  for (let n = doc.activeElement; n; n = n.parentElement) n.dispatchEvent(e);
  return e;
}
// The side panel's view, beside the pane, with the browser taken over.
function browser(held = true) {
  const view = new BrowserView();
  doc.body.appendChild(view.root);
  view.show({ base: "", wsId: "other" });
  seen.at(-1).cb([{ isIntersecting: true }]);
  const say = (m) => sockets.at(-1).onmessage({ data: JSON.stringify(m) });
  say({ type: "owner" });
  say({ type: "page", url: "https://a.example/" });
  if (held) say({ type: "held", on: true, ready: true });
  return { view, say, field: view.input.field };
}
"""

CASES = {
    "the browser opens the window by itself": """
const used = (p, id) => { p.showInlineToolBlock([{ call_id: id, func_name: "browser", header: "browser", preview: "" }], true); return p._live.form; };
eq(pane._live.form, "none", "not before");
eq(used(pane, "b1"), "small", "opened, here without room for more");
localStorage.getItem = () => '{"form":"side"}';
const asked = [];
window.TS_SHELL = { hasSide: () => true, openBrowser: (ctx, auto) => { asked.push([ctx.wsId, auto].join()); return "shown"; } };
const open = (id, focused) => {
  const root = doc.createElement("div");
  doc.body.appendChild(root);
  const ctl = createInteractivePane(root, id, {});
  if (focused) ctl.connect();
  used(ctl.pane, id);
  return ctl.pane._live;
};
eq(open("behind", false).form, "closed", "a chat behind only offers it");
eq(asked.length, 0, "and leaves the side panel alone");
eq(open("front", true).form, "none", "the one in front");
eq(asked.join("|"), "front,true", "opens the side panel");
""",
    "typing into the browser": """
const { field } = browser();
field.focus();
const feedback = await card();
eq(doc.activeElement, field, "the rest of the password goes to the page");
now = 5000;
press("Enter");
eq(answers.length, 0, "and its Enter approves nothing");
pane.resolveApproval(true, false, "", true, "c1");
eq(doc.activeElement, field, "a card that another tab answers leaves it too");
""",
    "holding the browser, the focus elsewhere": """
const { say } = browser();
await card();
eq(doc.activeElement, doc.body, "not moved");
say({ type: "held", on: false, ready: false });
pane.resolveApproval(true, false, "", true, "c1");
eq(doc.activeElement, box, "after the hand back it moves again");
""",
    "a button of the live window": """
pane._live.smallBtn.focus();
await card();
eq(doc.activeElement, pane._live.smallBtn, "keeps it");
""",
    "signing out and in": """
const { showLogin } = await import("file://ROOT/pebble/shared_static/auth.js");
const ctl = createInteractivePane(doc.createElement("div"), "mine", {});
const live = ctl.pane._live;
for (const next of [() => { doc.getElementById = () => doc.createElement("div"); try { showLogin(); } catch { /* no real page */ } }, () => ctl.onLogin()]) {
  live.use("computer");
  live.chat.computer.shot = { app: "Notes" };
  next();
  eq([live.form, live.chat.computer.shot].join(), "none,", "closed and empty");
}
""",
    "a takeover that ends by itself": """
for (const [n, end] of [{ type: "held", on: false, ready: false }, { type: "closed" }].entries()) {
  const { view, say, field } = browser();
  field.focus();
  say(end);
  eq(doc.activeElement, view.root, "stays in the live view");
  await card("c" + n);
  now += 5000;
  for (const key of ["x", "y", "Enter"]) press(key);
  eq(answers.length, 0, "nothing approved");
  eq(doc.activeElement, view.root, "also when a card arrives");
  pane.resolveApproval(false, false, "", true, "c" + n);
  answers.length = 0;
}
""",
    "a takeover that ends while the person is elsewhere": """
const { say, field } = browser();
field.focus();
box.focus();
say({ type: "held", on: false, ready: false });
eq(doc.activeElement, box, "is no reason to move");
""",
    "about to take over": """
const { view } = browser(false);
view.takeBtn.focus();
await card();
eq(doc.activeElement, view.takeBtn, "a button in the live view keeps it");
""",
    "typing a message": """
box.focus();
box.value = "wait, not th";
await card();
eq(doc.activeElement, box, "stays");
eq(box.disabled, false, "and still takes letters");
eq(pane.sendBtn.disabled, true, "sent later");
now = 5000;
for (const key of ["y", "a", "n", "Enter", "Escape"]) press(key);
eq(answers.length, 0, "no letter is an answer");
""",
    "an empty message box": """
box.focus();
const feedback = await card();
eq(doc.activeElement, feedback, "the card may have it");
eq(box.disabled, true, "as before");
""",
    "typing in another field": """
const search = doc.createElement("input");
doc.body.appendChild(search);
search.focus();
await card();
eq(doc.activeElement, search, "stays");
""",
    "the first moment": """
const feedback = await card();
eq(doc.activeElement, feedback, "focused");
now = 499;
eq(press("Enter").defaultPrevented, true, "swallowed");
doc.activeElement = pane.el;
for (const key of ["y", "a", "n", "Enter"]) press(key);
eq(answers.length, 0, "nobody has read it");
now = 501;
press("y", { repeat: true });
eq(answers.length, 0, "a key held down since before");
feedback.focus();
feedback.value = "fine";
press("Enter", { isComposing: true });
eq(answers.length, 0, "Enter that ends a Japanese word");
press("Enter");
eq(answers.join("|"), "true,fine", "then it answers");
""",
    "Enter on Deny": """
await card();
now = 5000;
pane.el.querySelector(".conv-actions").querySelectorAll("button")[1].focus();
eq(press("Enter").defaultPrevented, undefined, "left to the button");
eq(answers.length, 0, "and never a yes");
""",
}


@pytest.mark.parametrize("body", CASES.values(), ids=CASES.keys())
def test_focus(tmp_path: Path, body: str) -> None:
    if shutil.which("node") is None:
        pytest.skip("node binary not available on PATH")
    script = tmp_path / "harness.mjs"
    script.write_text(
        (_SETUP + body).replace("ROOT", str(_ROOT)) + "\nconsole.log('OK');\nprocess.exit(0);\n",
        encoding="utf-8",
    )
    proc = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=20)
    assert proc.returncode == 0 and "OK" in proc.stdout, proc.stderr
