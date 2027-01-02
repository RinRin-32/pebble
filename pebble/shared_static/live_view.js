// What the agent sees, live: the chat's browser, and the app it uses on the
// owner's Mac.  LiveView shows either; LiveWindow is the window over a chat that
// opens when the agent starts.  The side panel (BrowserPanel) holds a LiveView
// too, for "dock to the side".
//
// The window stays inside the message area and keeps off open approval cards.
// Made small, or where there is no room, it stands in the page above the message
// box instead of over anything.

import { namesAgent } from "./agent_name.js";
import { BrowserView } from "./browser_view.js";
import { ComputerFeed, ComputerView } from "./computer_view.js";
import { attachDrag, clampWidth } from "./frame.js";

const GAP = 10;
const MIN_WIDTH = 260;
const MIN_HEIGHT = 200;
const MIN_AREA = 560; // narrower chats get the small one
const STEP = 20; // arrow keys
const LOOK_MS = 100; // how often an open card's place is checked
const HALF_MIN = 160; // less shows no more than the small one
const HALF_SPARE = 40; // around a card's buttons
const DEFAULTS = { form: "float", x: 1, y: 0, w: 400, h: 320 };

function make(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

function button(className, label, text, onClick) {
  const node = make("button", className, text);
  node.type = "button";
  node.title = label;
  node.setAttribute("aria-label", label);
  node.addEventListener("click", onClick);
  return node;
}

/**
 * Where the window goes in an area ({width, height}), or null without room.
 * `want` has a size in px and a place from 0 to 1; `cards` ({left, top, right,
 * bottom} in the area) stay free, so it moves up or down past them.
 */
export function placeWindow(area, want, cards) {
  const most = { w: area.width - 2 * GAP, h: area.height - 2 * GAP };
  if (area.width < MIN_AREA || most.h < MIN_HEIGHT) return null;
  const width = clampWidth(want.w, MIN_WIDTH, most.w);
  const height = clampWidth(want.h, MIN_HEIGHT, most.h);
  const left = GAP + Math.round(want.x * (most.w - width));
  const wanted = GAP + Math.round(want.y * (most.h - height));
  const inWay = cards.filter(
    (c) => c.right > left - GAP && c.left < left + width + GAP,
  );
  const tops = [wanted];
  for (const c of inWay) tops.push(c.top - GAP - height, c.bottom + GAP);
  const free = tops.filter(
    (top) =>
      top >= GAP &&
      top + height <= area.height - GAP &&
      inWay.every((c) => c.bottom <= top || c.top >= top + height),
  );
  if (!free.length) return null;
  free.sort((a, b) => Math.abs(a - wanted) - Math.abs(b - wanted));
  return { left, top: free[0], width, height };
}

// ---- a person's choice, in this browser ----

function choiceKey() {
  try {
    return "pebble.live." + (sessionStorage.getItem("ts.user_id") || "");
  } catch {
    return "pebble.live.";
  }
}

export function loadChoice() {
  let saved = {};
  try {
    saved = JSON.parse(localStorage.getItem(choiceKey())) || {};
  } catch {
    /* none, or not readable */
  }
  const num = (key, min, max) =>
    Number.isFinite(saved[key])
      ? Math.min(max, Math.max(min, saved[key]))
      : DEFAULTS[key];
  return {
    form: ["float", "small", "side"].includes(saved.form)
      ? saved.form
      : DEFAULTS.form,
    x: num("x", 0, 1),
    y: num("y", 0, 1),
    w: num("w", MIN_WIDTH, 4000),
    h: num("h", MIN_HEIGHT, 4000),
  };
}

function saveChoice(choice) {
  try {
    localStorage.setItem(choiceKey(), JSON.stringify(choice));
  } catch {
    /* it lasts for this page only */
  }
}

// ---- what a chat has used ----

const chats = new Map(); // "base/wsId" -> LiveChat, while something shows it

class LiveChat {
  constructor(key, ctx) {
    this.key = key;
    this.kinds = new Set(); // "browser", "computer"
    this.kind = "browser";
    this.computer = new ComputerFeed(ctx);
    this.latest = "browser"; // what the agent used last
    this.missed = false; // a new picture of the Mac that nobody looked at
    this.views = new Set();
    this.window = null;
  }

  watched() {
    return [...this.views].some((view) => view.visible);
  }

  show(kind) {
    this.kind = kind;
    this.render();
  }

  render() {
    for (const view of this.views) view.render();
  }
}

function chatFor(ctx) {
  const key = (ctx.base || "") + "/" + ctx.wsId;
  const chat = chats.get(key) || new LiveChat(key, ctx);
  chats.set(key, chat);
  return chat;
}

/** The browser or the Mac app of one chat, with a switch once it used both. */
export class LiveView {
  /** @param {() => void} [onUndock] adds a button that turns it into the window */
  constructor(onUndock) {
    this.chat = null;
    this.browser = new BrowserView();
    this.computer = new ComputerView();
    this.root = make("div", "live-view");
    this.bar = make("div", "live-bar");
    this.kinds = make("span", "live-kinds");
    this.browserBtn = button("live-kind", "Show the browser", "Browser", () =>
      this.chat.show("browser"),
    );
    this.computerBtn = button("live-kind", "Show the Mac app", "Mac app", () =>
      this.chat.show("computer"),
    );
    this.kinds.append(this.browserBtn, this.computerBtn);
    this.bar.append(this.kinds);
    if (onUndock)
      this.bar.append(
        button("live-button", "Show as a window", "As a window", () => {
          const from = this.chat && this.chat.window;
          onUndock();
          if (from) from.undock();
        }),
      );
    this.docked = !!onUndock;
    this.root.append(this.bar, this.browser.root, this.computer.root);
    this.visible = false;
    new IntersectionObserver((entries) => {
      this.visible = entries[entries.length - 1].isIntersecting;
      this.catchUp();
    }).observe(this.root);
    this.render();
  }

  /** On screen again: get the picture that was not fetched meanwhile. */
  catchUp() {
    const { chat } = this;
    if (this.visible && chat && chat.missed && chat.window)
      chat.window.fetchComputer();
  }

  show(ctx, name) {
    const chat = chatFor(ctx);
    if (chat !== this.chat) {
      this.leave();
      this.chat = chat;
      chat.views.add(this);
    }
    this.browser.show(ctx, name);
    this.render();
    this.catchUp();
  }

  clear() {
    this.leave();
    this.browser.clear();
    this.render();
  }

  release() {
    this.leave();
    this.browser.release();
  }

  leave() {
    const { chat } = this;
    if (!chat) return;
    this.chat = null;
    chat.views.delete(this);
    if (!chat.views.size) chats.delete(chat.key);
  }

  render() {
    const { chat } = this;
    const kind = chat ? chat.kind : "browser";
    this.root.dataset.kind = kind;
    this.browser.root.hidden = kind !== "browser";
    this.computer.root.hidden = kind !== "computer";
    this.computer.render(chat && chat.computer.shot);
    this.kinds.hidden = !chat || chat.kinds.size < 2;
    this.bar.hidden = this.kinds.hidden && !(this.docked && chat);
    this.browserBtn.setAttribute("aria-pressed", String(kind === "browser"));
    this.computerBtn.setAttribute("aria-pressed", String(kind === "computer"));
  }
}

/** The window over one chat. */
export class LiveWindow {
  /**
   * @param {object} host the chat's pane:
   *   ctx {base, wsId}; el, the pane; area, its messages; before, what stands
   *   above the message box; stopBtn; stop(); cards(), the open approval cards;
   *   hasSide(); side(auto, turn), which shows it in the side panel and says "shown",
   *   "closed" (by the person) or "" (no room).
   */
  constructor(host) {
    this.host = host;
    this.choice = loadChoice();
    this.turn = null;
    this.closedIn = undefined; // the turn in which the person closed it
    this.form = "none"; // none, closed, float, small, half, full
    this.tucked = false; // small until the approval is answered
    this.seenCards = [];
    this.view = new LiveView();
    this.view.show(host.ctx);
    this.chat = this.view.chat;
    this.chat.window = this;

    const root = make("dialog", "live-window");
    namesAgent(root, (name) =>
      root.setAttribute("aria-label", `What ${name || "the agent"} sees`),
    );
    this.root = root;
    this.grip = make("div", "live-grip", "Live");
    this.grip.tabIndex = 0;
    this.grip.setAttribute("role", "group");
    this.grip.setAttribute(
      "aria-label",
      "Live view. Arrow keys move it, with Shift they resize it.",
    );
    this.stopBtn = button(
      "live-button live-stop",
      "Stop the agent",
      "Stop",
      () => host.stop(),
    );
    namesAgent(this.stopBtn, (name) => {
      this.stopBtn.title = `Stop ${name || "the agent"}`;
      this.stopBtn.setAttribute("aria-label", this.stopBtn.title);
    });
    this.sideBtn = button("live-button", "Dock to the side", "Side", () =>
      this.dock(),
    );
    this.smallBtn = button("live-button", "Make it small", "–", () =>
      this.shrink(),
    );
    this.smallBtn.autofocus = true; // in full screen: not on Stop
    this.closeBtn = button("live-button", "Close", "×", () => this.close());
    this.head = make("div", "live-head");
    this.head.append(
      this.grip,
      this.stopBtn,
      this.sideBtn,
      this.smallBtn,
      this.closeBtn,
    );
    this.growBtn = button("live-grow", "Make the live view larger", "", () =>
      this.grow(),
    );
    this.corner = make("div", "live-corner");
    root.append(this.head, this.view.root, this.growBtn, this.corner);
    this.backBtn = button("live-back", "Show the live view", "Show live view", () =>
      this.open(false),
    );
    host.el.insertBefore(this.backBtn, host.before);
    host.el.insertBefore(root, host.before);

    this.listen();
    this.setForm("none");
    this.syncStop();
  }

  listen() {
    const { host, root } = this;
    let from = null;
    const start = () => {
      from = { ...this.rect() };
      root.dataset.dragging = "true";
    };
    const end = () => {
      delete root.dataset.dragging;
      saveChoice(this.choice);
    };
    attachDrag(this.grip, {
      onStart: start,
      onDrag: (dx, dy) => this.move(from, dx, dy),
      onEnd: end,
    });
    attachDrag(this.corner, {
      onStart: start,
      onDrag: (dx, dy) => this.resize(from, dx, dy),
      onEnd: end,
    });
    this.grip.addEventListener("keydown", (e) => {
      const by = {
        ArrowLeft: [-STEP, 0],
        ArrowRight: [STEP, 0],
        ArrowUp: [0, -STEP],
        ArrowDown: [0, STEP],
      }[e.key];
      if (!by || this.form !== "float") return;
      e.preventDefault();
      if (e.shiftKey) this.resize(this.rect(), ...by);
      else this.move(this.rect(), ...by);
      saveChoice(this.choice);
    });
    // Escape, in full screen.
    root.addEventListener("close", () => this.leaveFull());
    this.signedOut = () => this.forget();
    window.addEventListener("pebble:signed-out", this.signedOut);
    this.resizes = new ResizeObserver(() => this.layout());
    this.resizes.observe(host.el);
    this.resizes.observe(host.area);
    // "Stop", "Cancelling…", "Force Stop": as the chat's own button.
    this.stops = new MutationObserver(() => this.syncStop());
    this.stops.observe(host.stopBtn, {
      attributes: true,
      childList: true,
      characterData: true,
      subtree: true,
    });
  }

  syncStop() {
    const from = this.host.stopBtn;
    this.stopBtn.hidden = from.style.display === "none";
    this.stopBtn.disabled = from.disabled;
    this.stopBtn.textContent = from.textContent;
  }

  // ---- what the agent does ----

  /** A turn began: what was closed in another may open again. */
  turnStarted(turn) {
    if (turn === this.turn) return; // told again after a reconnect
    this.turn = turn;
    if (this.form === "closed") this.setForm("none");
  }

  /** The chat used this at some time; nothing opens. */
  used(kind) {
    this.chat.kinds.add(kind);
    this.chat.kind = this.chat.latest = kind;
    this.chat.render();
  }

  /** The agent uses it now. */
  use(kind) {
    const { chat } = this;
    chat.kinds.add(kind);
    chat.latest = kind;
    const feed = this.view.browser.feed;
    // Not away from a page the person is typing into.
    if (!(chat.kind === "browser" && feed && feed.owner && feed.held.on))
      chat.kind = kind;
    chat.render();
    const open = this.form !== "none" && this.form !== "closed";
    if (!open && this.closedIn !== this.turn) this.open(true);
  }

  /** There is a new picture of the Mac.  A closed window does not ask for it. */
  async computerMoved() {
    const { chat } = this;
    chat.latest = "computer";
    chat.missed = this.form === "closed" && !chat.watched();
    if (!chat.missed) await this.fetchComputer();
  }

  async fetchComputer() {
    const { chat } = this;
    const { computer, kinds } = chat;
    chat.missed = false;
    if (await computer.refresh()) {
      if (chat.latest === "computer") this.use("computer");
      else {
        kinds.add("computer");
        chat.render();
      }
    } else if (computer.denied && kinds.delete("computer")) {
      this.chat.show("browser");
      if (!kinds.size) this.setForm("none");
    }
  }

  /** Somebody signed out or in: nothing of what was seen before stays. */
  forget() {
    const { chat } = this;
    chat.computer.forget();
    chat.missed = false;
    this.view.browser.feed.forget();
    chat.kinds.clear();
    chat.show("browser");
    this.choice = loadChoice();
    this.closedIn = undefined;
    this.setForm("none");
  }

  /** Approval cards came or went. */
  approvals() {
    const cards = this.host.cards();
    const fresh = cards.some((card) => !this.seenCards.includes(card));
    for (const card of this.seenCards)
      if (!cards.includes(card)) this.resizes.unobserve(card);
    for (const card of cards)
      if (!this.seenCards.includes(card)) this.resizes.observe(card);
    this.seenCards = cards;
    // A card also moves when something above it changes.
    clearInterval(this.looks);
    if (cards.length) this.looks = setInterval(() => this.layout(), LOOK_MS);
    if (!cards.length) this.tucked = false;
    if (fresh && this.form === "full") this.leaveFull();
    else this.layout();
  }

  // ---- what the person does ----

  /** `auto`: the agent started; otherwise the person asks for it. */
  open(auto) {
    this.closedIn = undefined;
    if (this.choice.form === "side") {
      const side = this.host.side(auto, this.turn);
      if (side) {
        this.setForm(side === "shown" ? "none" : "closed");
        return;
      }
    }
    this.setForm("small");
    this.layout();
    if (!auto && this.form === "small" && !this.fits()) this.enlarge();
  }

  close() {
    this.closedIn = this.turn;
    this.setForm("closed");
    this.backBtn.focus();
  }

  choose(form) {
    this.choice.form = form;
    saveChoice(this.choice);
  }

  dock() {
    if (!this.host.side(false, this.turn)) return;
    this.choose("side");
    this.setForm("none");
  }

  undock() {
    this.choose("float");
    this.open(true);
  }

  shrink() {
    if (this.form === "float") this.choose("small");
    this.leaveFull();
  }

  grow() {
    if (this.fits()) {
      this.tucked = false;
      this.choose("float");
      this.layout();
    } else this.enlarge();
  }

  /** Without room for the window.  Full screen would hide an open card. */
  enlarge() {
    const [card] = this.seenCards;
    if (!card) return this.enterFull();
    this.setForm("half");
    this.layoutHalf();
    // Once the chat has kept its place after the resize, or that would win.
    const show = () => this.buttonsOf(card).scrollIntoView({ block: "nearest" });
    requestAnimationFrame(() => requestAnimationFrame(show));
  }

  buttonsOf(card) {
    return card.querySelector(".conv-actions") || card;
  }

  /** Leaves room for all buttons of the card; on a very low screen, small. */
  layoutHalf() {
    const [card] = this.seenCards;
    if (!card) return;
    const buttons = this.buttonsOf(card).getBoundingClientRect().height;
    const most = this.area().height - buttons - HALF_SPARE;
    if (most < HALF_MIN) this.setForm("small");
    else this.root.style.height = `min(45dvh, ${Math.floor(most)}px)`;
  }

  // ---- place ----

  fits() {
    return !!this.placed();
  }

  /** The message area, also counting what the small form takes from it. */
  area() {
    const { host, root } = this;
    const pane = host.el.getBoundingClientRect();
    const box = host.area.getBoundingClientRect();
    const inPage = this.form === "small" || this.form === "half";
    const own = inPage ? root.getBoundingClientRect().height : 0;
    return {
      left: box.left - pane.left,
      top: box.top - pane.top,
      width: box.width,
      height: box.height ? box.height + own : 0,
      box,
    };
  }

  placed() {
    const area = this.area();
    const cards = this.seenCards.map((card) => {
      const r = card.getBoundingClientRect();
      return {
        left: r.left - area.box.left,
        right: r.right - area.box.left,
        top: r.top - area.box.top,
        bottom: r.bottom - area.box.top,
      };
    });
    const at = placeWindow(area, this.choice, cards);
    return at && { ...at, left: at.left + area.left, top: at.top + area.top };
  }

  layout() {
    if (this.form === "half") this.layoutHalf();
    if (this.form !== "float" && this.form !== "small") return;
    const small = this.choice.form === "small" || this.tucked;
    const at = small ? null : this.placed();
    if (!at) {
      // Moving in and out of the page while a card shows would never settle.
      if (!small && this.seenCards.length) this.tucked = true;
      this.setForm("small");
      return;
    }
    for (const side of ["left", "top", "width", "height"])
      this.root.style[side] = at[side] + "px";
    this.setForm("float");
  }

  rect() {
    const r = this.root.getBoundingClientRect();
    const pane = this.host.el.getBoundingClientRect();
    const area = this.area();
    return {
      left: r.left - pane.left - area.left - GAP,
      top: r.top - pane.top - area.top - GAP,
      width: r.width,
      height: r.height,
      room: { w: area.width - 2 * GAP, h: area.height - 2 * GAP },
    };
  }

  put({ left, top, width, height, room }) {
    const w = clampWidth(width, MIN_WIDTH, room.w);
    const h = clampWidth(height, MIN_HEIGHT, room.h);
    const share = (at, space) =>
      space > 0 ? Math.min(1, Math.max(0, at / space)) : 0;
    Object.assign(this.choice, {
      w,
      h,
      x: share(left, room.w - w),
      y: share(top, room.h - h),
    });
    this.layout();
  }

  move(from, dx, dy) {
    this.put({ ...from, left: from.left + dx, top: from.top + dy });
  }

  resize(from, dx, dy) {
    const width = Math.min(from.width + dx, from.room.w - from.left);
    const height = Math.min(from.height + dy, from.room.h - from.top);
    this.put({ ...from, width, height });
  }

  // ---- form ----

  enterFull() {
    this.root.removeAttribute("open");
    this.setForm("full");
    this.root.showModal();
  }

  leaveFull() {
    if (this.form === "full" || this.form === "half") this.setForm("small");
    this.layout();
  }

  setForm(form) {
    if (this.form === "full" && form !== "full" && this.root.open)
      this.root.close();
    this.form = form;
    this.root.dataset.form = form;
    this.backBtn.hidden = form !== "closed";
    const shown = ["float", "small", "half"].includes(form);
    // Not show(): that would take the focus from the message box.
    if (shown) this.root.setAttribute("open", "");
    else if (form !== "full") this.root.removeAttribute("open");
    if (form !== "float")
      for (const side of ["left", "top", "width", "height"])
        this.root.style[side] = "";
    this.growBtn.hidden = form !== "small";
    this.corner.hidden = form !== "float";
    this.smallBtn.hidden = form === "small";
    this.sideBtn.hidden = form !== "float" || !this.host.hasSide();
  }

  release() {
    clearInterval(this.looks);
    window.removeEventListener("pebble:signed-out", this.signedOut);
    this.resizes.disconnect();
    this.stops.disconnect();
    if (this.chat.window === this) this.chat.window = null;
    this.view.release();
    this.root.remove();
    this.backBtn.remove();
  }
}
