/* Admin panel — user & token management for pebble console */

let _adminTab = "policies";
let _adminUsers = [];
// In-flight /admin/users request, so N pickers opening at once make ONE call
// and none of them race each other's writes to _adminUsers.
let _adminUsersInFlight = null;

// Every user picker in the console reads _adminUsers. Only the Users page once
// filled it, so opening Tokens (or Channels, or the audit filter) first showed
// an empty dropdown until you visited Users and came back — the list was not
// slow, it had never been requested.
//
// One loader, used by all of them. Cached because the answer rarely changes
// and the pickers are opened constantly; refreshable because "rarely" is not
// "never", and a user created in this session must appear without a reload.
function _ensureAdminUsers(force) {
  if (!force && _adminUsers.length) return Promise.resolve(_adminUsers);
  if (_adminUsersInFlight) return _adminUsersInFlight;
  _adminUsersInFlight = authFetch("/v1/api/admin/users")
    .then(function (r) {
      return r.ok ? r.json() : { users: [] };
    })
    .then(function (data) {
      _adminUsersInFlight = null;
      _adminUsers = data.users || [];
      return _adminUsers;
    })
    .catch(function () {
      // Keep the last known list rather than blanking the picker: a dropdown
      // that empties itself on one failed refresh is worse than a slightly
      // stale one, because the operator cannot tell which happened.
      _adminUsersInFlight = null;
      return _adminUsers;
    });
  return _adminUsersInFlight;
}

// Fill a <select> with users, keeping whatever was selected.
//
// Painted from cache FIRST when the cache is warm, then again once the
// refresh lands. The fetch is ~11ms server-side, so what reads as slowness is
// the empty-then-fill repaint on every single tab visit, not the request.
function _fillUserSelect(selectId, placeholder) {
  const sel = document.getElementById(selectId);
  if (!sel) return;
  const paint = function (users) {
    const current = sel.value;
    setSafeHtml(sel, '<option value="">' + escapeHtml(placeholder) + "</option>");
    for (let i = 0; i < users.length; i++) {
      const u = users[i];
      const opt = document.createElement("option");
      opt.value = u.user_id;
      opt.textContent = u.display_name ? u.username + " (" + u.display_name + ")" : u.username;
      sel.appendChild(opt);
    }
    if (current) sel.value = current;
  };
  if (_adminUsers.length) paint(_adminUsers);
  _ensureAdminUsers().then(paint);
}
let _confirmCallbackFn = null;

// ---------------------------------------------------------------------------
// The admin tabs and the right each one needs.  What leads to them is in
// settings_pages.js (ADMIN).
// ---------------------------------------------------------------------------
const ADMIN_IA = [
  {
    group: "Identity",
    tabs: [
      { tab: "users", label: "Users", perm: "admin.users" },
      { tab: "tokens", label: "API Tokens", perm: "admin.users" },
      { tab: "channels", label: "Channels", perm: "admin.users" },
    ],
  },
  {
    group: "Agents",
    tabs: [
      { tab: "coding-jobs", label: "Coding Jobs", perm: "admin.users" },
      { tab: "knowledge", label: "Knowledge", perm: "admin.users" },
      { tab: "skills-graph", label: "Skills", perm: "admin.users" },
    ],
  },
  {
    group: "Automation",
    tabs: [
      { tab: "schedules", label: "Schedules", perm: "admin.schedules" },
      { tab: "watches", label: "Watches", perm: "admin.watches" },
    ],
  },
  {
    group: "Governance",
    tabs: [
      { tab: "projects", label: "Projects", perm: "project.read" },
      { tab: "personas", label: "Personas", perm: "persona.read" },
      { tab: "roles", label: "Roles", perm: "admin.roles" },
      { tab: "policies", label: "Policies", perm: "admin.policies" },
      {
        tab: "prompt-policies",
        label: "Prompts",
        perm: "admin.prompt_policies",
      },
      { tab: "judge", label: "Judge", perm: "admin.judge" },
    ],
  },
  {
    group: "Extensions",
    tabs: [
      { tab: "skills", label: "Skills", perm: "admin.skills" },
      { tab: "mcp", label: "MCP Servers", perm: "admin.mcp" },
    ],
  },
  {
    group: "Observe",
    tabs: [
      { tab: "usage", label: "Usage", perm: "admin.usage" },
      { tab: "audit", label: "Audit", perm: "admin.audit" },
      { tab: "memories", label: "Memories", perm: "admin.memories" },
    ],
  },
  {
    group: "System",
    tabs: [
      { tab: "models", label: "Models", perm: "admin.models" },
      { tab: "node-metadata", label: "Nodes", perm: "admin.nodes" },
      { tab: "settings", label: "Settings", perm: "admin.settings" },
      { tab: "tls", label: "TLS", perm: "admin.settings" },
    ],
  },
];

