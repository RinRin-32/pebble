"""Swiping the phone's side menu open and closed (swipe_menu.js)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

SHARED = Path(__file__).parent.parent / "pebble" / "shared_static"

HARNESS = """
import { installFakeDom, FakeElement } from "%(dom)s";
const doc = installFakeDom();
let modal = null; doc.querySelector = () => modal;
let calm = false, wide = false, selection = { type: "Caret" }, agent = "Chrome", open = false, set = [];
Object.assign(globalThis, { innerWidth: 375, matchMedia: () => ({ get matches() { return calm; } }),
  getSelection: () => selection, visualViewport: { scale: 1 }, getComputedStyle: (el) => ({ touchAction: "auto", overflowX: "visible", ...el.css }) });
Object.defineProperty(globalThis, "navigator", { configurable: true, value: { get userAgent() { return agent; } } });
let clock = 1e6; Date.now = () => clock;
const { attachSwipe, settles } = await import("%(swipe)s");
const make = (parent, tag = "div", more = {}) => { const e = new FakeElement(tag); Object.assign(e, more); parent.append(e); return e; };
const app = make(doc.body), rail = make(app, "div", { offsetWidth: 300 }), page = make(app), text = make(page, "p");
attachSwipe({ app, rail, phone: () => !wide, isOpen: () => open, setOpen: (o) => { open = o; set.push(o); } });
const ok = (c, m) => { if (!c) throw new Error(m); };
const eq = (a, b, m) => ok(JSON.stringify(a) === JSON.stringify(b), m + ": " + JSON.stringify(a) + " != " + JSON.stringify(b));
const fire = (type, target, at, more) => { const e = { type, target, timeStamp: clock, cancelable: true, touches: at ? [{ clientX: at[0], clientY: at[1] }] : [], ...more };
  (type === "touchstart" ? app : target).dispatchEvent(e); return !!e.defaultPrevented; };
const down = (el, x = 100, y = 300) => fire("touchstart", el, [x, y]);
const go = (el, x, y = 300, more = {}, ms = 200) => { clock += ms; return fire("touchmove", el, [x, y], more); };
const up = (el, ms = 200) => { clock += ms; fire("touchend", el); };
const following = () => app.classList.contains("rail-swiping");
// Whether a slow, long swipe from `el` moves the page at all.
const moves = (el, by = 200, more) => { down(el); go(el, 100 + by / 10, 300, more); go(el, 100 + by); const did = following(); up(el); const did2 = set.length; open = false; set = []; return did || did2 > 0; };
"""


def _run(tmp_path: Path, code: str) -> None:
    script = tmp_path / "swipe.mjs"
    paths = {
        "dom": (Path(__file__).parent / "_fake_dom.mjs").as_uri(),
        "swipe": (SHARED / "swipe_menu.js").as_uri(),
    }
    script.write_text(HARNESS % paths + code, encoding="utf-8")
    done = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
@pytest.mark.parametrize(
    "code",
    [
        pytest.param(
            """
down(text); eq([go(text, 104), following()], [false, false], "a few pixels say nothing yet");
eq([go(text, 110), following()], [true, true], "sideways: the page is moved, not scrolled");
go(text, 210); eq(app.style["--menu-x"], "100px", "with the finger"); go(text, 900); eq(app.style["--menu-x"], "300px", "no further than the menu");
go(text, 300); up(text); eq([open, following()], [true, false], "more than half: open");
down(text, 350); go(text, 330); go(text, 280); eq(app.style["--menu-x"], "250px", "back from where it stands"); up(text); eq(open, true, "less than half: stays open");
down(text, 350); go(text, 330); go(text, 100); up(text); eq(open, false, "closed");
set = []; down(text); go(text, 90); go(text, 20); up(text); eq(set, [], "to the left there is nothing to open");
open = true; down(text); go(text, 110); go(text, 200); up(text); eq(set, [], "nor to the right when it is open");
""",
            id="it follows the finger",
        ),
        pytest.param(
            """
eq([settles(20, 300, 0.5), settles(280, 300, -0.5), settles(140, 300, 0.1), settles(160, 300, -0.1)], [true, false, false, true], "fast: the direction, slow: the place");
down(text); go(text, 110, 300, {}, 16); go(text, 130, 300, {}, 16); go(text, 150, 300, {}, 16); up(text, 8); eq(open, true, "a flick opens");
down(text, 300); go(text, 290, 300, {}, 16); go(text, 250, 300, {}, 16); go(text, 240, 300, {}, 16); up(text, 8); eq(open, false, "and closes");
down(text); go(text, 110, 300, {}, 16); go(text, 150, 300, {}, 16); up(text, 300); eq(open, false, "a finger that rested is not fast");
down(text); go(text, 110); go(text, 380); go(text, 350, 300, {}, 16); go(text, 320, 300, {}, 16); up(text, 8); eq(open, false, "the last moment counts, not the whole way");
down(text); go(text, 150, 300, {}, 120); go(text, 200, 300, {}, 120); up(text, 80); eq(open, true, "a busy page hears of few moves"); open = false;
""",
            id="distance and speed",
        ),
        pytest.param(
            """
