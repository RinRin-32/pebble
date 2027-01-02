"""The window that shows what the agent sees (live_view.js, computer_view.js)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

SHARED = Path(__file__).parent.parent / "pebble" / "shared_static"

HARNESS = """
import { installFakeDom, FakeElement } from "%(dom)s";
const doc = installFakeDom();
doc.addEventListener = () => {};
doc.getElementById = () => null;
const heard = new Set();
globalThis.window = { addEventListener: (_, fn) => heard.add(fn), removeEventListener: (_, fn) => heard.delete(fn) };
const signOut = () => heard.forEach((fn) => fn());
globalThis.location = { href: "https://pebble.example/" };
globalThis.matchMedia = () => ({ matches: false });
globalThis.WebSocket = class { close() {} send() {} };
const looks = new Map(); // element -> on screen or not
globalThis.IntersectionObserver = class { constructor(cb) { this.cb = cb; } observe(el) { looks.set(el, (on) => this.cb([{ isIntersecting: on }])); } };
globalThis.MutationObserver = class { constructor(cb) { stops.push(cb); } observe() {} disconnect() {} };
const stops = [], resizers = [];
globalThis.ResizeObserver = class {
  constructor(cb) { this.cb = cb; this.on = new Set(); resizers.push(this); }
  observe(el) { this.on.add(el); } unobserve(el) { this.on.delete(el); } disconnect() { this.on.clear(); }
};
const store = () => { const m = new Map(); return { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => m.set(k, String(v)) }; };
globalThis.localStorage = store(); globalThis.sessionStorage = store();
sessionStorage.setItem("ts.user_id", "ann");
FakeElement.prototype.blur = function () {};
FakeElement.prototype.setSelectionRange = function () {};
FakeElement.prototype.getContext = () => ({ drawImage() {} });
Object.defineProperty(FakeElement.prototype, "open", { get() { return this.hasAttribute("open"); } });
FakeElement.prototype.showModal = function () {
  if (this.open) throw new Error("already open"); this.setAttribute("open", ""); this.modal = true;
};
FakeElement.prototype.close = function () { this.removeAttribute("open"); this.modal = false; this.dispatchEvent({ type: "close" }); };
let answers = [], asked = [];
globalThis.fetch = async (url) => { const own = String(url).endsWith("/computer"); if (own) asked.push(String(url));
  const a = (own && answers.shift()) || { status: 404 };
  return { status: a.status || 200, ok: !a.status, headers: { get: () => null }, json: async () => a }; };
const L = await import("%(live)s");
const { setAgentName } = await import(new URL("agent_name.js", "%(live)s").href);
const box = (left, top, width, height) => ({ left, top, width, height, right: left + width, bottom: top + height });
let area = box(0, 40, 1000, 700), cards = [], side = "shown", sides = [], stopped = 0;
const el = (rect) => { const e = new FakeElement("div"); e.getBoundingClientRect = typeof rect === "function" ? rect : () => rect; return e; };
const make = (id = "a") => {
  const pane = el(() => box(0, 0, area.width, 900)); doc.body.append(pane);
  let w; // the small window takes its height from the messages
  const messages = el(() => (w && w.form === "small" ? box(area.left, area.top, area.width, area.height - 84) : area)), status = new FakeElement("div"), stopBtn = new FakeElement("button");
  pane.append(messages, status); stopBtn.style.display = "none";
  w = new L.LiveWindow({ ctx: { base: "", wsId: id }, el: pane, area: messages, before: status, stopBtn,
    stop: () => stopped++, cards: () => cards, hasSide: () => !!side,
    side: (auto, turn) => { sides.push([auto, turn]); return side; } });
  w.root.getBoundingClientRect = () => { const n = (k) => parseFloat(w.root.style[k]) || 0;
    return w.form === "small" ? box(0, 0, 1000, 84) : box(n("left"), n("top"), n("width"), n("height")); };
  return Object.assign(w, { pane, status, stopFrom: stopBtn });
};
const where = (w) => ["left", "top", "width", "height"].map((k) => parseFloat(w.root.style[k]));
const ok = (c, m) => { if (!c) throw new Error(m); };
const eq = (a, b, m) => ok(JSON.stringify(a) === JSON.stringify(b), m + ": " + JSON.stringify(a) + " != " + JSON.stringify(b));
const later = () => new Promise((r) => setTimeout(r, 150));
const JPEG = "data:image/jpeg;base64,/9j/";
const shot = (more) => ({ view: { app: "Notes", device: "My Mac", step: 0, steps: 0, mark: null, image: JPEG, ...more } });
"""


def _run(tmp_path: Path, code: str) -> None:
    script = tmp_path / "live.mjs"
    paths = {
        "dom": (Path(__file__).parent / "_fake_dom.mjs").as_uri(),
        "live": (SHARED / "live_view.js").as_uri(),
    }
    script.write_text(HARNESS % paths + code + "\nprocess.exit(0);\n", encoding="utf-8")
    done = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
@pytest.mark.parametrize(
    "code",
    [
        pytest.param(
            """
