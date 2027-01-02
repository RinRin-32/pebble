// The live view of a chat's browser: a picture with its address.  The chat's
// owner can take it over and use the page themselves (browser_input.js); the
// agent waits until they hand it back.
//
// One WebSocket per chat (server.py browser_view_socket), open only while a
// view of it is on screen.  Frames arrive as JPEGs and are drawn on canvases;
// each is acknowledged once drawn, which asks for the next.  Address and title
// come from web pages, so they are only ever set as text.

import { agentName } from "./agent_name.js";
import { BrowserInput } from "./browser_input.js";
import { redactCredentials } from "./redact_credentials.js";

const RECONNECT_MS = [300, 1000, 3000, 10000];
const MARK_MS = 1600;
const KEPT = 6; // chats whose last picture is remembered
// The connection is renewed now and then; what is typed meanwhile waits.
const WAITING_INPUT = 200;
const WAITING_MS = 5000;

const STATE_TEXT = {
  none: "No browser",
  connecting: "Connecting…",
  waiting: "Loading…",
  live: "Live",
  closed: "Closed",
  unavailable: "Not available",
};
const EMPTY_TEXT = {
  none: "This chat has no browser.",
  connecting: "Connecting…",
  waiting: "Loading…",
  closed: "The browser is closed.",
  unavailable: "The live view is not available.",
};