function _adminTabMeta(tab) {
  for (const grp of ADMIN_IA) {
    for (const t of grp.tabs) if (t.tab === tab) return t;
  }
  return null;
}

// Rights not known yet (before the first whoami) allow nothing, or everybody
// would see the whole menu for a moment.
function adminTabAllowed(tab) {
  const raw = sessionStorage.getItem("turnstone_permissions") || "";
  const meta = _adminTabMeta(tab);
  return Boolean(meta) && raw.split(",").indexOf(meta.perm) >= 0;
}

function _firstAllowedAdminTab() {
  for (const grp of ADMIN_IA) {
    for (const t of grp.tabs)
      if (adminTabAllowed(t.tab) && !window.TS_SETTINGS.has(t.tab)) return t.tab;
  }
  return null;
}

// Seam for the shell and the settings page: which tabs there are, for whom, and
// how to open one.
window.TS_ADMIN = window.TS_ADMIN || {};
window.TS_ADMIN.meta = _adminTabMeta;
window.TS_ADMIN.isTabAllowed = adminTabAllowed;
window.TS_ADMIN.getActiveTab = function () {
  return _adminTab;
};
window.TS_ADMIN.openTab = function (tab) {
  showAdmin(tab);
};

// ---------------------------------------------------------------------------
// View switching (called from app.js showHome/drillDown pattern + the rail)
// ---------------------------------------------------------------------------

function showAdmin(tab) {
  // Tabs of old that are pages of the settings now.
  if (tab && window.TS_SETTINGS.has(tab)) {
    window.TS_SHELL.settings.open(tab);
    return;
  }
  if (tab && !adminTabAllowed(tab)) return;
  if (!tab && !_firstAllowedAdminTab()) {
    window.TS_SHELL.settings.open();
    return;
  }
  // The admin surface is a singleton pane now — the L-shell PaneManager owns
  // show/hide and the settings page is its navigation.  Open/focus the
  // pane (its onMount adopts #view-admin), then activate a tab the user may see.
  const pm = window.TS_SHELL && window.TS_SHELL.panes;
  if (pm && pm.hasType("admin")) pm.openPane("admin");

  switchAdminTab(tab || _adminTabToShow());
}

function _adminTabToShow() {
  return adminTabAllowed(_adminTab) ? _adminTab : _firstAllowedAdminTab();
}

// The pane is back after a reload, before anybody chose a tab.
let _adminTabShown = false;
window.TS_ADMIN.fill = function () {
  const tab = _adminTabToShow();
  if (!_adminTabShown && tab) switchAdminTab(tab);
};

function switchAdminTab(tab) {
  const tabChanged = tab !== _adminTab;
  _adminTab = tab;
  _adminTabShown = true;
  const panels = [
    "projects",
    "personas",
    "policies",
    "skills",
    "usage",
    "audit",
    "memories",
    "mcp",
    "prompt-policies",
    "judge",
  ];
  for (let p = 0; p < panels.length; p++) {
    const el = document.getElementById("admin-" + panels[p]);
    if (el) el.style.display = panels[p] === tab ? "" : "none";
  }

  // One #admin-content scroller serves every panel — a leftover offset from
  // a tall tab must not carry into the next (the app.js #main reset is the
  // precedent for pane-local navigation).  Same-tab re-entry (showAdmin on
  // pane focus) keeps the user's place.
  if (tabChanged) {
    const contentEl = document.getElementById("admin-content");
    if (contentEl) contentEl.scrollTop = 0;
  }

  if (tab === "policies") loadGovPolicies();
  if (tab === "usage") loadGovUsage();
  if (tab === "audit") {
    _populateAuditUserFilter();
    loadGovAudit();
  }
  if (tab === "memories") loadAdminMemories();
  if (tab === "prompt-policies") loadPromptPolicies();
  if (tab === "judge") loadJudgeTab();
}

