// Phone: swipe right anywhere on the page to open the side menu, left to close
// it.  The page follows the finger (shell.css .rail-swiping) and settles by how
// fast, or else how far, it was moved.
//
// The first few pixels decide.  Whatever is not clearly sideways, or starts on
// something with its own use for it, is left to the browser for good.

const DECIDE = 8; // px before the direction counts
const FLICK = 0.3; // px per ms
const FLICK_MS = 100; // the speed is that of the last moment
const HOLD_MS = 500; // a finger resting this long selects text
const EDGE = 24; // Safari's back and forward
const CLICK_MS = 400;

// Fields, dialogs, and what shows a page or a picture of its own.
const OWN =
  'input, textarea, select, [contenteditable], dialog, [role="dialog"], ' +
  ".live-window, .live-view, .browser-view, .pb-rightbar";

/** Whether to open the menu, `x` of `width` open and moving at `speed`. */
export function settles(x, width, speed) {
  return Math.abs(speed) > FLICK ? speed > 0 : x > width / 2;
}

/** px per ms at the end of `past` ({x, t}); 0 if the finger rested then. */
function speedOf(past, now) {
  const last = past[past.length - 1];
  if (past.length < 2 || now - last.t >= FLICK_MS) return 0;
  // A busy page hears of few moves: at least the last two.
  const before = past.slice(0, -1);
  const first =
    before.find((p) => last.t - p.t < FLICK_MS) || before[before.length - 1];
  return (last.x - first.x) / (last.t - first.t);
}

/** Something from `target` up to `root` that a sideways swipe belongs to. */
function taken(target, root, opening) {
  if (target.closest(OWN)) return true;
  for (let el = target; el && el !== root; el = el.parentElement) {
    const style = getComputedStyle(el);
    if (style.touchAction === "none") return true; // drags by itself
    if (!/auto|scroll/.test(style.overflowX)) continue;
    const room = el.scrollWidth - el.clientWidth;
    if (room <= 0) continue;
    // A page that mostly scrolls down keeps only what it can still scroll.
    if (el.scrollHeight <= el.clientHeight) return true;
    if (opening ? el.scrollLeft > 0 : el.scrollLeft < room - 1) return true;
  }
  return false;
}

function selecting() {
  const selection = window.getSelection();
  return !!selection && selection.type === "Range";
}

/** Safari itself, not a page on the home screen or in the app. */
function edgeIsBack() {
  const { userAgent, standalone } = navigator;
  return /iP(hone|ad|od).*Safari\//.test(userAgent) && !standalone;
}

/**
 * @param {object} on app: the shell; rail: the menu; phone(): is it a drawer;
 *   isOpen(); setOpen(open).
 */
export function attachSwipe({ app, rail, phone, isOpen, setOpen }) {
  const calm = window.matchMedia("(prefers-reduced-motion: reduce)");
  let swipe = null;
  let noClickUntil = 0;

  function start(e) {
    if (swipe) return stop(); // a second finger
    noClickUntil = 0;
    const { target } = e;
    const [touch] = e.touches;
    if (e.touches.length > 1 || !phone() || !target.closest) return;
    const edge = Math.min(touch.clientX, window.innerWidth - touch.clientX);
    if (edge < EDGE && edgeIsBack()) return;
    // On the target: a message drawn anew under the finger is gone from the
    // page, and only the element itself still hears of it.
    target.addEventListener("touchmove", move, { passive: false });
    target.addEventListener("touchend", end);
    target.addEventListener("touchcancel", stop);
    swipe = {
      target,
      open: isOpen(),
      x: touch.clientX,
      y: touch.clientY,
      at: e.timeStamp,
      moving: false,
    };
  }

  function letGo() {
    const { target } = swipe;
    target.removeEventListener("touchmove", move);
    target.removeEventListener("touchend", end);
    target.removeEventListener("touchcancel", stop);
    swipe = null;
  }

  /** The browser's, or taken away: as it was before. */
  function stop() {
    if (!swipe) return;
    if (swipe.moving) finish(swipe.open);
    else letGo();
  }

  function finish(open) {
    letGo();
    app.classList.remove("rail-swiping");
    noClickUntil = Date.now() + CLICK_MS;
    setOpen(open);
  }

  function begins(e, dx, dy) {
    const zoomed = window.visualViewport && window.visualViewport.scale > 1.01;
    return (
      e.cancelable && // or it scrolls already
      Math.abs(dx) > Math.abs(dy) &&
      dx > 0 !== swipe.open &&
      e.timeStamp - swipe.at < HOLD_MS &&
      !zoomed &&
      !selecting() &&
      !document.querySelector("dialog:modal") &&
      !taken(swipe.target, app, !swipe.open)
    );
  }

  function move(e) {
    if (!swipe) return;
    const { clientX: x, clientY: y } = e.touches[0];
    if (!swipe.moving) {
      const dx = x - swipe.x;
      const dy = y - swipe.y;
      if (Math.hypot(dx, dy) < DECIDE) return;
      if (!begins(e, dx, dy)) return letGo();
      const width = rail.offsetWidth;
      Object.assign(swipe, { moving: true, width, from: x, past: [] });
      if (!calm.matches) app.classList.add("rail-swiping");
    }
    e.preventDefault();
    const at = (swipe.open ? swipe.width : 0) + x - swipe.from;
    swipe.shown = Math.min(swipe.width, Math.max(0, at));
    swipe.past.push({ x, t: e.timeStamp });
    app.style.setProperty("--menu-x", swipe.shown + "px");
  }

  function end(e) {
    if (!swipe) return;
    if (!swipe.moving) return letGo();
    if (!phone()) return stop(); // turned meanwhile, now it is a wide screen
    finish(settles(swipe.shown, swipe.width, speedOf(swipe.past, e.timeStamp)));
  }

  app.addEventListener("touchstart", start, { passive: true });
  // Does nothing, but Safari asks only pages that had one before the touch.
  app.addEventListener("touchmove", () => {}, { passive: false });
  // The button under the finger is not pressed.  A new touch counts again.
  app.addEventListener(
    "click",
    (e) => {
      if (Date.now() > noClickUntil) return;
      e.preventDefault();
      e.stopPropagation();
    },
    true,
  );
}