const want = { x: 1, y: 0, w: 400, h: 300 }, A = { width: 1000, height: 700 };
const at = (cards, w = want, a = A) => { const p = L.placeWindow(a, w, cards.map((c) => box(...c))); return p && [p.left, p.top, p.width, p.height]; };
eq(at([]), [590, 10, 400, 300], "top right");
eq(at([[0, 200, 1000, 100]]), [590, 310, 400, 300], "below a card in its way");
eq(at([[0, 350, 1000, 300]], { ...want, y: 1 }), [590, 40, 400, 300], "above it");
eq(at([[0, 0, 500, 700]]), [590, 10, 400, 300], "a card beside it is not in its way");
eq(at([[0, 200, 1000, 300]]), null, "no room left");
eq(at([[0, -500, 1000, 700], [0, 520, 1000, 900]]), [590, 210, 400, 300], "between two");
eq(at([[0, 0, 1000, 20], [0, 310, 1000, 390]]), null, "nor by pushing onto the next one");
eq(at([], { x: 1, y: 1, w: 5000, h: 5000 }), [10, 10, 980, 680], "never larger than the messages");
eq([at([], want, { width: 390, height: 700 }), at([], want, { width: 1000, height: 200 })], [null, null], "too small");
for (let y = 0; y <= 1; y += 0.1) for (let top = -300; top < 700; top += 37) {
  const p = at([[0, top, 1000, 260]], { ...want, y });
  if (p) ok(p[1] >= 10 && p[1] + 300 <= 690 && (p[1] + 300 <= top || p[1] >= top + 260), "covers at " + [y, top]);
}
""",
            id="it covers no card and stays with the messages",
        ),
        pytest.param(
            """
const w = make();
eq([w.form, w.root.open, w.backBtn.hidden], ["none", false, true], "nothing before the first use");
w.turnStarted(1); w.use("browser");
eq([w.form, w.root.open, where(w)], ["float", true, [590, 50, 400, 320]], "opens by itself, inside the messages");
w.close(); w.use("browser"); w.use("browser");
eq([w.form, w.root.open, w.backBtn.hidden], ["closed", false, false], "closed stays closed, with a way back");
w.turnStarted(1); w.use("browser"); eq(w.form, "closed", "also when the turn is told again");
w.backBtn.click(); eq(w.form, "float", "back");
w.close(); w.turnStarted(2); eq([w.form, w.backBtn.hidden], ["none", true], "a new turn");
w.use("browser"); eq(w.form, "float", "opens it again");
const other = make("b"); other.used("browser"); eq(other.form, "none", "history opens nothing");
""",
            id="opening and closing",
        ),
        pytest.param(
            """