// ---------------------------------------------------------------------------
// Row action overflow menu (kebab)
// ---------------------------------------------------------------------------
// Shared affordance for every admin table's ACTIONS column.  _kebabMenu()
// returns the markup string; _kebabMenuEl() the equivalent DOM node for the
// few tables that build rows with createElement.  Each menu item carries the
// SAME data-* attribute its inline-button predecessor had, so every existing
// click binding (querySelectorAll('[data-...]')) keeps working untouched —
// only the markup generation changes.  _initKebabMenus() wires open/close,
// outside-click, Escape, scroll/resize dismissal, viewport-aware flip-up, and
// arrow-key navigation once, via document-level delegation, so it covers rows
// rendered by both admin.js and governance.js.

let _kebabInit = false;
// Tracks whether any menu is open, so the high-frequency scroll/resize
// dismiss listeners can skip the DOM query in the common (nothing-open) case.
let _anyKebabOpen = false;

function _kebabBtnClass(kind) {
  if (kind === "danger") return "admin-btn-danger";
  if (kind === "caution") return "admin-btn-caution";
  return "admin-btn-action";
}

function _kebabAttrString(attrs) {
  let out = "";
  if (attrs) {
    const keys = Object.keys(attrs);
    for (let k = 0; k < keys.length; k++) {
      out += " " + keys[k] + '="' + escapeHtml(String(attrs[keys[k]])) + '"';
    }
  }
  return out;
}

function _kebabMenu(items) {
  // items: array of { label, kind?: "danger" | "caution", title?, attrs? }.
  // Falsy entries are dropped so callers can inline conditionals; an empty
  // list yields "" so a row with no applicable actions renders no kebab.
  const real = (items || []).filter(Boolean);
  if (!real.length) return "";
  if (real.length === 1) {
    // A lone action doesn't earn the open-the-menu click — render it as a
    // direct inline button.  Keeps the same data-* attrs (so existing
    // bindings still match) and the familiar bordered button look.
    const it = real[0];
    const title = it.title ? ' title="' + escapeHtml(it.title) + '"' : "";
    return (
      '<button type="button" class="' +
      _kebabBtnClass(it.kind) +
      '"' +
      _kebabAttrString(it.attrs) +
      title +
      ">" +
      escapeHtml(it.label) +
      "</button>"
    );
  }
  let inner = "";
  for (let i = 0; i < real.length; i++) {
    const it = real[i];
    let cls = "admin-kebab-item";
    if (it.kind === "danger") cls += " admin-kebab-item--danger";
    else if (it.kind === "caution") cls += " admin-kebab-item--caution";
    const title = it.title ? ' title="' + escapeHtml(it.title) + '"' : "";
    inner +=
      '<button type="button" class="' +
      cls +
      '" role="menuitem"' +
      _kebabAttrString(it.attrs) +
      title +
      ">" +
      escapeHtml(it.label) +
      "</button>";
  }
  return (
    '<div class="admin-kebab">' +
    '<button type="button" class="admin-kebab-btn" aria-haspopup="true" ' +
    'aria-expanded="false" aria-label="Row actions" title="Row actions">' +
    "⋯" +
    "</button>" +
    '<div class="admin-kebab-menu" role="menu">' +
    inner +
    "</div>" +
    "</div>"
  );
}

function _kebabMenuEl(items) {
  // DOM-node variant for createElement-built rows.  Parsed via DOMParser
  // (same as setSafeHtml) rather than innerHTML; _kebabMenu() has already
  // escaped every interpolated value.
  const html = _kebabMenu(items);
  if (!html) return null;
  const parsed = new DOMParser().parseFromString(html, "text/html");
  return parsed.body.firstElementChild;
}

function _closeAllKebabs() {
  if (!_anyKebabOpen) return;
  _anyKebabOpen = false;
  const open = document.querySelectorAll(".admin-kebab.is-open");
  for (let i = 0; i < open.length; i++) {
    open[i].classList.remove("is-open");
    const menu = open[i].querySelector(".admin-kebab-menu");
    if (menu) menu.classList.remove("flip-up", "flip-left");
    const btn = open[i].querySelector(".admin-kebab-btn");
    if (btn) btn.setAttribute("aria-expanded", "false");
  }
}