function make(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

/**
 * The part of an address to show: the host, with the scheme unless it is
 * https.  Never empty for a page, or its title could pass for the address; and
 * without a host never more than the scheme, as the rest can name any site.
 */
export function addressOf(url) {
  let parsed;
  try {
    parsed = new URL(url);
  } catch {
    return "(no address)";
  }
  const { protocol, host, origin } = parsed;
  if (host) return protocol === "https:" ? host : protocol + "//" + host;
  if (protocol === "blob:" && origin !== "null") return addressOf(origin);
  return url === "about:blank" ? url : protocol;
}

/** Where a page position lands on the picture, in percent; null if outside. */
export function markAt(pointer, size) {
  if (!pointer || !size || !(size.width > 0) || !(size.height > 0)) return null;
  const left = (pointer.x / size.width) * 100;
  const top = (pointer.y / size.height) * 100;
  if (!(left >= 0 && left <= 100 && top >= 0 && top <= 100)) return null;
  return { left, top };
}

class BrowserFeed {
  constructor(url) {
    this.url = url;
    this.views = new Set(); // on screen now
    this.users = new Set(); // showing this chat, on screen or not
    this.socket = null;
    this.state = "connecting";
    this.page = { url: "", title: "" };
    this.size = null;
    this.picture = null; // ImageBitmap, kept after the browser closed
    this.tries = 0;
    this.timer = 0;
    this.owner = false;
    this.held = { on: false, ready: false, private: false };
    this.windows = 1; // open ones
    this.refused = false; // taking over is not set up
    this.offer = []; // sites whose login the owner may keep too
    this.waiting = []; // input for the next connection
  }

  /** The server wants to check access again: a new connection, right away. */
  renew() {
    const old = this.socket;
    this.socket = null;
    old.close(); // what was sent before this still arrives
    this.sync();
  }

  /** Input for the page, in order, across a renewed connection. */
  send(message) {
    if (this.socket && this.socket.readyState === 1 && !this.waiting.length) {
      this.socket.send(JSON.stringify(message));
    } else if (this.waiting.length < WAITING_INPUT) {
      this.waiting.push({ at: Date.now(), message });
    }
  }

  sendWaiting() {
    const waiting = this.waiting;
    this.waiting = [];
    for (const { at, message } of waiting) {
      const always = message.type === "take" || message.type === "release";
      if ((this.held.ready || always) && Date.now() - at < WAITING_MS)
        this.send(message);
    }
  }

  add(view) {
    this.views.add(view);
    this.sync();
    view.render(this);
    view.draw(this.picture);
  }

  remove(view) {
    this.views.delete(view);
    this.sync();
  }

  /** Another person may sit here now: nothing of what the last one saw stays. */
  forget() {
    if (this.picture) this.picture.close();
    Object.assign(this, {
      picture: null,
      owner: false,
      held: { on: false, ready: false, private: false },
      page: { url: "", title: "" },
      state: "connecting",
      offer: [],
      waiting: [],
    });
    if (this.socket) this.renew();
    for (const view of this.users) {
      view.canvas.width = 0;
      view.render(this);
    }
  }

  /** Connected exactly while somebody looks. */
  sync() {
    const wanted = this.views.size > 0 && !document.hidden;
    if (wanted && !this.socket && !this.timer) this.connect();
    if (wanted) return;
    clearTimeout(this.timer);
    this.timer = 0;
    this.tries = 0;
    if (this.socket) this.socket.close();
    this.socket = null;
    this.waiting = [];
  }

  connect() {
    const url = new URL(this.url, location.href);
    url.protocol = url.protocol.replace("http", "ws");
    const socket = new WebSocket(url);
    socket.binaryType = "blob";
    this.socket = socket;
    this.windows = 1; // it says so if there are more
    this.offer = [];
    socket.onmessage = async (e) => {
      if (socket !== this.socket) return;
      if (typeof e.data === "string") {
        this.onMessage(JSON.parse(e.data));
        return;
      }
      await this.onFrame(e.data, socket);
      if (socket.readyState === 1) socket.send('{"type":"ack"}');
    };
    socket.onclose = () => {
      if (socket !== this.socket) return;
      this.socket = null;
      const wait = RECONNECT_MS[Math.min(this.tries, RECONNECT_MS.length - 1)];
      // The server ends a view every few minutes to check access again; only
      // failing to come back is worth showing.
      if (this.tries++) this.set("unavailable");
      this.timer = setTimeout(() => {
        this.timer = 0;
        this.sync();
      }, wait);
    };
  }

  set(state) {
    if (state === this.state) return;
    this.state = state;
    this.render();
  }

  render() {
    for (const view of this.views) view.render(this);
  }

  onMessage(msg) {
    if (msg.type === "unavailable") {
      this.set("unavailable");
      return;
    }
    this.tries = 0;
    if (msg.type === "renew") {
      this.renew();
    } else if (msg.type === "windows") {
      this.windows = msg.count;
      this.render();
    } else if (msg.type === "offer") {
      this.offer = msg.sites;
      this.render();
    } else if (msg.type === "refused") {
      this.refused = true;
      this.render();
    } else if (msg.type === "page") {
      this.page = { url: String(msg.url || ""), title: String(msg.title || "") };
      if (this.state !== "live") this.state = "waiting";
      this.render();
    } else if (msg.type === "size") {
      this.size = { width: msg.width, height: msg.height };
    } else if (msg.type === "pointer") {
      const at = markAt(msg, this.size);
      if (at) for (const view of this.views) view.mark(at);
    } else if (msg.type === "owner") {
      this.owner = true;
      this.render();
    } else if (msg.type === "held") {
      this.held = {
        on: !!msg.on,
        ready: !!msg.ready,
        private: !!msg.private,
      };
      this.render();
      this.sendWaiting();
    } else if (msg.type === "closed") {
      this.held = { on: false, ready: false, private: false };
      this.offer = [];
      this.set("closed");
      this.render();
    }
  }

  async onFrame(blob, socket) {
    let picture;
    try {
      picture = await createImageBitmap(
        new Blob([blob], { type: "image/jpeg" }),
      );
    } catch {
      return; // not a picture: skip it
    }
    if (socket !== this.socket) {
      picture.close();
      return;
    }
    if (this.picture) this.picture.close();
    this.picture = picture;
    for (const view of this.views) view.draw(picture);
    this.set("live");
  }
}

// Shown beside something that has no browser.
const NO_FEED = {
  state: "none",
  page: { url: "", title: "" },
  picture: null,
  owner: false,
  windows: 1,
  refused: false,
  offer: [],
  held: { on: false, ready: false },
};

const feeds = new Map(); // socket url -> BrowserFeed, oldest first
let listening = false;

function feedFor(ctx) {
  const url =
    (ctx.base || "") +
    "/v1/api/workstreams/" +
    encodeURIComponent(ctx.wsId) +
    "/browser";
  if (!listening) {
    listening = true;
    // Also the pictures kept of chats that are closed by now.
    window.addEventListener("pebble:signed-out", () => {
      for (const [key, feed] of feeds) {
        feed.forget();
        if (!feed.users.size) feeds.delete(key);
      }
    });
    document.addEventListener("visibilitychange", () => {
      for (const feed of feeds.values()) feed.sync();
    });
  }
  const feed = feeds.get(url) || new BrowserFeed(url);
  feeds.delete(url);
  feeds.set(url, feed);
  for (const [key, old] of feeds) {
    if (feeds.size <= KEPT) break;
    if (old.users.size || old === feed) continue;
    if (old.picture) old.picture.close();
    old.picture = null;
    feeds.delete(key);
  }
  return feed;
}

/** Whether this person holds a browser they see: what they type is for its page. */
export function holdsBrowser() {
  return [...feeds.values()].some(
    (feed) => feed.owner && feed.held.on && feed.views.size,
  );
}

/**
 * One place that shows a chat's browser.  It watches only while its picture is
 * on screen, so a hidden panel, another tab or a scrolled-away card costs
 * nothing.
 */
export class BrowserView {
  constructor() {
    this.feed = null;
    this.name = null;
    this.visible = false;
    this.root = make("span", "browser-view");
    this.root.dataset.state = "connecting";
    const bar = make("span", "browser-bar");
    this.stateEl = make("span", "browser-state");
    this.chatEl = make("span", "browser-chat");
    this.hostEl = make("button", "browser-host");
    this.addressEl = make("bdi", "");
    this.addressEl.setAttribute("dir", "ltr");
    this.hostEl.append(this.addressEl);
    this.titleEl = make("span", "browser-title");
    bar.append(this.chatEl, this.stateEl, this.hostEl, this.titleEl);
    this.hostEl.type = "button";
    this.hostEl.setAttribute("aria-expanded", "false");
    this.hostEl.addEventListener("click", () => {
      const full = this.root.dataset.full !== "true";
      this.root.dataset.full = String(full);
      this.hostEl.setAttribute("aria-expanded", String(full));
      this.render(this.feed);
    });
    this.stage = make("span", "browser-stage");
    this.frameEl = make("span", "browser-frame");
    this.canvas = make("canvas", "browser-canvas");
    this.canvas.setAttribute("role", "img");
    this.markEl = make("span", "browser-mark");
    this.markEl.hidden = true;
    this.emptyEl = make("span", "browser-empty");
    this.noteEl = make("span", "browser-note");
    this.noteEl.setAttribute("role", "status");
    this.frameEl.append(this.canvas, this.markEl);
    this.stage.append(this.frameEl, this.emptyEl);
    this.offerEl = make("span", "browser-offer");
    this.offerEl.hidden = true;
    this.offered = "";
    this.root.append(bar, this.noteEl, this.offerEl, this.stage);
    this.addControls(bar);
    this.markTimer = 0;
    // Also reports "gone" when the element is hidden or taken out of the page.
    new IntersectionObserver((entries) => {
      this.visible = entries[entries.length - 1].isIntersecting;
      this.sync();
    }).observe(this.stage);
  }

  addControls(bar) {
    const button = (label, onClick) => {
      const node = make("button", "browser-button", label);
      node.type = "button";
      node.hidden = true;
      node.addEventListener("click", onClick);
      bar.append(node);
      return node;
    };
    const send = (message) => this.feed && this.feed.send(message);
    this.keysBtn = button("Keyboard", () =>
      this.input.field.focus({ preventScroll: true }),
    );
    this.windowBtn = button("Other window", () => send({ type: "window" }));
    this.takeBtn = button("Take over", () => {
      send({ type: this.feed.held.on ? "release" : "take" });
    });
    this.input = new BrowserInput({
      stage: this.stage,
      frame: this.frameEl,
      canvas: this.canvas,
      size: () => this.feed && this.feed.size,
      send,
      leave: () => this.takeBtn.focus(),
      // Who still types must not end up in an approval card.
      ended: () => this.root.focus({ preventScroll: true }),
    });
    this.root.tabIndex = -1;
    this.input.field.hidden = true;
    this.root.insertBefore(this.input.field, this.stage);
  }

  /** After a hand-back: which other sites should stay logged in as well. */
  renderOffer(feed) {
    const sites = feed.owner && !feed.held.on ? feed.offer : [];
    this.offerEl.hidden = !sites.length;
    this.root.dataset.offer = String(!!sites.length);
    if (this.offered === sites.join(" ")) return; // the ticks stay
    this.offered = sites.join(" ");
    const boxes = sites.map((site) => {
      const box = make("input", "");
      box.type = "checkbox";
      box.value = site;
      return box;
    });
    const labels = boxes.map((box) => {
      const label = make("label", "");
      label.append(box, make("bdi", "", box.value));
      return label;
    });
    const button = (text, chosen) => {
      const node = make("button", "browser-button", text);
      node.type = "button";
      node.addEventListener("click", () => {
        this.feed.send({ type: "keep", sites: chosen() });
        this.root.focus({ preventScroll: true });
      });
      return node;
    };
    this.offerEl.replaceChildren(
      make("span", "", "Keep these logins too?"),
      ...labels,
      button("Keep ticked", () =>
        boxes.filter((b) => b.checked).map((b) => b.value),
      ),
      button("None", () => []),
    );
  }

  renderControls(feed) {
    this.renderOffer(feed);
    const { on, ready } = feed.held;
    // Somebody else's view stays blank while the owner is at it or logged in.
    const blank = !feed.owner && (on || feed.held.private);
    const live = feed.state === "live" || feed.state === "waiting";
    this.noteEl.textContent = blank
      ? on
        ? "The owner of this chat is using the browser."
        : "Only the owner of this chat can watch: it has their logins."
      : !on
        ? feed.refused
          ? "Taking over is not set up: PEBBLE_BROWSER_TOKEN is missing."
          : ""
        : ready
          ? `You are using the browser. ${agentName() || "The agent"} waits.` +
            (feed.held.private ? "" : " Logins are not kept in this browser.")
          : `Waiting for ${agentName() || "the agent"} to finish its step…`;
    this.noteEl.hidden = !on && !blank && !feed.refused;
    this.root.dataset.blank = String(blank);
    this.takeBtn.hidden = !(feed.owner && (live || on));
    this.takeBtn.textContent = on ? "Hand back" : "Take over";
    this.keysBtn.hidden =
      !(feed.owner && ready) || !matchMedia("(pointer: coarse)").matches;
    this.windowBtn.hidden = !(feed.owner && ready && feed.windows > 1);
    this.root.dataset.using = String(feed.owner && ready);
    this.input.setActive(feed.owner && ready);
  }

  /** Show the browser of this chat ({base, wsId}); `name` returns its title. */
  show(ctx, name) {
    this.name = name || null;
    const feed = feedFor(ctx);
    if (feed === this.feed) {
      this.render(feed);
      return;
    }
    this.release();
    this.feed = feed;
    feed.users.add(this);
    this.markEl.hidden = true;
    this.canvas.width = 0;
    this.render(feed);
    this.draw(feed.picture);
    this.sync();
  }

  /** Show no chat's browser. */
  clear() {
    this.release();
    this.name = null;
    this.markEl.hidden = true;
    this.canvas.width = 0;
    this.render(NO_FEED);
  }

  /** Stop using the chat's feed, before showing another or for good. */
  release() {
    if (!this.feed) return;
    this.feed.remove(this);
    this.feed.users.delete(this);
    this.feed = null;
  }

  sync() {
    if (!this.feed) return;
    const watching = this.feed.views.has(this);
    if (this.visible && !watching) this.feed.add(this);
    if (!this.visible && watching) this.feed.remove(this);
  }

  render(feed) {
    const url = redactCredentials(feed.page.url);
    this.root.dataset.state = feed.state;
    this.stateEl.textContent = STATE_TEXT[feed.state];
    const known = feed.page.url || feed.page.title;
    this.chatEl.textContent = this.name ? this.name() : "";
    this.addressEl.textContent = !known
      ? ""
      : this.root.dataset.full === "true"
        ? url || addressOf("")
        : addressOf(feed.page.url);
    this.hostEl.title = url;
    this.hostEl.hidden = !known;
    this.titleEl.textContent = feed.page.title;
    this.canvas.setAttribute(
      "aria-label",
      "Picture of the browser" + (feed.page.title ? ": " + feed.page.title : ""),
    );
    this.emptyEl.textContent = EMPTY_TEXT[feed.state] || "";
    this.emptyEl.hidden = !!feed.picture;
    this.frameEl.hidden = !feed.picture;
    this.renderControls(feed);
  }

  draw(picture) {
    if (!picture) return;
    if (
      this.canvas.width !== picture.width ||
      this.canvas.height !== picture.height
    ) {
      this.canvas.width = picture.width;
      this.canvas.height = picture.height;
    }
    this.canvas.getContext("2d").drawImage(picture, 0, 0);
    this.emptyEl.hidden = true;
    this.frameEl.hidden = false;
  }

  /** A ring where the agent just clicked or typed. */
  mark(at) {
    this.markEl.style.left = at.left + "%";
    this.markEl.style.top = at.top + "%";
    this.markEl.hidden = true;
    void this.markEl.offsetWidth; // restarts the animation
    this.markEl.hidden = false;
    clearTimeout(this.markTimer);
    this.markTimer = setTimeout(() => {
      this.markEl.hidden = true;
    }, MARK_MS);
  }
}

/** The way to the live view from the step that used the browser. */
export function buildBrowserCard(onOpen) {
  const card = make("button", "browser-card", "Show browser");
  card.type = "button";
  card.addEventListener("click", () => onOpen());
  return card;
}

/**
 * The side panel's Live tab, which exists from the first use on.  It follows
 * the focused chat, so another chat's view never stands beside it.
 */
export class BrowserPanel {
  /**
   * @param {RightPanel} panel
   * @param {{isWide: () => boolean, nameOf: (wsId: string) => string,
   *   view: () => object}} opts `view` makes what it shows (live_view.js)
   */
  constructor(panel, opts) {
    this.panel = panel;
    this.opts = opts;
    this.view = null;
    this.shown = new Set(); // chats that opened it, with the turn
    this.wsId = null; // the chat it stands beside
  }

  /**
   * Returns "shown", "closed" if the person closed it in this turn, or "" when
   * there is no room.  `auto` (the agent uses it) never covers the chat or
   * another tab.
   */
  open(ctx, auto, turn) {
    const { panel } = this;
    const key = [ctx.base || "", ctx.wsId, turn].join("/");
    if (!panel.hasRoom()) return "";
    const showing = panel.isOpen() && panel.active === "browser";
    if (auto && !showing) {
      if (!this.opts.isWide() || panel.isOpen()) return "";
      if (this.shown.has(key)) return "closed";
    }
    this.shown.add(key);
    if (!this.view) {
      this.view = this.opts.view();
      panel.addTab("browser", "Live").append(this.view.root);
    }
    this.follow(ctx);
    if (!showing) panel.show("browser");
    return "shown";
  }

  /** This chat has the focus now. */
  follow(ctx) {
    this.wsId = ctx.wsId;
    if (this.view) this.view.show(ctx, () => this.opts.nameOf(ctx.wsId));
  }

  /**
   * The focus moved to the pane `active` ({type, rawId} or null).  Beside
   * settings or a preview the last chat's browser stays, unless it was closed.
   */
  focusOn(active, paneOf) {
    const type = active && active.type;
    if (type === "interactive") {
      const ctl = paneOf(type, active.rawId)?._ctl;
      if (ctl) {
        this.follow({ base: ctl.base, wsId: active.rawId });
        return;
      }
    } else if (
      type !== "coordinator" &&
      (!this.wsId || paneOf("interactive", this.wsId))
    ) {
      return;
    }
    this.wsId = null;
    if (this.view) this.view.clear();
  }
}