const w = make(); w.turnStarted(1); w.use("browser"); w.choice.y = 1; w.layout();
let top = 400; const card = el(() => box(0, top, 1000, 330));
cards = [card]; w.approvals();
eq([w.form, where(w)[1]], ["float", 70], "moves up past the card");
ok(w.resizes.on.has(card), "watches it grow");
top = 420; await later(); eq(where(w)[1], 90, "also when only its place changes");
top = 200; await later();
eq([w.form, w.pane.children.indexOf(w.root) < w.pane.children.indexOf(w.status)], ["small", true], "no room: in the page, above the message box");
top = 600; w.layout(); eq(w.form, "small", "stays there while the card shows");
w.grow(); eq(w.form, "float", "unless it is asked for"); top = 200; w.layout(); eq(w.form, "small", "no room again");
cards = []; w.approvals(); eq([w.form, w.resizes.on.has(card)], ["float", false], "and comes back after the answer");
top = 600; cards = [card]; w.shrink(); w.approvals(); eq(w.form, "small", "made small"); w.grow(); eq(w.form, "float", "and larger, with a card open");
""",
            id="approval cards stay free",
        ),
        pytest.param(
            """
area = box(0, 40, 390, 600);
const w = make(); w.turnStarted(1); w.use("browser");
eq([w.form, w.growBtn.hidden], ["small", false], "a phone gets the small one");
w.growBtn.click(); eq([w.form, w.root.modal], ["full", true], "a tap makes it large");
cards = [el(box(0, 300, 390, 300))]; w.approvals();
eq([w.form, !!w.root.modal], ["small", false], "a new card is not hidden by it");
const buttons = new FakeElement("div"); buttons.className = "conv-actions"; cards[0].append(buttons);
let inView = 0; buttons.scrollIntoView = () => inView++;
w.growBtn.click(); eq([w.form, !!w.root.modal, w.root.open, inView], ["half", false, true, 0], "large beside the card");
await later(); eq(inView, 1, "its buttons in view, after the chat kept its place");
eq([w.growBtn.hidden, w.smallBtn.hidden], [true, false], "with its own buttons");
w.approvals(); await later(); eq(w.form, "half", "and stays");
const high = () => w.root.style.height; buttons.getBoundingClientRect = () => box(0, 0, 390, 110); w.layout();
eq(high(), "min(45dvh, 450px)", "no higher than the card's buttons allow"); buttons.getBoundingClientRect = () => box(0, 0, 390, 210); w.layout();
eq(high(), "min(45dvh, 350px)", "more buttons, less picture"); buttons.getBoundingClientRect = () => box(0, 0, 390, 110);
area = box(0, 40, 390, 300); w.layout(); eq([w.form, high()], ["small", ""], "a very low screen: small"); w.growBtn.click(); eq(w.form, "small", "a tap changes nothing");
area = box(0, 40, 390, 600); w.growBtn.click(); eq(w.form, "half", "room again");
w.smallBtn.click(); eq([w.form, L.loadChoice().form], ["small", "float"], "small again");
cards = []; w.approvals(); w.growBtn.click(); eq(w.form, "full", "answered: all of the screen");
w.root.close(); eq([w.form, w.root.open], ["small", true], "Escape");
w.growBtn.click(); w.smallBtn.click(); eq(w.form, "small", "small again");
eq(L.loadChoice().form, "float", "which is no choice for wide windows");
w.growBtn.click(); w.closeBtn.click(); eq([w.form, w.root.open], ["closed", false], "closed");
w.backBtn.click(); eq(w.form, "full", "asked for by hand: large");
""",
            id="on a phone",
        ),
        pytest.param(
            """