function _openKebab(kebab) {
  _closeAllKebabs();
  kebab.classList.add("is-open");
  _anyKebabOpen = true;
  const btn = kebab.querySelector(".admin-kebab-btn");
  const menu = kebab.querySelector(".admin-kebab-menu");
  if (btn) btn.setAttribute("aria-expanded", "true");
  if (!menu) return;
  // Steer the menu back into the viewport: flip above the trigger if a
  // downward menu would pass the bottom edge, and open rightward if a
  // right-anchored menu would run off the left edge (narrow viewports where
  // the actions column isn't flush against the right of the screen).
  menu.classList.remove("flip-up", "flip-left");
  const rect = menu.getBoundingClientRect();
  if (rect.bottom > window.innerHeight - 8) menu.classList.add("flip-up");
  if (rect.left < 8) menu.classList.add("flip-left");
  // Move focus into the menu (WAI-ARIA menu-button pattern).  preventScroll
  // stops the scroll-dismiss listener from firing as the menu opens.
  const first = menu.querySelector(".admin-kebab-item");
  if (first) first.focus({ preventScroll: true });
}

function _initKebabMenus() {
  if (_kebabInit) return;
  _kebabInit = true;

  document.addEventListener("click", function (e) {
    const trigger = e.target.closest(".admin-kebab-btn");
    if (trigger) {
      const kebab = trigger.closest(".admin-kebab");
      if (kebab.classList.contains("is-open")) _closeAllKebabs();
      else _openKebab(kebab);
      return;
    }
    // A menu item's own data-* handler runs first (target phase); we just
    // dismiss the menu afterwards as the click bubbles to the document.
    if (e.target.closest(".admin-kebab-item")) {
      _closeAllKebabs();
      return;
    }
    // Any other click closes an open menu.
    _closeAllKebabs();
  });

  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") {
      const open = document.querySelector(".admin-kebab.is-open");
      if (open) {
        const btn = open.querySelector(".admin-kebab-btn");
        _closeAllKebabs();
        if (btn) btn.focus();
      }
      return;
    }
    const trigger = e.target.closest(".admin-kebab-btn");
    if (trigger && e.key === "ArrowDown") {
      e.preventDefault();
      _openKebab(trigger.closest(".admin-kebab"));
      return;
    }
    const menu = e.target.closest(".admin-kebab-menu");
    if (!menu) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const items = Array.prototype.slice.call(
        menu.querySelectorAll(".admin-kebab-item"),
      );
      const cur = items.indexOf(document.activeElement);
      const delta = e.key === "ArrowDown" ? 1 : -1;
      const next = items[(cur + delta + items.length) % items.length];
      if (next) next.focus();
    } else if (e.key === "Tab") {
      // Don't let Tab walk focus into the page behind an open menu.
      _closeAllKebabs();
    }
  });

  // The menu is anchored to its cell and rides document scroll, but an
  // independent page/ancestor scroll or a resize can leave it mispositioned —
  // dismiss.  Capture phase catches descendant scrolls too, so skip scrolls
  // originating INSIDE the menu (it can overflow-y:auto at high zoom / short
  // viewports) — those must scroll the menu, not close it.
  window.addEventListener(
    "scroll",
    function (e) {
      const t = e.target;
      if (t && t.closest && t.closest(".admin-kebab-menu")) return;
      _closeAllKebabs();
    },
    true,
  );
  window.addEventListener("resize", _closeAllKebabs);
}

// ---------------------------------------------------------------------------
// Escape closes any open settings help popover (the settings panels and the
// shelf form help buttons share the same popover component).
document.addEventListener("keydown", function (e) {
  if (e.key !== "Escape") return;
  const openHelp = document.querySelector('.settings-help-popover[style=""]');
  if (openHelp) {
    e.preventDefault();
    // Layered dismissal: a popover inside an open shelf consumes this
    // Escape entirely — hatch.js's document listener (registered later, on
    // first openShelf) must not also close the shelf underneath it.
    e.stopImmediatePropagation();
    _closeAllSettingsHelp();
  }
});

// ---------------------------------------------------------------------------
// Confirm Modal (reusable styled replacement for confirm())
// ---------------------------------------------------------------------------

function showConfirmModal(title, message, actionLabel, callback) {
  _confirmCallbackFn = callback;
  document.getElementById("confirm-title").textContent = title;
  document.getElementById("confirm-message").textContent = message;
  const btn = document.getElementById("confirm-submit");
  btn.textContent = actionLabel;
  btn.disabled = false;
  // Cancel carries the autofocus: Enter on a freshly-opened destructive
  // confirm must not fire the action (deliberate change from the legacy
  // action-focused behavior).
  window.TurnstoneHatch.openDialog(document.getElementById("confirm-dialog"), {
    onClose: function () {
      _confirmCallbackFn = null;
    },
  });
}

function hideConfirmModal() {
  const d = document.getElementById("confirm-dialog");
  if (d.open) d.close();
}

