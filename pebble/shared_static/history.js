// The side menu's history: the user's pinned and recent sessions, on every
// device (console/history.py).  Live sessions carry their state from Tier-1.

import { authFetch } from "./auth.js";
import { glyph } from "./rail.js";
import { showToast } from "./toast.js";

const FEW = 8; // recents shown on desktop before "Show all"

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

function liveSessions(TS) {
  const live = new Map();
  const cs = TS.getClusterState ? TS.getClusterState() : null;
  for (const node of Object.values((cs && cs.nodes) || {}))
    for (const ws of node.workstreams || []) live.set(ws.id, ws);
  return live;
}

export function mountHistory(root, paneManager) {
  const TS = window.TS_APP || {};
  let data = null;
  let live = new Map();
  let liveKey = null;
  let pinsOpen = true;
  let showAll = false;
  let query = "";
  let loading = false;
  let again = false;

  const filter = el("input", "hist-filter");
  filter.type = "search";
  filter.placeholder = "Search sessions";
  filter.setAttribute("aria-label", "Search sessions");
  filter.hidden = true;
  const list = el("div", "hist-lists");
  root.append(filter, list);
  root.hidden = true;

  filter.addEventListener("input", () => {
    query = filter.value.trim().toLowerCase();
    render();
  });
  filter.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    e.stopPropagation(); // clears the search, not the whole menu
    toggleSearch(false);
  });

  function toggleSearch(on) {
    filter.hidden = !on;
    if (on) filter.focus();
    else if (query) {
      filter.value = query = "";
      render();
    }
  }

  function setPin(row, pinned) {
    authFetch("/v1/api/history/pins/" + encodeURIComponent(row.ws_id), {
      method: pinned ? "PUT" : "DELETE",
    })
      .then((r) => {
        if (!r.ok) throw new Error(String(r.status));
        return refresh();
      })
      .catch(() => showToast("Could not change the pin", "error"));
  }

  function rowEl(row, pinned) {
    const ws = live.get(row.ws_id);
    const state = ws ? ws.state || "idle" : "";
    const title = (ws && (ws.name || ws.title)) || row.title || "Untitled";
    const active = paneManager.getActive();
    const li = el("li", "hist-row");
    if (ws) li.classList.add("is-live");
    if (active && active.rawId === row.ws_id) li.classList.add("open");
    const open = el("button", "hist-open");
    open.type = "button";
    open.title = title;
    if (state === "running" || state === "thinking") {
      const spin = el("span", "hist-spin");
      spin.setAttribute("aria-hidden", "true");
      open.append(spin);
      open.setAttribute("aria-label", title + ", " + state);
    } else if (state === "attention" || state === "error") {
      open.append(glyph(state));
      open.setAttribute("aria-label", title + ", " + state);
    } else {
      const chat = el("span", "hist-chat");
      chat.setAttribute("aria-hidden", "true");
      open.append(chat);
    }
    open.append(el("span", "hist-title", title));
    open.addEventListener("click", () => {
      if (ws && ws.kind !== "coordinator")
        paneManager.openPane("interactive", row.ws_id, { nodeId: ws.node });
      else if (ws) paneManager.openPane("coordinator", row.ws_id);
      else TS.openSavedSession(row);
    });
    const pin = el("button", "hist-pin");
    pin.type = "button";
    pin.title = pinned ? "Unpin" : "Pin";
    pin.setAttribute("aria-label", pin.title + " " + title);
    pin.setAttribute("aria-pressed", String(pinned));
    pin.addEventListener("click", () => setPin(row, !pinned));
    li.append(open, pin);
    return li;
  }

  function rowsEl(rows, pinned) {
    const ul = el("ul", "hist-list" + (pinned ? " is-pinned" : ""));
    let dormant = 0;
    for (const row of rows) {
      const li = rowEl(row, pinned);
      // Desktop lists live sessions under Workspaces already (shell.css).
      if (!pinned && !live.has(row.ws_id) && ++dormant > FEW)
        li.classList.add("is-extra");
      ul.append(li);
    }
    return ul;
  }

  function render() {
    if (!data) return;
    const match = (row) => {
      const ws = live.get(row.ws_id);
      const title = (ws && (ws.name || ws.title)) || row.title || "";
      return title.toLowerCase().includes(query);
    };
    const pinned = data.pinned.filter(match);
    const recent = data.recent.filter(match);
    list.replaceChildren();
    list.classList.toggle("is-all", showAll || !!query);
    root.hidden = !(data.pinned.length || data.recent.length);
    if (pinned.length) {
      const head = el("button", "hist-head", "Pinned");
      head.type = "button";
      head.setAttribute("aria-expanded", String(pinsOpen));
      head.addEventListener("click", () => {
        pinsOpen = !pinsOpen;
        render();
      });
      list.append(head);
      if (pinsOpen) list.append(rowsEl(pinned, true));
    }
    if (recent.length) {
      const head = el("div", "hist-head", "Recents");
      const find = el("button", "hist-find");
      find.type = "button";
      find.title = "Search sessions";
      find.setAttribute("aria-label", "Search sessions");
      find.addEventListener("click", () => toggleSearch(filter.hidden));
      head.append(find);
      const ul = rowsEl(recent, false);
      list.append(head, ul);
      if (ul.querySelector(".is-extra") && !showAll && !query) {
        const more = el("button", "hist-more", "Show all");
        more.type = "button";
        more.addEventListener("click", () => {
          showAll = true;
          render();
        });
        list.append(more);
      }
    }
    if (query && !pinned.length && !recent.length)
      list.append(el("p", "hist-none", "No sessions match"));
  }

  function refresh() {
    if (loading) {
      again = true;
      return Promise.resolve();
    }
    loading = true;
    return authFetch("/v1/api/history")
      .then((r) => (r.ok ? r.json() : null)) // the standalone node UI has none
      .then((got) => {
        if (got) data = got;
        render();
      })
      .catch(() => {})
      .finally(() => {
        loading = false;
        if (!again) return;
        again = false;
        refresh();
      });
  }

  // Tier-1 repaints often: reload only when a session appears, ends or is
  // renamed; otherwise just repaint its state.
  if (TS.onRender)
    TS.onRender(() => {
      live = liveSessions(TS);
      const key = [...live.values()].map((w) => w.id + (w.name || "")).join();
      if (key !== liveKey) {
        liveKey = key;
        refresh();
      } else render();
    });
  paneManager.onActiveChange(render);
  if (window.TS_LOGIN) window.TS_LOGIN.subscribe(refresh);
  return { refresh, search: () => toggleSearch(true) };
}