const w = make(); w.turnStarted(1); w.use("browser");
w.move(w.rect(), -290, 100); eq(where(w), [300, 150, 400, 320], "moved");
w.resize(w.rect(), 100, 50); eq(where(w), [300, 150, 500, 370], "resized, the corner follows");
w.move(w.rect(), -5000, 5000); eq(where(w).slice(0, 2), [10, 360], "not out of the messages");
w.grip.dispatchEvent({ type: "keydown", key: "ArrowRight" }); eq(where(w)[0], 30, "by keys");
const kept = where(w); area = box(0, 40, 700, 500); w.layout();
ok(where(w)[1] + where(w)[3] <= 530, "follows a smaller chat"); area = box(0, 40, 1000, 700);
const again = make("b"); again.use("browser"); eq(where(again), kept, "the next chat has the same place");
again.shrink(); eq(L.loadChoice().form, "small", "and form");
sessionStorage.setItem("ts.user_id", "bob"); eq(L.loadChoice(), { form: "float", x: 1, y: 0, w: 400, h: 320 }, "another person has their own");
for (const bad of ["{", "null", '{"form":"x","x":9,"w":-4,"h":"a"}']) { localStorage.setItem("pebble.live.bob", bad); const c = L.loadChoice();
  ok(c.form === "float" && c.x <= 1 && c.w >= 260 && c.h === 320, "odd values: " + bad); }
""",
            id="place, size and choice are kept",
        ),
        pytest.param(
            """
const w = make(); w.turnStarted(7); w.use("browser"); w.sideBtn.click();
eq([w.form, L.loadChoice().form, sides.at(-1)], ["none", "side", [false, 7]], "docked");
w.turnStarted(8); w.use("browser"); eq([w.form, sides.at(-1)], ["none", [true, 8]], "the next turn opens it there");
side = "closed"; w.use("browser"); eq([w.form, w.backBtn.hidden], ["closed", false], "closed there: a way back here");
side = ""; w.turnStarted(9); w.use("browser"); eq([w.form, w.sideBtn.hidden], ["float", true], "no room there: the window");
side = "shown"; w.dock(); const panel = new L.LiveView(() => { side = ""; }); panel.show({ base: "", wsId: "a" });
panel.root.querySelectorAll(".live-button")[0].click();
eq([w.form, L.loadChoice().form], ["float", "float"], "and back to a window");
""",
            id="docking to the side",
        ),
        pytest.param(
            """
const w = make(); w.turnStarted(1); const v = w.view.computer;
answers = [shot({ app: "<b>Notes</b>", step: 4, steps: 9, mark: { left: 25, top: 50 } })]; await w.computerMoved();
eq(asked, ["/v1/api/workstreams/a/computer"], "asks the server");
eq([w.form, w.view.root.dataset.kind, v.appEl.textContent, v.deviceEl.textContent, v.stepEl.textContent],
  ["float", "computer", "<b>Notes</b>", "on My Mac", "4 of 9"], "opens with it");
eq([v.img.src, v.markEl.hidden, v.markEl.style.left, v.markEl.style.top], [JPEG, false, "25%", "50%"], "picture and mark");
answers = [shot()]; await w.computerMoved(); eq([v.stepEl.textContent, v.markEl.hidden], ["", true], "one step, no mark");
answers = [{ status: 502 }]; await w.computerMoved(); eq([v.frameEl.hidden, v.appEl.textContent], [false, "Notes"], "the last one stays until the next");
answers = [shot({ image: "https://evil.example/x.jpg" })]; await w.computerMoved();
ok(v.frameEl.hidden && !v.emptyEl.hidden && v.emptyEl.textContent.includes("No picture"), "only a picture from pebble");
""",
            id="the app on the Mac",
        ),
        pytest.param(
            """
const w = make(); w.turnStarted(1); asked = [];
await w.computerMoved(); await w.computerMoved(); await w.computerMoved();
eq([w.form, asked.length, w.view.kinds.hidden], ["none", 1, true], "not the owner: nothing opens, and it is asked once");
const o = make("b"); asked = []; answers = [shot({ app: "old" }), shot({ app: "new" }), shot({ app: "never" })];
await Promise.all([o.computerMoved(), o.computerMoved(), o.computerMoved()]);
ok(asked.length <= 2 && ["old", "new"].includes(o.view.computer.appEl.textContent), "many events at once are one or two requests");
answers = [{ status: 404 }]; await o.computerMoved();
eq([o.form, o.view.computer.img.hasAttribute("src"), o.view.computer.appEl.textContent], ["none", false, ""], "no longer the owner: the picture goes");
const both = make("c"); both.use("browser"); answers = [shot()]; await both.computerMoved(); answers = [{ status: 404 }]; await both.computerMoved();
eq([both.form, both.view.root.dataset.kind], ["float", "browser"], "the browser stays");
""",
            id="somebody else sees nothing",
        ),
        pytest.param(
            """