function _confirmCallback() {
  const fn = _confirmCallbackFn;
  _confirmCallbackFn = null;
  hideConfirmModal();
  if (fn) fn();
}

function _toggleSettingsHelp(e, btn) {
  // Stop both flavours of cascade: bubble to label/checkbox parents (would
  // toggle the form control behind the button) AND any default action on
  // the button click itself (irrelevant for type="button" but cheap insurance).
  e.stopPropagation();
  e.preventDefault();
  const targetId = btn.getAttribute("data-help-target");
  if (!targetId) return;
  const popover = document.getElementById(targetId);
  if (!popover) return;
  const isVisible = popover.style.display !== "none";
  _closeAllSettingsHelp(popover);
  popover.style.display = isVisible ? "none" : "";
  btn.setAttribute("aria-expanded", isVisible ? "false" : "true");
}

// Single document-delegated handler for every .settings-help-btn — both the
// settings-tab buttons emitted by _renderSettingRow and the static skill-modal
// buttons in index.html.  Bound once at module load.
document.addEventListener("click", function (e) {
  const btn = e.target.closest(".settings-help-btn[data-help-target]");
  if (btn) _toggleSettingsHelp(e, btn);
});

function _closeAllSettingsHelp(except) {
  const allOpen = document.querySelectorAll('.settings-help-popover[style=""]');
  for (let i = 0; i < allOpen.length; i++) {
    if (allOpen[i] === except) continue;
    const popover = allOpen[i];
    popover.style.display = "none";
    if (!popover.id) continue;
    const helpBtn = document.querySelector(
      '.settings-help-btn[data-help-target="' + popover.id + '"]',
    );
    if (helpBtn) helpBtn.setAttribute("aria-expanded", "false");
  }
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

/* Effort-ladder annotation: each knob position states, in plain words,
   what the request will carry — from the server-computed projection
   (providers/effort_ladder.py — equal "effective" tokens ⇒ identical
   requests).  A position whose delivered level matches its name stays
   plain ("Max"); a snapped position says so ("Low — sends high"); the
   adaptive none position warns "thinking stays on"; budget detail
   lives in the tooltip.  Never label a position after a sibling that
   shares its token — that rendered "Max (= minimal)", implying a
   downgrade the wire doesn't contain.  Defined here and shared as a
   page global with model_settings.js and skill_settings.js, which load
   after this file. */
function _annotateEffortSelect(sel, ladder) {
  if (!sel) return;
  const byVal = {};
  (ladder || []).forEach(function (row) {
    byVal[row.value] = row.effective;
  });
  Array.from(sel.options).forEach(function (opt) {
    if (!opt.value) return; // "" = inherit-the-default option
    if (!opt.dataset.baseLabel) opt.dataset.baseLabel = opt.textContent;
    let label = opt.dataset.baseLabel;
    let title = "";
    const eff = byVal[opt.value];
    if (eff !== undefined) {
      title = "sends: " + eff;
      if (eff === "default") {
        label += " — model default";
      } else if (eff === "on") {
        // Local adaptive lane, none position: we send only the thinking
        // toggle (no effort grade exists), so the knob can't turn
        // thinking off — that is the whole story here.
        label += " — thinking stays on";
      } else if (eff === "adaptive") {
        // Native Anthropic adaptive: thinking is ALWAYS on and an effort
        // level rides output_config on every graded position, so
        // "thinking stays on" is true everywhere and not what sets the
        // none position apart.  What "none" uniquely means is that no
        // effort is pinned — the model self-regulates it.
        label += " — model sets effort";
      } else if (eff !== "off") {
        // "off" needs no echo on the none position.  Otherwise strip
        // the toggle prefix and budget qualifier ("on+high" → "high",
        // "high·budget:16384" → "high", bare "budget:4096" → "" = no
        // suffix); the tooltip keeps the full token.
        const wire = eff.replace(/^on\+/, "").replace(/(^|·)budget:\d+$/, "");
        if (wire && wire !== opt.value) label += " — sends " + wire;
      }
    }
    opt.textContent = label;
    opt.title = title;
  });
}

/* Register listeners once at page load */
(function () {
  const confirmBtn = document.getElementById("confirm-submit");
  if (confirmBtn) confirmBtn.addEventListener("click", _confirmCallback);
})();

// Wire the shared row-action menu once.  admin.js loads at the end of the
// console <body>, so the document-level delegation below covers every admin
// table (including those rendered by governance.js, which loads after).
_initKebabMenus();