down(text); eq(go(text, 105, 315), false, "down: scrolls"); eq([go(text, 300, 320), following()], [false, false], "and stays scrolling"); up(text); eq(set, [], "nothing opens");
ok(!moves(text, 200, { cancelable: false }), "what scrolls already goes on scrolling");
""",
            id="scrolling wins by the first direction",
        ),
        pytest.param(
            """
const scroller = (more) => make(page, "pre", { css: { overflowX: "auto" }, scrollLeft: 0, scrollWidth: 800, clientWidth: 300, scrollHeight: 100, clientHeight: 100, ...more });
ok(moves(text), "text does"); ok(!moves(make(scroller(), "code")), "not in wide code");
ok(moves(make(scroller({ scrollWidth: 300 }), "code")), "code that fits is only text");
const chat = scroller({ scrollHeight: 5000, scrollWidth: 310 }); ok(moves(make(chat, "p")), "a chat a little too wide is no reason");
chat.scrollLeft = 5; ok(!moves(make(chat, "p")), "until it was scrolled");
open = true; chat.scrollLeft = 0; const inChat = make(chat, "p"); down(inChat, 300); go(inChat, 280); ok(!following(), "it can still go right"); up(inChat); open = false;
ok(!moves(make(page, "div", { css: { touchAction: "none" } })), "nor on what drags by itself");
for (const tag of ["input", "textarea", "select", "dialog"]) ok(!moves(make(make(page, tag), "span")), tag);
for (const name of ["live-window", "live-view", "browser-view", "pb-rightbar"]) ok(!moves(make(make(page, "div", { className: name }), "span")), name);
const asks = make(page); asks.setAttribute("role", "dialog"); ok(!moves(make(asks, "p")), "a dialog of our own");
modal = {}; ok(!moves(text), "nor beside an open dialog"); modal = null;
selection = { type: "Range" }; ok(!moves(text), "nor with text selected"); selection = null; ok(moves(text), "no selection at all");
down(text); go(text, 120, 300, {}, 600); ok(!following(), "a long press selects"); up(text);
visualViewport.scale = 2; ok(!moves(text), "enlarged, a finger moves the page"); visualViewport.scale = 1;
wide = true; ok(!moves(text), "on a wide screen the menu is always there");
""",
            id="what has its own use for a swipe keeps it",
        ),
        pytest.param(
            """
let pressed = 0; const button = make(page, "button"); const press = () => { const e = { type: "click", target: button, stopPropagation() { this.stopped = true; } }; app.dispatchEvent(e); if (!e.stopped) pressed++; };
down(button); go(button, 120); go(button, 300); up(button, 8); press(); eq([pressed, open], [0, true], "a swipe presses nothing");
down(button); up(button); press(); eq(pressed, 1, "a tap right after it does");
down(button); go(button, 103); up(button); press(); eq(pressed, 2, "also one that shakes");
""",
            id="nothing is pressed",
        ),
        pytest.param(
            """
down(text); go(text, 120); go(text, 390); fire("touchcancel", text); eq([open, following()], [false, false], "taken away: as before");
down(text); go(text, 120); go(text, 390); fire("touchstart", text, null, { touches: [{ clientX: 1, clientY: 1 }, { clientX: 2, clientY: 2 }] }); eq([open, following()], [false, false], "a second finger as well");
down(text); go(text, 120); go(text, 390); wide = true; up(text); eq([open, following(), set.at(-1)], [false, false, false], "turned to a wide screen: as before"); wide = false;
down(text); go(text, 120); text.remove(); go(text, 390); up(text); eq(open, true, "a message drawn anew does not leave it half open"); page.append(text); open = false;
calm = true; down(text); go(text, 120); go(text, 390); ok(!following(), "reduce motion: nothing moves"); up(text); eq(open, true, "it just opens"); calm = false; open = false; set = [];
const edge = () => { down(text, 5); go(text, 20); go(text, 300); up(text); const did = open; open = false; return did; };
ok(edge(), "from the edge"); agent = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Version/18.0 Mobile/15E148 Safari/604.1"; ok(!edge(), "but not in Safari: that is back");
agent = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 pebble-ios/1.0"; ok(edge(), "in the app it is not");
""",
            id="interrupted, calm and at the edge",
        ),
    ],
)
def test_the_swipe(tmp_path: Path, code: str) -> None:
    _run(tmp_path, code)


def test_the_shell_moves_with_it() -> None:
    shell = (SHARED / "shell.js").read_text(encoding="utf-8")
    # The same way as the button: with aria-expanded and the focus.
    assert "isOpen: drawerOpen,\n    setOpen: setDrawer," in shell
    css = (SHARED / "shell.css").read_text(encoding="utf-8")
    moved = css.index(".app.rail-swiping .content {")
    assert "transform: translateX(var(--menu-x));" in css[moved:][:200]
    # Closing starts from an open menu: the later rule wins.
    assert moved > css.index("  .app.rail-open .content {")