const w = make(); w.turnStarted(1); w.use("browser"); answers = [shot()]; await w.computerMoved();
const feed = w.view.browser.feed; let closed = 0;
Object.assign(feed, { picture: { close: () => closed++ }, owner: true, held: { on: true, ready: true } }); feed.page.url = "https://bank.example/";
w.view.browser.canvas.width = 640; w.view.browser.render(feed);
sessionStorage.setItem("ts.user_id", "bob"); signOut();
eq([w.form, w.root.open, w.view.computer.img.hasAttribute("src"), w.chat.computer.shot], ["none", false, false, null], "closed, without the Mac's picture");
eq([closed, feed.picture, feed.owner, feed.held.on, w.view.browser.canvas.width], [1, null, false, false, 0], "nor the browser's");
ok(!w.view.root.textContent.includes("bank"), "nor its address");
eq(w.view.browser.root.dataset.blank, "false", "nothing said yet about whose it is");
let answer; const slow = globalThis.fetch; globalThis.fetch = () => new Promise((r) => { answer = () => r({ status: 200, ok: true, headers: { get: () => null }, json: async () => shot() }); });
const late = w.computerMoved(); w.forget(); answer(); await late;
eq([w.form, w.chat.computer.shot], ["none", null], "a picture still on its way is dropped");
globalThis.fetch = slow; await w.computerMoved(); eq([w.form, w.chat.computer.denied], ["none", true], "the next person is asked about");
w.forget(); answers = [shot()]; await w.computerMoved(); eq(w.form, "float", "and the owner sees it again");
const listening = heard.size; w.release(); eq(heard.size, listening - 1, "gone with the chat");
""",
            id="another person signs in",
        ),
        pytest.param(
            """
const w = make(); w.turnStarted(1); const v = w.view.computer, see = (on) => looks.get(w.view.root)(on);
answers = [shot({ step: 1, steps: 9 })]; await w.computerMoved(); see(true); w.close(); see(false); asked = [];
answers = [shot({ step: 5, steps: 9 })]; await w.computerMoved(); await w.computerMoved();
eq([w.form, asked.length], ["closed", 0], "closed: no picture is fetched");
w.backBtn.click(); see(true); await later(); eq([asked.length, w.form, v.stepEl.textContent], [1, "float", "5 of 9"], "shown again: the newest one");
see(false); see(true); eq(asked.length, 1, "once");
w.close(); see(false); await w.computerMoved(); w.use("browser"); answers = [shot({ step: 6, steps: 9 })]; w.backBtn.click(); see(true); await later();
eq([w.view.root.dataset.kind, v.stepEl.textContent], ["browser", "6 of 9"], "the browser came after it and stays in front");
w.close(); see(false); await w.computerMoved(); w.turnStarted(2); answers = [shot({ step: 7, steps: 9 })]; asked = []; await w.computerMoved(); eq([w.form, asked.length], ["float", 1], "a new turn opens it");
w.close(); see(false); const panel = new L.LiveView(() => {}); looks.get(panel.root)(true); asked = []; await w.computerMoved(); eq(asked.length, 0, "nobody looks");
answers = [shot({ step: 8, steps: 9 }), shot({ step: 9, steps: 9 })]; panel.show({ base: "", wsId: "a" }); await later(); eq(panel.computer.stepEl.textContent, "8 of 9", "the side panel turns to this chat");
await w.computerMoved(); eq([w.form, panel.computer.stepEl.textContent], ["closed", "9 of 9"], "and goes on there");
looks.get(panel.root)(false); await w.computerMoved(); w.forget(); asked = []; see(true); eq(asked.length, 0, "not after signing out");
""",
            id="closed, it fetches nothing",
        ),
        pytest.param(
            """
