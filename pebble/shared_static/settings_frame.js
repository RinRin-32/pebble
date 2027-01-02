// The settings page: opened from the person's icon, over the whole window.
// A modal dialog, so the chat behind it and its shortcuts stand still.
// What is on the pages comes from window.TS_SETTINGS (console/settings_pages.js):
//   groups()  -> [{ title, pages: [{ id, label, icon, lead, render, value }] }]
//   find(id)  -> the page for an id this person may open, else null
// A page with a `parent` is not in the menu; it leads back to that page.
// `menu` is the entry that stays marked then, `name` what "back" calls a page.
// The address says where one is: #settings, #settings/voice.

const PHONE = "(max-width: 768px)";
const SVG = "http://www.w3.org/2000/svg";

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text) node.textContent = text;
  return node;
}

function button(cls, text, onClick) {
  const b = el("button", cls, text);
  b.type = "button";
  b.addEventListener("click", onClick);
  return b;
}

function icon(path) {
  const svg = document.createElementNS(SVG, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  const p = document.createElementNS(SVG, "path");
  p.setAttribute("d", path);
  svg.append(p);
  return svg;
}

const SIGN_OUT = "M14 4h5v16h-5M10 8l-4 4 4 4M6 12h9";

export class SettingsFrame {
  /** `dock` is the phone's bottom row; `signOut` ends the session. */
  constructor(content, { dock, signOut }) {
    this.content = content;
    this.signOut = signOut;
    this.phone = window.matchMedia(PHONE);
    this.depth = 0; // how many steps back leave the settings
    this.after = null; // set while such a step is under way
    this.page = null;

    this.dialog = el("dialog", "settings");
    this.dialog.setAttribute("aria-label", "Settings");
    this.back = button("set-bar-btn", "‹", () => this.toList());
    this.back.setAttribute("aria-label", "Back");
    this.title = el("span", "set-bar-title");
    this.title.setAttribute("aria-hidden", "true");
    this.close = button("set-bar-btn", "×", () => this.leave());
    this.close.setAttribute("aria-label", "Close settings");
    const bar = el("div", "set-bar");
    bar.append(this.back, this.title, this.close);
    this.side = el("nav", "set-side");
    this.side.setAttribute("aria-label", "Settings");
    this.main = el("main", "set-main");
    this.dialog.append(bar, this.side, this.main, dock);
    document.body.append(this.dialog);

    this.dialog.addEventListener("cancel", (e) => {
      e.preventDefault();
      this.leave();
    });
    // A browser may close it by itself on a second Escape.
    this.dialog.addEventListener("close", () => {
      if (this.page !== null) this.leave();
    });
    // Until something is done here, the entry that has the focus wears no ring.
    for (const what of ["keydown", "pointerdown"])
      this.dialog.addEventListener(what, () => delete this.dialog.dataset.fresh, true);
    this.phone.addEventListener("change", () => this.turned());
    // The sign-in form cannot be reached under a modal dialog.
    window.addEventListener("pebble:signed-out", () => {
      this.after = null; // its step back is not reported while signing in
      this.hide();
    });
  }

  /** Open at a page; without one a phone shows the list.  Going back from the
      page of one person or role leads to where it was opened. */
  open(id = "") {
    if (this.after) return;
    const from = this.page;
    if (from !== null && id && history.state.from === id) {
      history.back();
      return;
    }
    const page = this.content.find(id);
    const inPlace =
      from !== null && !this.phone.matches && !(page && page.parent);
    const depth = inPlace ? this.depth : this.depth + 1;
    this.show(id, depth);
    history[inPlace ? "replaceState" : "pushState"](
      { view: "settings", page: this.page, depth, from: inPlace ? null : from },
      "",
      this.address(),
    );
  }

  /** After a page load or a sign-in: what the address asks for. */
  openFromAddress() {
    const m = /^#settings(?:\/([\w-]*))?$/.exec(location.hash);
    if (!m) return false;
    const old = history.state;
    const depth = old && old.view === "settings" ? old.depth : 0;
    this.show(m[1] || "", depth);
    history.replaceState(
      { view: "settings", page: this.page, depth, from: depth ? old.from : null },
      "",
      this.address(),
    );
    return true;
  }

  /** Close, then do `then` (which may change the address itself). */
  leave(then) {
    if (this.after || this.page === null) return;
    const steps = this.depth;
    this.hide();
    if (steps) {
      this.after = then || (() => {});
      history.go(-steps);
      return;
    }
    this.clearAddress();
    if (then) then();
  }

  clearAddress() {
    history.replaceState(
      { view: "home" },
      "",
      location.pathname + location.search,
    );
  }

  /** The browser went back or forward.  True: it was about the settings. */
  onPopState(state) {
    const after = this.after;
    if (after) {
      this.after = null;
      // The settings were opened by their address, so that is still there.
      if (state && state.view === "settings") this.clearAddress();
      after();
      return true;
    }
    if (state && state.view === "settings") {
      this.show(state.page, state.depth);
      return true;
    }
    if (this.openFromAddress()) return true;
    if (this.page === null) return false;
    this.hide();
    return true;
  }

  address() {
    return "#settings" + (this.page ? "/" + this.page : "");
  }

  toList() {
    if (this.depth > 1) history.back();
    else {
      const page = this.page && this.content.find(this.page);
      this.show((page && page.parent) || "", this.depth);
      history.replaceState(
        { view: "settings", page: this.page, depth: this.depth },
        "",
        this.address(),
      );
    }
  }

  /** What is at the top of page `id`, once it is known. */
  describe(id, { label, lead, face = "" }) {
    if (this.page !== id) return;
    this.title.textContent = this.heading.textContent = label;
    this.lead.textContent = lead;
    this.face.textContent = face;
    this.face.hidden = !face;
  }

  hide() {
    this.page = null;
    this.depth = 0;
    if (this.dialog.open) this.dialog.close();
    this.main.replaceChildren(); // a typed token must not stay behind
  }

  show(id, depth) {
    const phone = this.phone.matches;
    const page =
      id || !phone ? this.content.find(id) || this.content.find("general") : null;
    const wasOpen = this.dialog.open;
    const before = this.page;
    this.page = page ? page.id : "";
    this.depth = depth;
    this.dialog.dataset.view = page ? "page" : "list";
    this.title.textContent = page ? page.label : "Settings";
    this.renderSide(page ? page.menu || page.parent || page.id : "");
    this.main.replaceChildren();
    if (page) {
      const box = el("div", "set-page");
      const above = page.parent && this.content.find(page.parent);
      if (above)
        box.append(
          button("set-back", "‹ " + (above.name || above.label), () => this.open(above.id)),
        );
      this.heading = el("h2");
      this.heading.tabIndex = -1;
      this.lead = el("p", "set-lead");
      this.face = el("span", "set-face");
      this.face.setAttribute("aria-hidden", "true");
      const words = el("div");
      words.append(this.heading, this.lead);
      const head = el("div", "set-head");
      head.append(this.face, words);
      const root = el("div", "set-body");
      box.append(head, root);
      this.main.append(box);
      this.main.scrollTop = 0;
      this.describe(this.page, page);
      page.render(root);
    }
    if (!wasOpen) {
      this.dialog.dataset.fresh = "";
      this.dialog.showModal();
    }
    const at = (key) => this.side.querySelector(`[data-page="${key}"]`);
    const target =
      page && (phone || page.parent)
        ? this.heading
        : at((page && page.menu) || this.page) || at(before) || this.close;
    target.focus();
  }

  /** The width changed.  An open page stays, with what is typed in it. */
  turned() {
    if (this.page === null) return;
    const page = this.page && this.content.find(this.page);
    if (!page) {
      this.show(this.page, this.depth);
      return;
    }
    const inSide = this.side.contains(document.activeElement);
    this.renderSide(page.menu || page.parent || page.id);
    if (inSide) this.heading.focus(); // a phone does not show the menu now
  }

  renderSide(current) {
    const scroll = this.side.scrollTop;
    this.side.replaceChildren(
      button("set-back", "‹ Back to the chat", () => this.leave()),
      el("h1", "", "Settings"),
    );
    for (const group of this.content.groups()) {
      if (group.title) this.side.append(el("h2", "set-group", group.title));
      const box = el("div", "set-box");
      for (const page of group.pages) {
        const b = button("set-nav", "", () => this.open(page.id));
        b.dataset.page = page.id;
        if (page.id === current) b.setAttribute("aria-current", "page");
        b.append(icon(page.icon), el("span", "set-nav-label", page.label));
        if (this.phone.matches && !current && page.value) {
          const value = el("span", "set-nav-value");
          b.append(value);
          Promise.resolve(page.value())
            .then((text) => (value.textContent = text))
            .catch(() => {}); // the page itself says what is wrong
        }
        box.append(b);
      }
      this.side.append(box);
    }
    const out = button("set-nav set-out", "", () => this.leave(this.signOut));
    out.append(icon(SIGN_OUT), el("span", "set-nav-label", "Sign out"));
    const box = el("div", "set-box");
    box.append(out);
    this.side.append(box);
    this.side.scrollTop = scroll;
  }
}
