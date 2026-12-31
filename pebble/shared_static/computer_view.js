// The window of the owner's Mac that the agent got last: one picture per step,
// with a mark where it clicked.  The chat's events only say that there is a new
// one; the server gives it to the chat's owner alone, so nobody else sees more
// than "nothing here".  App names come from the Mac and are only set as text.

import { authFetch } from "./auth.js";

const JPEG = "data:image/jpeg;base64,";

function make(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

/** The newest picture of one chat ({base, wsId}). */
export class ComputerFeed {
  constructor(ctx) {
    this.url =
      (ctx.base || "") +
      "/v1/api/workstreams/" +
      encodeURIComponent(ctx.wsId) +
      "/computer";
    this.shot = null;
    this.denied = false; // somebody else's Mac
    this.loading = null;
    this.again = false;
    this.person = 0; // counts up when somebody else may sit here
  }

  forget() {
    this.person++;
    this.shot = null;
    this.denied = false;
  }

  /** Fetch it; true if there is one to show.  Several calls at once are one. */
  refresh() {
    this.again = true;
    this.loading ||= this.load().finally(() => {
      this.loading = null;
    });
    return this.loading;
  }

  async load() {
    while (this.again && !this.denied) {
      this.again = false;
      const { person } = this;
      try {
        const r = await authFetch(this.url, { cache: "no-store" });
        const { view } = await r.json();
        if (person !== this.person) return false;
        this.denied = r.status === 404;
        this.shot = this.denied ? null : view || this.shot;
      } catch {
        return false; // the last one stays; the next step asks again
      }
    }
    return !!this.shot && !this.denied;
  }
}

export class ComputerView {
  constructor() {
    this.root = make("div", "computer-view");
    this.appEl = make("span", "computer-app");
    this.deviceEl = make("span", "computer-device");
    this.stepEl = make("span", "computer-step");
    const bar = make("div", "browser-bar");
    bar.append(this.appEl, this.deviceEl, this.stepEl);
    this.img = make("img", "computer-img");
    this.markEl = make("span", "computer-mark");
    this.frameEl = make("div", "computer-frame");
    this.frameEl.append(this.img, this.markEl);
    this.emptyEl = make("div", "browser-empty");
    const stage = make("div", "computer-stage");
    stage.append(this.frameEl, this.emptyEl);
    this.root.append(bar, stage);
    this.render(null);
  }

  render(shot) {
    const image = shot && String(shot.image || "");
    const seen = !!image && image.startsWith(JPEG);
    this.appEl.textContent = shot ? shot.app || "An app" : "";
    this.deviceEl.textContent = shot && shot.device ? "on " + shot.device : "";
    this.stepEl.textContent =
      shot && shot.steps > 1 ? shot.step + " of " + shot.steps : "";
    this.frameEl.hidden = !seen;
    if (seen) this.img.src = image;
    else this.img.removeAttribute("src");
    this.img.alt = shot ? "Picture of " + (shot.app || "an app") : "";
    const at = shot && shot.mark;
    this.markEl.hidden = !at;
    if (at) {
      this.markEl.style.left = at.left + "%";
      this.markEl.style.top = at.top + "%";
    }
    this.emptyEl.hidden = seen;
    this.emptyEl.textContent = shot
      ? "No picture: the model works from the names of buttons and fields."
      : "No app has been used in this chat.";
  }
}