const w = make(); w.use("browser"); cards = [el(box(0, 600, 1000, 100))]; w.approvals();
w.release(); let n = 0; w.layout = () => n++; await later(); eq(n, 0, "a closed chat checks no card");
""",
            id="the checks end with the chat",
        ),
        pytest.param(
            """
const w = make(); w.turnStarted(1); w.use("browser"); answers = [shot(), shot()]; await w.computerMoved();
eq([w.view.root.dataset.kind, w.view.kinds.hidden], ["computer", false], "follows the agent, with a switch");
w.view.browserBtn.click(); eq([w.view.root.dataset.kind, w.view.computer.root.hidden], ["browser", true], "by hand");
Object.assign(w.view.browser.feed, { owner: true, held: { on: true, ready: true } });
await w.computerMoved(); eq(w.view.root.dataset.kind, "browser", "not away from a page somebody is typing into");
""",
            id="browser and app",
        ),
        pytest.param(
            """
const w = make(); w.use("browser"); eq(w.stopBtn.hidden, true, "nothing to stop");
Object.assign(w.stopFrom, { textContent: "Force Stop", disabled: false }); w.stopFrom.style.display = ""; stops.forEach((s) => s());
eq([w.stopBtn.hidden, w.stopBtn.textContent], [false, "Force Stop"], "as the chat's own button");
w.stopBtn.click(); eq(stopped, 1, "stops the turn");
w.stopFrom.disabled = true; stops.forEach((s) => s()); w.stopBtn.click(); eq(stopped, 1, "not twice");
w.release(); eq([w.pane.contains(w.root), w.pane.contains(w.backBtn)], [false, false], "gone with the chat");
""",
            id="stop",
        ),
        pytest.param(
            """
globalThis.Event = class { constructor(type) { this.type = type; } };
doc.documentElement = { toggleAttribute() {}, style: { setProperty() {} } };
doc.querySelectorAll = () => [w.stopBtn].filter((b) => b.hasAttribute("data-names-agent"));
const w = make(), says = () => [w.stopBtn.getAttribute("aria-label"), w.stopBtn.title];
eq(says(), ["Stop the agent", "Stop the agent"], "without a name");
setAgentName("Mika"); eq(says(), ["Stop Mika", "Stop Mika"], "a name that comes later");
setAgentName(""); eq(says(), ["Stop the agent", "Stop the agent"], "and goes again");
""",
            id="the agent's name on stop",
        ),
    ],
)
def test_the_window(tmp_path: Path, code: str) -> None:
    _run(tmp_path, code)


def test_the_chat_drives_the_window() -> None:
    chat = (SHARED / "interactive.js").read_text(encoding="utf-8")
    # A key pressed in the window never answers an approval.
    keys = chat[chat.index('this.el.addEventListener("keydown"') :]
    guard = keys.index("if (this._live.root.contains(e.target)) return;")
    assert guard < keys.index("this.resolveApproval(")
    assert "this._live.approvals();" in chat[chat.index("  _syncApprovalState() {") :][:1500]
    assert 'case "computer_view":\n        this._live.computerMoved();' in chat
    assert "this._live.turnStarted(evt.turn_id);" in chat
    for page in ("ui/static/index.html", "console/static/index.html"):
        assert "/shared/live_view.css" in (SHARED.parent / page).read_text(encoding="utf-8")


def test_the_small_window_is_in_the_page() -> None:
    """So it can cover neither the message box nor a card."""
    css = (SHARED / "live_view.css").read_text(encoding="utf-8")
    rule = css[css.index('.live-window[data-form="small"] {') :]
    rule = rule[: rule.index("}")]
    assert "position: relative;" in rule and "flex: none;" in rule
