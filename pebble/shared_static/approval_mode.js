// How this chat asks for approval: Ask, Auto or Full access
// (docs/auto-approve.md).  A choice at the message box, and a banner while
// full access is on.
//
// The state stored on the server is the only copy; this mirrors it.  It is read
// on every connect and every 15 seconds, because another tab, a phone or an
// admin can change it.  A failed read says so in danger styling: a chat that
// may be approving its own calls must never look like one that is not.

import { authFetch } from "./auth.js";
import { showToast } from "./toast.js";

const LABELS = { ask: "Ask", auto: "Auto", full_access: "Full access" };
const DONE = {
  ask: "Every tool call that needs approval asks you",
  auto: "Routine calls run by themselves, the rest asks you",
  full_access: "Full access is on: tool calls run without approval",
};
const POLL_MS = 15000;

const CONFIRM_FULL_ACCESS =
  "Turn on FULL ACCESS for this chat?\n\n" +
  "Every tool call it makes from now on runs WITHOUT asking you, " +
  "including any approval card already waiting. Deny policies still " +
  "apply and a token-budget override still asks.\n\n" +
  "This is recorded in the audit log under your name.";

function describe(state) {
  if (state.never_asks)
    return "This chat was created to approve every call. That cannot be changed here.";
  if (state.mode === "auto" && !state.judge)
    return "Auto needs the judge, which is off on this server. Every call asks you.";
  const what =
    state.mode === "auto"
      ? "Routine calls run when the judge finds them safe. Everything else asks you."
      : state.mode === "full_access"
        ? "Tool calls run without approval."
        : "Every tool call that needs approval asks you.";
  return state.from_server ? what + " (This server's setting.)" : what;
}

export class ApprovalMode {
  // url: () => address of …/approval-mode, "" while there is no chat.
  constructor(url) {
    this._url = url;
    this._state = null;
    this._timer = null;
    this._turn = 0; // answers to older requests are dropped

    this.bar = document.createElement("div");
    this.bar.className = "pb-fa-bar";
    this.bar.hidden = true;

    this.select = document.createElement("select");
    this.select.className = "composer-approval";
    this.select.setAttribute("aria-label", "How this chat asks for approval");
    this.select.hidden = true;
    this.select.addEventListener("change", () => this.set(this.select.value));
  }

  // Beside the model and project in the composer's row.
  mount(composer) {
    const after = composer.projectChipEl || composer.modelChipEl;
    composer.actionsRowEl.insertBefore(
      this.select,
      after ? after.nextSibling : composer.sendBtn,
    );
  }

  start() {
    this.refresh();
    if (!this._timer) this._timer = setInterval(() => this.refresh(), POLL_MS);
  }

  stop() {
    clearInterval(this._timer);
    this._timer = null;
    this._turn++;
  }

  _request(options) {
    const url = this._url();
    const turn = ++this._turn;
    return authFetch(url, options)
      .then((r) =>
        r
          .json()
          .catch(() => ({}))
          .then((data) => ({ status: r.status, data: data || {} })),
      )
      .catch(() => ({ status: 0, data: { error: "server unreachable" } }))
      .then((answer) =>
        turn === this._turn && url === this._url() ? answer : null,
      );
  }

  refresh() {
    if (!this._url()) return Promise.resolve();
    return this._request().then((answer) => {
      if (!answer) return;
      const { status, data } = answer;
      if (status === 200 && data.ok) this._paint(data);
      // Not signed in yet, or the chat is gone: nothing to show.
      else if (status === 401 || status === 404) this._paint(null);
      else this._paint({ unknown: true, error: data.error });
    });
  }

  set(mode) {
    if (!this._url()) return Promise.resolve();
    if (mode === "full_access" && !window.confirm(CONFIRM_FULL_ACCESS)) {
      this._paint(this._state);
      return Promise.resolve();
    }
    this.select.disabled = true;
    return this._request({
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode }),
    }).then((answer) => {
      if (!answer) return this.refresh();
      const { data } = answer;
      if (data.ok) {
        this._paint(data);
        showToast(data.judge || mode !== "auto" ? DONE[mode] : describe(data));
        return;
      }
      // Failing to switch back is the dangerous one: say so, and show what
      // is actually stored.
      showToast(
        "NOT changed to " +
          LABELS[mode] +
          ": " +
          (data.error || "unknown error"),
        "error",
      );
      return this.refresh();
    });
  }

  _paint(state) {
    this._state = state;
    this._paintSelect(state);
    this._paintBar(state);
  }

  _paintSelect(state) {
    const select = this.select;
    select.hidden = !state;
    if (!state) return;
    const modes = state.unknown
      ? []
      : state.never_asks
        ? [["", "Never asks"]]
        : Object.keys(LABELS)
            // The current one is always there, also for who may not choose it.
            .filter((m) => m === state.mode || state.allowed.includes(m))
            .map((m) => [
              m,
              m === "auto" && !state.judge ? "Auto, judge off" : LABELS[m],
            ]);
    if (state.unknown) modes.push(["", "Unknown"]);
    // An open list would close when its options are replaced by a poll.
    const key = JSON.stringify(modes);
    if (select.dataset.modes !== key) {
      select.dataset.modes = key;
      select.replaceChildren(
        ...modes.map(([value, label]) => {
          const option = document.createElement("option");
          option.value = value;
          option.textContent = label;
          return option;
        }),
      );
    }
    select.value = state.unknown || state.never_asks ? "" : state.mode;
    select.disabled =
      !!state.unknown ||
      !!state.never_asks ||
      !state.allowed.some((m) => m !== state.mode);
    select.dataset.mode = state.unknown
      ? "unknown"
      : state.never_asks
        ? "full_access"
        : state.mode;
    select.title = state.unknown ? "" : describe(state);
  }

  _paintBar(state) {
    const bar = this.bar;
    let kind = "";
    let message = "";
    let label = "Turn off";
    let act = () => this.set("ask");
    if (state && state.unknown) {
      kind = "unknown";
      message =
        "⚠ Could not read how this chat approves" +
        (state.error ? " (" + state.error + ")" : "") +
        ". It may be approving its own tool calls.";
      label = "Retry";
      act = () => this.refresh();
    } else if (state && state.armed) {
      kind = "armed";
      message =
        "⚠ FULL ACCESS: tool calls in this chat run without approval" +
        (state.changed_by ? ". Turned on by " + state.changed_by : "") +
        (state.changed_at ? " at " + state.changed_at : "") +
        ". Budget overrides still ask.";
    } else if (state && state.suspended) {
      kind = "suspended";
      message =
        "Full access is on but SUSPENDED: " +
        (state.changed_by || "the user who turned it on") +
        " may no longer use it, so tool calls ask again.";
    }
    bar.hidden = !kind;
    bar.replaceChildren();
    if (!kind) {
      bar.removeAttribute("data-state");
      return;
    }
    bar.dataset.state = kind;
    bar.setAttribute("role", kind === "suspended" ? "status" : "alert");
    const text = document.createElement("span");
    text.className = "pb-fa-text";
    text.textContent = message;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "pb-fa-btn";
    btn.textContent = label;
    btn.addEventListener("click", act);
    bar.append(text, btn);
  }
}
