/* Admin panel — user & token management for pebble console */

let _adminTab = "tokens";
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
let _adminTokenUserId = "";
let _adminChannelUserId = "";
let _lastCreatedToken = "";
let _adminWatches = [];
let _confirmCallbackFn = null;

// Settings whose choices are populated dynamically from the live model
// alias list, and whose empty-string option renders as "(server default)".
const ALIAS_SETTING_KEYS = [
  "model.default_alias",
  "model.task_alias",
  "channels.default_model_alias",
  "audio.stt_model_alias",
  "audio.tts_model_alias",
];

// Settings whose empty option means "inherit from a fallback chain", as
// opposed to "no value" — distinct from the literal "none" choice (e.g.
// reasoning_effort="none" actually disables reasoning, very different
// from leaving it unset).
const INHERIT_EMPTY_LABEL_KEYS = [
  "model.task_effort",
  "model.reasoning_effort",
  "coordinator.reasoning_effort",
];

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
/** With a person, "tokens" and "channels" open at theirs. */
window.TS_ADMIN.openTab = function (tab, userId) {
  showAdmin(tab);
  if (!userId) return;
  const [id, load] =
    tab === "tokens"
      ? ["admin-token-user", loadAdminTokens]
      : ["admin-channel-user", loadAdminChannels];
  _ensureAdminUsers().then(function () {
    document.getElementById(id).value = userId;
    load();
  });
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
    "tokens",
    "channels",
    "schedules",
    "watches",
    "projects",
    "personas",
    "policies",
    "skills",
    "usage",
    "audit",
    "memories",
    "node-metadata",
    "settings",
    "tls",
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

  if (tab === "tokens") _populateTokenUserSelect();
  if (tab === "channels") _populateChannelUserSelect();
  if (tab === "schedules") loadAdminSchedules();
  if (tab === "watches") loadAdminWatches();
  if (tab === "policies") loadGovPolicies();
  if (tab === "usage") loadGovUsage();
  if (tab === "audit") {
    _populateAuditUserFilter();
    loadGovAudit();
  }
  if (tab === "memories") loadAdminMemories();
  if (tab === "node-metadata") loadAdminNodeMetadata();
  if (tab === "settings") loadSettings();
  if (tab === "tls") loadTlsCerts();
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
// Tokens
// ---------------------------------------------------------------------------

function _populateTokenUserSelect() {
  _fillUserSelect("admin-token-user", "Select user...");
}

function loadAdminTokens() {
  const userId = document.getElementById("admin-token-user").value;
  _adminTokenUserId = userId;
  if (!userId) {
    setSafeHtml(
      document.getElementById("admin-tokens-table"),
      '<div class="dashboard-empty">Select a user to view tokens</div>',
    );
    return;
  }
  authFetch("/v1/api/admin/users/" + encodeURIComponent(userId) + "/tokens")
    .then(function (r) {
      if (!r.ok) throw new Error("Failed to load tokens");
      return r.json();
    })
    .then(function (data) {
      _renderTokens(data.tokens || []);
    })
    .catch(function () {
      setSafeHtml(
        document.getElementById("admin-tokens-table"),
        '<div class="dashboard-empty">Failed to load tokens</div>',
      );
    });
}

function _renderTokens(tokens) {
  const container = document.getElementById("admin-tokens-table");
  if (!tokens.length) {
    setSafeHtml(
      container,
      '<div class="dashboard-empty">No tokens for this user</div>',
    );
    return;
  }
  let html = "";
  for (let i = 0; i < tokens.length; i++) {
    const t = tokens[i];
    const expires = t.expires ? escapeHtml(t.expires).slice(0, 10) : "\u2014";
    html +=
      '<div class="admin-row" role="listitem">' +
      '<span class="admin-col admin-col-prefix"><code>' +
      escapeHtml(t.token_prefix) +
      "\u2026</code></span>" +
      '<span class="admin-col admin-col-tname">' +
      escapeHtml(t.name || "\u2014") +
      "</span>" +
      '<span class="admin-col admin-col-scopes">' +
      _renderScopeBadges(t.scopes) +
      "</span>" +
      '<span class="admin-col admin-col-created">' +
      escapeHtml(t.created || "").slice(0, 10) +
      "</span>" +
      '<span class="admin-col admin-col-expires">' +
      expires +
      "</span>" +
      '<span class="admin-col admin-col-actions">' +
      _kebabMenu([
        {
          label: "revoke",
          kind: "danger",
          title: "Revoke token",
          attrs: { "data-revoke-token": t.token_id },
        },
      ]) +
      "</span>" +
      "</div>";
  }
  setSafeHtml(container, html);
  // Bind revoke buttons via delegation (avoids inline JS injection)
  const rbtns = container.querySelectorAll("[data-revoke-token]");
  for (let j = 0; j < rbtns.length; j++) {
    rbtns[j].addEventListener("click", function () {
      confirmRevokeToken(this.getAttribute("data-revoke-token"));
    });
  }
}

function _renderScopeBadges(scopes) {
  if (!scopes) return "";
  const parts = scopes.split(",");
  let html = "";
  for (let i = 0; i < parts.length; i++) {
    const s = parts[i].trim();
    if (!s) continue;
    let cls = "scope-badge";
    if (s === "approve") cls += " scope-approve";
    else if (s === "write") cls += " scope-write";
    html += '<span class="' + cls + '">' + escapeHtml(s) + "</span>";
  }
  return html;
}

function confirmRevokeToken(tokenId) {
  showConfirmModal(
    "Revoke Token",
    "Revoke this API token? Existing JWTs issued from it will remain valid until they expire (max 24h). This cannot be undone.",
    "Revoke",
    function () {
      authFetch("/v1/api/admin/tokens/" + encodeURIComponent(tokenId), {
        method: "DELETE",
      })
        .then(function (r) {
          if (!r.ok) throw new Error("Revoke failed");
          showToast("Token revoked");
          loadAdminTokens();
        })
        .catch(function () {
          showToast("Failed to revoke token");
        });
    },
  );
}

// ---------------------------------------------------------------------------
// Channels
// ---------------------------------------------------------------------------

function _populateChannelUserSelect() {
  _fillUserSelect("admin-channel-user", "Select user...");
}

function loadAdminChannels() {
  const userId = document.getElementById("admin-channel-user").value;
  _adminChannelUserId = userId;
  if (!userId) {
    setSafeHtml(
      document.getElementById("admin-channels-table"),
      '<div class="dashboard-empty">Select a user to view channel links</div>',
    );
    return;
  }
  setSafeHtml(
    document.getElementById("admin-channels-table"),
    '<div class="dashboard-empty">Loading channel links...</div>',
  );
  authFetch("/v1/api/admin/users/" + encodeURIComponent(userId) + "/channels")
    .then(function (r) {
      if (!r.ok) throw new Error("Failed to load channels");
      return r.json();
    })
    .then(function (data) {
      _renderChannels(data.channels || []);
    })
    .catch(function () {
      setSafeHtml(
        document.getElementById("admin-channels-table"),
        '<div class="dashboard-empty">Failed to load channel links</div>',
      );
    });
}

function _renderChannels(channels) {
  const container = document.getElementById("admin-channels-table");
  if (!channels.length) {
    setSafeHtml(
      container,
      '<div class="dashboard-empty">No channel links for this user</div>',
    );
    return;
  }
  let html = "";
  for (let i = 0; i < channels.length; i++) {
    const c = channels[i];
    // Per-platform badge class (scope-discord / scope-slack) so different
    // adapters render with their own color.  Falls back to the generic
    // scope-channel for unknown platforms; the per-platform class wins
    // by being the only class set, not by source order.
    const ctSlug = (c.channel_type || "")
      .toLowerCase()
      .replace(/[^a-z0-9]/g, "");
    const ctClass =
      ctSlug && (ctSlug === "discord" || ctSlug === "slack")
        ? "scope-badge scope-" + ctSlug
        : "scope-badge scope-channel";
    html +=
      '<div class="admin-row" role="listitem">' +
      '<span class="admin-col admin-col-chtype"><span class="' +
      ctClass +
      '">' +
      escapeHtml(c.channel_type) +
      "</span></span>" +
      '<span class="admin-col admin-col-chuid"><code>' +
      escapeHtml(c.channel_user_id) +
      "</code></span>" +
      '<span class="admin-col admin-col-created">' +
      escapeHtml(c.created || "").slice(0, 10) +
      "</span>" +
      '<span class="admin-col admin-col-actions">' +
      _kebabMenu([
        {
          label: "unlink",
          kind: "danger",
          title: "Unlink channel account",
          attrs: {
            "data-unlink-type": c.channel_type,
            "data-unlink-uid": c.channel_user_id,
          },
        },
      ]) +
      "</span>" +
      "</div>";
  }
  setSafeHtml(container, html);
  const btns = container.querySelectorAll("[data-unlink-type]");
  for (let j = 0; j < btns.length; j++) {
    btns[j].addEventListener("click", function () {
      confirmUnlinkChannel(
        this.getAttribute("data-unlink-type"),
        this.getAttribute("data-unlink-uid"),
      );
    });
  }
}

function confirmUnlinkChannel(channelType, channelUserId) {
  showConfirmModal(
    "Unlink Channel",
    "Unlink " +
      channelType +
      " account \u2018" +
      channelUserId +
      "\u2019? The user will need to re-link via /link to interact with the bot.",
    "Unlink",
    function () {
      authFetch(
        "/v1/api/admin/channels/" +
          encodeURIComponent(channelType) +
          "/" +
          encodeURIComponent(channelUserId),
        { method: "DELETE" },
      )
        .then(function (r) {
          if (!r.ok) throw new Error("Unlink failed");
          showToast("Channel account unlinked");
          loadAdminChannels();
        })
        .catch(function () {
          showToast("Failed to unlink channel account");
        });
    },
  );
}

// ---------------------------------------------------------------------------
// Schedules
// ---------------------------------------------------------------------------

function loadAdminSchedules() {
  authFetch("/v1/api/admin/schedules")
    .then(function (r) {
      if (!r.ok) throw new Error("Failed to load schedules");
      return r.json();
    })
    .then(function (data) {
      _renderSchedules(data.schedules || []);
    })
    .catch(function () {
      setSafeHtml(
        document.getElementById("admin-schedules-table"),
        '<div class="dashboard-empty">Failed to load schedules</div>',
      );
    });
}

function _renderSchedules(schedules) {
  const container = document.getElementById("admin-schedules-table");
  if (!schedules.length) {
    setSafeHtml(
      container,
      '<div class="dashboard-empty">No scheduled tasks. Create one to get started.</div>',
    );
    return;
  }
  let html = "";
  for (let i = 0; i < schedules.length; i++) {
    const s = schedules[i];
    const typeLabel = s.schedule_type === "cron" ? "cron" : "at";
    const typeCls =
      s.schedule_type === "cron" ? "scope-write" : "scope-approve";
    const schedule =
      s.schedule_type === "cron"
        ? s.cron_expr
        : _utcToLocalDatetime(s.at_time).replace("T", " ");
    const target = s.target_mode;
    const nextRun = s.next_run
      ? _utcToLocalDatetime(s.next_run).replace("T", " ")
      : "\u2014";
    const enabled = s.enabled;
    let statusCls = enabled ? "sched-active" : "sched-disabled";
    let statusLabel = enabled ? "active" : "disabled";
    let statusDot = enabled ? "\u25cf " : "\u25cb ";
    if (s.schedule_type === "at" && !enabled && s.last_run) {
      statusCls = "sched-expired";
      statusLabel = "completed";
      statusDot = "\u25c9 ";
    }
    html +=
      '<div class="admin-row" role="listitem">' +
      '<span class="admin-col admin-col-sname">' +
      escapeHtml(s.name) +
      (s.problem
        ? '<small class="sched-problem">' + escapeHtml(s.problem) + "</small>"
        : "") +
      "</span>" +
      '<span class="admin-col admin-col-stype"><span class="scope-badge ' +
      typeCls +
      '">' +
      typeLabel +
      "</span></span>" +
      '<span class="admin-col admin-col-sschedule"><code>' +
      escapeHtml(schedule) +
      "</code></span>" +
      '<span class="admin-col admin-col-starget">' +
      escapeHtml(target) +
      "</span>" +
      '<span class="admin-col admin-col-snext">' +
      nextRun +
      "</span>" +
      '<span class="admin-col admin-col-sstatus"><span class="' +
      statusCls +
      '">' +
      statusDot +
      statusLabel +
      "</span></span>" +
      '<span class="admin-col admin-col-actions">' +
      _kebabMenu([
        {
          label: "edit",
          title: "Edit",
          attrs: { "data-edit-sched": s.task_id },
        },
        {
          label: "runs",
          title: "Run history",
          attrs: { "data-runs-sched": s.task_id },
        },
        {
          label: enabled ? "disable" : "enable",
          title: enabled ? "Disable" : "Enable",
          attrs: {
            "data-toggle-sched": s.task_id,
            "data-enabled": enabled ? "1" : "0",
          },
        },
        {
          label: "delete",
          kind: "danger",
          title: "Delete",
          attrs: { "data-delete-sched": s.task_id, "data-sname": s.name },
        },
      ]) +
      "</span></div>";
  }
  setSafeHtml(container, html);
  // Bind buttons
  const editBtns = container.querySelectorAll("[data-edit-sched]");
  for (let j = 0; j < editBtns.length; j++) {
    editBtns[j].addEventListener("click", function () {
      showEditScheduleModal(this.getAttribute("data-edit-sched"));
    });
  }
  const runsBtns = container.querySelectorAll("[data-runs-sched]");
  for (let k = 0; k < runsBtns.length; k++) {
    runsBtns[k].addEventListener("click", function () {
      showScheduleRuns(this.getAttribute("data-runs-sched"));
    });
  }
  const toggleBtns = container.querySelectorAll("[data-toggle-sched]");
  for (let m = 0; m < toggleBtns.length; m++) {
    toggleBtns[m].addEventListener("click", function () {
      toggleSchedule(
        this.getAttribute("data-toggle-sched"),
        this.getAttribute("data-enabled") === "1",
      );
    });
  }
  const delBtns = container.querySelectorAll("[data-delete-sched]");
  for (let n = 0; n < delBtns.length; n++) {
    delBtns[n].addEventListener("click", function () {
      confirmDeleteSchedule(
        this.getAttribute("data-delete-sched"),
        this.getAttribute("data-sname"),
      );
    });
  }
}

function toggleSchedule(taskId, currentlyEnabled) {
  authFetch("/v1/api/admin/schedules/" + encodeURIComponent(taskId), {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ enabled: !currentlyEnabled }),
  })
    .then(function (r) {
      if (!r.ok)
        return r.json().then(function (d) {
          throw new Error(d.error);
        });
      showToast(currentlyEnabled ? "Schedule disabled" : "Schedule enabled");
      loadAdminSchedules();
    })
    .catch(function (err) {
      showToast(err.message || "Failed to toggle schedule", "error");
    });
}

function confirmDeleteSchedule(taskId, name) {
  showConfirmModal(
    "Delete Schedule",
    "Delete schedule \u2018" +
      name +
      "\u2019 and its run history? This cannot be undone.",
    "Delete",
    function () {
      authFetch("/v1/api/admin/schedules/" + encodeURIComponent(taskId), {
        method: "DELETE",
      })
        .then(function (r) {
          if (!r.ok) throw new Error("Delete failed");
          showToast("Schedule deleted");
          loadAdminSchedules();
        })
        .catch(function () {
          showToast("Failed to delete schedule");
        });
    },
  );
}

// --- Schedule helpers: dropdowns, notify rows, timezone ---

function _populateScheduleSelect(selectId, url, labelKey, valueKey, opts) {
  const sel = document.getElementById(selectId);
  // Keep the first option (placeholder) and remove the rest
  while (sel.options.length > 1) sel.remove(1);
  // Add temporary option for pre-selected value so form is correct before fetch completes
  if (opts && opts.selected) {
    const tmp = document.createElement("option");
    tmp.value = opts.selected;
    tmp.textContent = opts.selected;
    tmp.dataset.temporary = "1";
    sel.appendChild(tmp);
    sel.value = opts.selected;
  }
  authFetch(url)
    .then(function (r) {
      return r.json();
    })
    .then(function (data) {
      const temp = sel.querySelector("[data-temporary]");
      if (temp) temp.remove();
      let items = opts && opts.listKey ? data[opts.listKey] : data;
      if (!Array.isArray(items)) return;
      if (opts && typeof opts.filter === "function")
        items = items.filter(opts.filter);
      items.forEach(function (item) {
        const opt = document.createElement("option");
        opt.value = item[valueKey];
        opt.textContent =
          opts && opts.display ? opts.display(item) : item[labelKey];
        sel.appendChild(opt);
      });
      if (opts && opts.selected) {
        sel.value = opts.selected;
        if (sel.value !== opts.selected) {
          // The current value isn't in this list — it was filtered out
          // (a disabled/wrong-kind persona) or is outside the caller-scoped
          // feed (a private/archived project the editing admin can't see).
          // Re-add it as a "(current)" option so it round-trips; without this
          // the select falls back to the placeholder and saving an unrelated
          // field would silently CLEAR the setting.
          const keep = document.createElement("option");
          keep.value = opts.selected;
          keep.textContent = opts.selected + " (current)";
          sel.appendChild(keep);
          sel.value = opts.selected;
        }
      }
      // Caller hook for placeholder annotation / other post-load tweaks.
      // Used by the schedule modals to rewrite the bare "Default model"
      // placeholder with the resolved alias so the label matches the
      // home composer (see app.js _populateHomeModelDropdowns).
      if (opts && typeof opts.afterPopulate === "function") {
        try {
          opts.afterPopulate(sel, data, items);
        } catch (_e) {
          /* hook errors must not break the dropdown */
        }
      }
    })
    .catch(function () {
      /* dropdown stays with placeholder or temporary option */
    });
}

// Update the schedule-model placeholder option (first <option>) to
// "Default — alias (model)" using /v1/api/models's resolved
// default_alias, mirroring the home composer.  Schedules don't carry
// a coordinator/judge split, so they consume the workstream-creation
// default rather than coordinator_default_alias / judge_default_alias.
// Em-dash separator (rather than nested parens) keeps the alias's
// "(model)" suffix legible.
function _decorateScheduleModelPlaceholder(sel, data) {
  if (!sel || sel.options.length === 0) return;
  const alias = (data && data.default_alias) || "";
  if (!alias) return;
  let match = null;
  const models = (data && data.models) || [];
  for (let i = 0; i < models.length; i++) {
    if (models[i].alias === alias) {
      match = models[i];
      break;
    }
  }
  let label;
  if (match) {
    label =
      match.alias === match.model
        ? match.alias
        : match.alias + " (" + match.model + ")";
  } else {
    label = alias;
  }
  sel.options[0].textContent = "Default — " + label;
}

// Channel platforms shown in admin notify-target rows.  Mirror server-side
// channel adapters; expand here when a new adapter ships (Discord / Slack
// today, MS Teams / etc. later).
const _NOTIFY_CHANNEL_TYPES = [
  {
    value: "discord",
    label: "Discord",
    id_hint: "Discord ID (e.g. 123456789012345678)",
  },
  {
    value: "slack",
    label: "Slack",
    id_hint: "Slack ID (e.g. C01234567 or U01234567)",
  },
];

function _notifyIdPlaceholder(channelType) {
  for (let i = 0; i < _NOTIFY_CHANNEL_TYPES.length; i++) {
    if (_NOTIFY_CHANNEL_TYPES[i].value === channelType) {
      return _NOTIFY_CHANNEL_TYPES[i].id_hint;
    }
  }
  return "ID";
}

function _addNotifyRow(prefix, targetType, targetId, channelType) {
  const container = document.getElementById(prefix + "-notify-rows");
  const row = document.createElement("div");
  row.className = "notify-row";

  const ctSel = document.createElement("select");
  ctSel.setAttribute("aria-label", "Channel platform");
  ctSel.className = "notify-row-ct";
  for (let i = 0; i < _NOTIFY_CHANNEL_TYPES.length; i++) {
    const ctOpt = document.createElement("option");
    ctOpt.value = _NOTIFY_CHANNEL_TYPES[i].value;
    ctOpt.textContent = _NOTIFY_CHANNEL_TYPES[i].label;
    ctSel.appendChild(ctOpt);
  }
  ctSel.value = channelType || "discord";

  const typeSel = document.createElement("select");
  typeSel.setAttribute("aria-label", "Target type");
  typeSel.className = "notify-row-target";
  const optCh = document.createElement("option");
  optCh.value = "channel_id";
  optCh.textContent = "Channel";
  const optUsr = document.createElement("option");
  optUsr.value = "user_id";
  optUsr.textContent = "User DM";
  typeSel.appendChild(optCh);
  typeSel.appendChild(optUsr);
  if (targetType) typeSel.value = targetType;

  const idInput = document.createElement("input");
  idInput.type = "text";
  idInput.className = "notify-row-id";
  idInput.placeholder = _notifyIdPlaceholder(ctSel.value);
  idInput.setAttribute("aria-label", "Channel/user ID");
  idInput.spellcheck = false;
  if (targetId) idInput.value = targetId;

  // Re-hint the ID input when the platform changes — e.g. Discord
  // snowflakes vs Slack C…/U… ids.
  ctSel.addEventListener("change", function () {
    idInput.placeholder = _notifyIdPlaceholder(ctSel.value);
  });

  const removeBtn = document.createElement("button");
  removeBtn.type = "button";
  removeBtn.className = "notify-row-remove";
  removeBtn.setAttribute("aria-label", "Remove target");
  removeBtn.textContent = "\u00d7";
  removeBtn.onclick = function () {
    row.remove();
  };

  row.appendChild(ctSel);
  row.appendChild(typeSel);
  row.appendChild(idInput);
  row.appendChild(removeBtn);
  container.appendChild(row);
  idInput.focus();
}

function _collectNotifyTargets(prefix) {
  const rows = document
    .getElementById(prefix + "-notify-rows")
    .querySelectorAll(".notify-row");
  const targets = [];
  for (let i = 0; i < rows.length; i++) {
    const ct =
      (rows[i].querySelector(".notify-row-ct") || {}).value || "discord";
    const type =
      (rows[i].querySelector(".notify-row-target") || {}).value || "channel_id";
    const idEl = rows[i].querySelector(".notify-row-id");
    const id = ((idEl && idEl.value) || "").trim();
    if (!id) continue;
    const t = { channel_type: ct };
    t[type] = id;
    targets.push(t);
  }
  return targets;
}

function _populateNotifyRows(prefix, targets) {
  const container = document.getElementById(prefix + "-notify-rows");
  while (container.firstChild) container.removeChild(container.firstChild);
  if (!Array.isArray(targets)) return;
  targets.forEach(function (t) {
    const targetType = "channel_id" in t ? "channel_id" : "user_id";
    const targetId = t[targetType] || "";
    _addNotifyRow(prefix, targetType, targetId, t.channel_type || "discord");
  });
}

function _localToUtcIso(localDatetimeStr) {
  // datetime-local gives "YYYY-MM-DDTHH:MM" in browser local time
  // Convert to UTC ISO string for the server
  const d = new Date(localDatetimeStr);
  if (isNaN(d.getTime())) return "";
  return d.toISOString().replace(/\.\d{3}Z$/, "+00:00");
}

function _utcToLocalDatetime(utcStr) {
  // Convert UTC ISO string to datetime-local format in browser local time
  if (!utcStr) return "";
  const d = new Date(utcStr);
  if (isNaN(d.getTime())) return utcStr.slice(0, 16);
  const pad = function (n) {
    return n < 10 ? "0" + n : "" + n;
  };
  return (
    d.getFullYear() +
    "-" +
    pad(d.getMonth() + 1) +
    "-" +
    pad(d.getDate()) +
    "T" +
    pad(d.getHours()) +
    ":" +
    pad(d.getMinutes())
  );
}

// --- Schedule shelf (create + edit) ---
// The cron DSL is compiled, not typed: the segmented Runs control builds
// schedule_type/cron_expr/at_time, and the NEXT RUNS read-out previews the
// result through the server's croniter (POST /v1/api/admin/schedules/preview)
// as the user edits.  Cron mode is the raw escape hatch with the same live
// read-out.  Storage is unchanged: on edit the saved expression is
// reverse-parsed back into the friendly mode when its shape matches
// (_cronToScheduleMode), else the editor opens in Cron mode.

let _schWired = false;
let _schPreviewTimer = null;
let _schPreviewSeq = 0;
let _schShelfHandle = null;

function _schMode() {
  const seg = document.getElementById("sch-seg");
  const on = seg.querySelector('[aria-pressed="true"]');
  return on ? on.getAttribute("data-mode") : "daily";
}

function _schSetMode(mode) {
  const seg = document.getElementById("sch-seg");
  seg.querySelectorAll("button[data-mode]").forEach(function (b) {
    b.setAttribute(
      "aria-pressed",
      b.getAttribute("data-mode") === mode ? "true" : "false",
    );
  });
  document
    .querySelectorAll("#schedule-shelf [data-sch-pane]")
    .forEach(function (pane) {
      pane.hidden = pane.getAttribute("data-sch-pane") !== mode;
    });
}

function _schSelectedDays() {
  const out = [];
  document
    .querySelectorAll('#sch-days button[aria-pressed="true"]')
    .forEach(function (b) {
      out.push(parseInt(b.getAttribute("data-day"), 10));
    });
  return out.sort();
}

function _schSetDays(days) {
  document.querySelectorAll("#sch-days button").forEach(function (b) {
    const d = parseInt(b.getAttribute("data-day"), 10);
    b.setAttribute("aria-pressed", days.indexOf(d) >= 0 ? "true" : "false");
  });
}

function _schTimeParts(id) {
  const v = document.getElementById(id).value || "06:00";
  const parts = v.split(":");
  return [parseInt(parts[0], 10) || 0, parseInt(parts[1], 10) || 0];
}

// Compile the builder state down to the wire fields.  Returns
// {schedule_type, cron_expr, at_time} or {error}.
function _schCompile() {
  const mode = _schMode();
  if (mode === "once") {
    const local = document.getElementById("sch-at").value || "";
    if (!local) return { error: "Pick a date and time" };
    return {
      schedule_type: "at",
      cron_expr: "",
      at_time: _localToUtcIso(local),
    };
  }
  if (mode === "cron") {
    const expr = (document.getElementById("sch-cron").value || "").trim();
    if (!expr) return { error: "Cron expression is required" };
    return { schedule_type: "cron", cron_expr: expr, at_time: "" };
  }
  let h, m;
  if (mode === "daily") {
    [h, m] = _schTimeParts("sch-time-daily");
    return {
      schedule_type: "cron",
      cron_expr: m + " " + h + " * * *",
      at_time: "",
    };
  }
  if (mode === "weekly") {
    const days = _schSelectedDays();
    if (!days.length) return { error: "Select at least one day" };
    [h, m] = _schTimeParts("sch-time-weekly");
    return {
      schedule_type: "cron",
      cron_expr: m + " " + h + " * * " + days.join(","),
      at_time: "",
    };
  }
  if (mode === "monthly") {
    const dom = parseInt(document.getElementById("sch-dom").value, 10);
    if (!dom || dom < 1 || dom > 31)
      return { error: "Day of month must be 1-31" };
    [h, m] = _schTimeParts("sch-time-monthly");
    return {
      schedule_type: "cron",
      cron_expr: m + " " + h + " " + dom + " * *",
      at_time: "",
    };
  }
  // interval
  const n = parseInt(document.getElementById("sch-every").value, 10);
  if (!n || n < 1) return { error: "Interval must be at least 1" };
  const unit = document.getElementById("sch-unit").value;
  const expr = unit === "hours" ? "0 */" + n + " * * *" : "*/" + n + " * * * *";
  return { schedule_type: "cron", cron_expr: expr, at_time: "" };
}

const _SCH_DAY_NAMES = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

function _schDescribe() {
  const mode = _schMode();
  const t = function (id) {
    const parts = _schTimeParts(id);
    const pad = function (n) {
      return n < 10 ? "0" + n : "" + n;
    };
    return pad(parts[0]) + ":" + pad(parts[1]);
  };
  if (mode === "daily") return "every day at " + t("sch-time-daily") + " UTC";
  if (mode === "weekly") {
    const names = _schSelectedDays().map(function (d) {
      return _SCH_DAY_NAMES[d];
    });
    return names.length
      ? "every " + names.join(", ") + " at " + t("sch-time-weekly") + " UTC"
      : "no days selected";
  }
  if (mode === "monthly")
    return (
      "monthly on day " +
      (document.getElementById("sch-dom").value || "?") +
      " at " +
      t("sch-time-monthly") +
      " UTC"
    );
  if (mode === "interval")
    return (
      "every " +
      (document.getElementById("sch-every").value || "?") +
      " " +
      document.getElementById("sch-unit").value
    );
  if (mode === "once") return "one time";
  return "custom cron";
}

// Reverse-parse a saved expression into builder state.  Only the exact
// shapes the builder emits round-trip; anything else opens in Cron mode.
function _cronToScheduleMode(expr) {
  let m = /^(\d{1,2}) (\d{1,2}) \* \* \*$/.exec(expr);
  if (m) return { mode: "daily", h: +m[2], min: +m[1] };
  m = /^(\d{1,2}) (\d{1,2}) \* \* ([0-7](?:,[0-7])*)$/.exec(expr);
  if (m)
    return {
      mode: "weekly",
      h: +m[2],
      min: +m[1],
      days: m[3].split(",").map(function (d) {
        return +d % 7; // cron allows 7 for Sunday
      }),
    };
  m = /^(\d{1,2}) (\d{1,2}) (\d{1,2}) \* \*$/.exec(expr);
  if (m) return { mode: "monthly", h: +m[2], min: +m[1], dom: +m[3] };
  m = /^0 \*\/(\d+) \* \* \*$/.exec(expr);
  if (m) return { mode: "interval", every: +m[1], unit: "hours" };
  m = /^\*\/(\d+) \* \* \* \*$/.exec(expr);
  if (m) return { mode: "interval", every: +m[1], unit: "minutes" };
  return { mode: "cron" };
}

function _schSetTime(id, h, min) {
  const pad = function (n) {
    return n < 10 ? "0" + n : "" + n;
  };
  document.getElementById(id).value = pad(h) + ":" + pad(min);
}

// Apply a saved schedule's timing to the builder (edit mode).
function _schApplyTiming(scheduleType, cronExpr, atTime) {
  if (scheduleType === "at") {
    document.getElementById("sch-at").value = _utcToLocalDatetime(atTime);
    _schSetMode("once");
    return;
  }
  const parsed = _cronToScheduleMode(cronExpr || "");
  if (parsed.mode === "daily")
    _schSetTime("sch-time-daily", parsed.h, parsed.min);
  else if (parsed.mode === "weekly") {
    _schSetTime("sch-time-weekly", parsed.h, parsed.min);
    _schSetDays(parsed.days);
  } else if (parsed.mode === "monthly") {
    _schSetTime("sch-time-monthly", parsed.h, parsed.min);
    document.getElementById("sch-dom").value = parsed.dom;
  } else if (parsed.mode === "interval") {
    document.getElementById("sch-every").value = parsed.every;
    document.getElementById("sch-unit").value = parsed.unit;
  } else {
    document.getElementById("sch-cron").value = cronExpr || "";
  }
  _schSetMode(parsed.mode);
}

function _schFmtUtc(iso) {
  // Server emits "YYYY-MM-DDTHH:MM:SS" (UTC, no suffix) or "+00:00" ISO.
  const d = new Date(/[Z+]/.test(iso) ? iso : iso + "Z");
  if (isNaN(d.getTime())) return iso;
  const pad = function (n) {
    return n < 10 ? "0" + n : "" + n;
  };
  return (
    _SCH_DAY_NAMES[d.getUTCDay()] +
    " " +
    d.getUTCFullYear() +
    "-" +
    pad(d.getUTCMonth() + 1) +
    "-" +
    pad(d.getUTCDate()) +
    " " +
    pad(d.getUTCHours()) +
    ":" +
    pad(d.getUTCMinutes()) +
    " UTC"
  );
}

function _schRel(iso) {
  const d = new Date(/[Z+]/.test(iso) ? iso : iso + "Z");
  if (isNaN(d.getTime())) return "";
  const mins = Math.round((d.getTime() - Date.now()) / 60000);
  if (mins < 1) return "now";
  if (mins < 60) return "in " + mins + "m";
  if (mins < 48 * 60) return "in " + Math.round(mins / 60) + "h";
  return "in " + Math.round(mins / (24 * 60)) + "d";
}

function _schRenderRuns(runs, errText) {
  const rows = document.getElementById("sch-runs-out");
  while (rows.firstChild) rows.removeChild(rows.firstChild);
  if (errText) {
    const err = document.createElement("div");
    err.className = "err";
    err.textContent = errText;
    rows.appendChild(err);
    return;
  }
  runs.forEach(function (iso) {
    const row = document.createElement("div");
    row.className = "readout-row";
    const when = document.createElement("span");
    when.textContent = _schFmtUtc(iso);
    const rel = document.createElement("span");
    rel.className = "rel";
    rel.textContent = _schRel(iso);
    row.appendChild(when);
    row.appendChild(rel);
    rows.appendChild(row);
  });
}

function _schRenderCompiled(compiled) {
  const meta = document.getElementById("sch-compiled-out");
  while (meta.firstChild) meta.removeChild(meta.firstChild);
  if (compiled.error) return;
  if (compiled.schedule_type === "at") {
    meta.appendChild(document.createTextNode("runs once at "));
    const span = document.createElement("span");
    span.className = "mono";
    span.textContent = compiled.at_time;
    meta.appendChild(span);
  } else {
    meta.appendChild(document.createTextNode("compiles to "));
    const span = document.createElement("span");
    span.className = "mono";
    span.textContent = compiled.cron_expr;
    meta.appendChild(span);
  }
}

// Debounced read-out refresh: description + compiled text render instantly,
// the next-runs list arrives from the croniter preview endpoint.
function _schPreview() {
  document.getElementById("sch-desc-out").textContent = _schDescribe();
  const compiled = _schCompile();
  _schRenderCompiled(compiled);
  if (compiled.error) {
    _schRenderRuns([], compiled.error);
    return;
  }
  if (_schPreviewTimer) clearTimeout(_schPreviewTimer);
  const seq = ++_schPreviewSeq;
  _schPreviewTimer = setTimeout(function () {
    authFetch("/v1/api/admin/schedules/preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(compiled),
    })
      .then(function (r) {
        return r.json();
      })
      .then(function (data) {
        if (seq !== _schPreviewSeq) return; // a newer edit superseded us
        if (!data.valid) _schRenderRuns([], data.error || "Invalid schedule");
        else _schRenderRuns(data.next || []);
      })
      .catch(function () {
        if (seq === _schPreviewSeq) _schRenderRuns([], "Preview unavailable");
      });
  }, 250);
}

function _schWire() {
  if (_schWired) return;
  _schWired = true;
  document.getElementById("sch-seg").addEventListener("click", function (e) {
    const b = e.target.closest("button[data-mode]");
    if (!b) return;
    _schSetMode(b.getAttribute("data-mode"));
    _schPreview();
  });
  document.getElementById("sch-days").addEventListener("click", function (e) {
    const b = e.target.closest("button[data-day]");
    if (!b) return;
    b.setAttribute(
      "aria-pressed",
      b.getAttribute("aria-pressed") === "true" ? "false" : "true",
    );
    _schPreview();
  });
  [
    "sch-time-daily",
    "sch-time-weekly",
    "sch-time-monthly",
    "sch-dom",
    "sch-every",
    "sch-unit",
    "sch-at",
    "sch-cron",
  ].forEach(function (id) {
    const el = document.getElementById(id);
    el.addEventListener("input", _schPreview);
    el.addEventListener("change", _schPreview);
  });
  document.getElementById("sch-target").addEventListener("change", function () {
    const isNode = this.value === "node";
    document.getElementById("sch-node-group").hidden = !isNode;
    if (isNode) document.getElementById("sch-node").focus();
  });
  document
    .getElementById("sch-notify-add")
    .addEventListener("click", function () {
      _addNotifyRow("sch");
    });
  document
    .getElementById("sch-submit")
    .addEventListener("click", _submitScheduleShelf);
}

// Shared open path: reset to a clean create state, then edit overwrites.
function _schResetForm() {
  document
    .getElementById("schedule-shelf-error")
    .classList.remove("is-visible");
  document.getElementById("sch-id").value = "";
  document.getElementById("sch-name").value = "";
  document.getElementById("sch-desc").value = "";
  document.getElementById("sch-time-daily").value = "06:00";
  document.getElementById("sch-time-weekly").value = "06:00";
  document.getElementById("sch-time-monthly").value = "06:00";
  _schSetDays([]);
  document.getElementById("sch-dom").value = "1";
  document.getElementById("sch-every").value = "4";
  document.getElementById("sch-unit").value = "hours";
  document.getElementById("sch-at").value = "";
  document.getElementById("sch-cron").value = "";
  document.getElementById("sch-target").value = "auto";
  document.getElementById("sch-node").value = "";
  document.getElementById("sch-node-group").hidden = true;
  document.getElementById("sch-message").value = "";
  document.getElementById("sch-autoapprove").checked = false;
  document.getElementById("sch-enabled").checked = true;
  _populateNotifyRows("sch", []);
  _schSetMode("daily");
}

function _schPopulateSelects(
  selectedModel,
  selectedSkill,
  selectedPersona,
  selectedProject,
) {
  _populateScheduleSelect("sch-model", "/v1/api/models", "alias", "alias", {
    listKey: "models",
    selected: selectedModel || "",
    display: function (m) {
      return m.alias === m.model ? m.alias : m.alias + " (" + m.model + ")";
    },
    afterPopulate: _decorateScheduleModelPlaceholder,
  });
  _populateScheduleSelect(
    "sch-template",
    "/v1/api/admin/skills",
    "name",
    "name",
    {
      listKey: "skills",
      selected: selectedSkill || "",
      display: function (s) {
        return s.name;
      },
    },
  );
  // Schedules dispatch interactive workstreams, so only offer personas
  // eligible for that kind; the label matches the home/create picker
  // (display name, falling back to the slug).
  _populateScheduleSelect("sch-persona", "/v1/api/personas", "name", "name", {
    listKey: "personas",
    selected: selectedPersona || "",
    filter: function (p) {
      return (p.applies_to_kinds || []).indexOf("interactive") !== -1;
    },
    display: function (p) {
      return p.display_name || p.name;
    },
  });
  _populateScheduleSelect(
    "sch-project",
    "/v1/api/projects",
    "name",
    "project_id",
    {
      listKey: "projects",
      selected: selectedProject || "",
      display: function (p) {
        return p.name;
      },
    },
  );
}

function _schOpen(title, tag, kind, submitLabel) {
  const shelf = document.getElementById("schedule-shelf");
  document.getElementById("schedule-shelf-title").textContent = title;
  document.getElementById("schedule-shelf-tag").textContent = tag;
  shelf.setAttribute("data-kind", kind);
  document.getElementById("sch-submit").textContent = submitLabel;
  _schShelfHandle = window.TurnstoneHatch.openShelf(shelf);
  document.getElementById("sch-name").focus();
  _schPreview();
}

function showCreateScheduleModal() {
  _schWire();
  _schResetForm();
  document.getElementById("sch-enabled-row").hidden = true;
  _schPopulateSelects("", "", "", "");
  _schOpen("New schedule", "SCH-NEW", "create", "Create");
}

function showEditScheduleModal(taskId) {
  _schWire();
  authFetch("/v1/api/admin/schedules/" + encodeURIComponent(taskId))
    .then(function (r) {
      if (!r.ok) throw new Error("Not found");
      return r.json();
    })
    .then(function (s) {
      _schResetForm();
      document.getElementById("sch-id").value = s.task_id;
      document.getElementById("sch-name").value = s.name || "";
      document.getElementById("sch-desc").value = s.description || "";
      _schApplyTiming(s.schedule_type, s.cron_expr, s.at_time);
      const isSpecificNode =
        s.target_mode &&
        s.target_mode !== "auto" &&
        s.target_mode !== "pool" &&
        s.target_mode !== "all";
      document.getElementById("sch-target").value = isSpecificNode
        ? "node"
        : s.target_mode;
      document.getElementById("sch-node").value = isSpecificNode
        ? s.target_mode
        : "";
      document.getElementById("sch-node-group").hidden = !isSpecificNode;
      _schPopulateSelects(
        s.model || "",
        s.skill || "",
        s.persona || "",
        s.project_id || "",
      );
      document.getElementById("sch-message").value = s.initial_message || "";
      document.getElementById("sch-autoapprove").checked = !!s.auto_approve;
      document.getElementById("sch-enabled").checked = !!s.enabled;
      document.getElementById("sch-enabled-row").hidden = false;
      _populateNotifyRows("sch", s.notify_targets || []);
      _schOpen(
        "Edit schedule — " + (s.name || s.task_id),
        "SCH-EDIT",
        "edit",
        "Save",
      );
    })
    .catch(function () {
      showToast("Failed to load schedule");
    });
}

function _submitScheduleShelf() {
  const shelf = document.getElementById("schedule-shelf");
  const errEl = document.getElementById("schedule-shelf-error");
  const taskId = document.getElementById("sch-id").value;
  const name = (document.getElementById("sch-name").value || "").trim();
  const message = (document.getElementById("sch-message").value || "").trim();

  if (!name) return _showModalError(errEl, "Name is required");
  if (!message) return _showModalError(errEl, "Initial message is required");
  const compiled = _schCompile();
  if (compiled.error) return _showModalError(errEl, compiled.error);

  let targetMode = document.getElementById("sch-target").value;
  if (targetMode === "node") {
    targetMode = (document.getElementById("sch-node").value || "").trim();
    if (!targetMode) return _showModalError(errEl, "Node ID is required");
  }

  const body = {
    name: name,
    description: (document.getElementById("sch-desc").value || "").trim(),
    schedule_type: compiled.schedule_type,
    cron_expr: compiled.cron_expr,
    at_time: compiled.at_time,
    target_mode: targetMode,
    model: (document.getElementById("sch-model").value || "").trim(),
    skill: (document.getElementById("sch-template").value || "").trim(),
    persona: (document.getElementById("sch-persona").value || "").trim(),
    project_id: (document.getElementById("sch-project").value || "").trim(),
    initial_message: message,
    auto_approve: document.getElementById("sch-autoapprove").checked,
    notify_targets: _collectNotifyTargets("sch"),
  };
  if (taskId) body.enabled = document.getElementById("sch-enabled").checked;

  errEl.classList.remove("is-visible");
  window.TurnstoneHatch.setBusy(shelf, true);
  authFetch(
    taskId
      ? "/v1/api/admin/schedules/" + encodeURIComponent(taskId)
      : "/v1/api/admin/schedules",
    {
      method: taskId ? "PUT" : "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    },
  )
    .then(function (r) {
      if (!r.ok)
        return r.json().then(function (d) {
          throw new Error(d.error || "Failed");
        });
      return r.json();
    })
    .then(function () {
      window.TurnstoneHatch.setBusy(shelf, false);
      if (_schShelfHandle) _schShelfHandle.close();
      showToast(
        taskId ? "Schedule updated" : "Schedule '" + name + "' created",
      );
      loadAdminSchedules();
    })
    .catch(function (err) {
      window.TurnstoneHatch.setBusy(shelf, false);
      _showModalError(errEl, err.message || "Failed to save schedule");
    });
}

// --- Schedule Runs Modal ---

function showScheduleRuns(taskId) {
  authFetch(
    "/v1/api/admin/schedules/" + encodeURIComponent(taskId) + "/runs?limit=50",
  )
    .then(function (r) {
      if (!r.ok) throw new Error("Not found");
      return r.json();
    })
    .then(function (data) {
      const runs = data.runs || [];
      const container = document.getElementById("schedule-runs-table");
      if (!runs.length) {
        setSafeHtml(
          container,
          '<div class="dashboard-empty">No runs yet</div>',
        );
      } else {
        let html =
          '<div class="admin-colheaders sched-runs-grid" aria-hidden="true">' +
          '<span class="admin-col">STARTED</span>' +
          '<span class="admin-col">NODE</span>' +
          '<span class="admin-col">STATUS</span>' +
          '<span class="admin-col">ERROR</span></div>';
        for (let i = 0; i < runs.length; i++) {
          const r = runs[i];
          const statusCls =
            r.status === "dispatched"
              ? "sched-active"
              : r.status === "failed"
                ? "sched-expired"
                : "";
          html +=
            '<div class="admin-row sched-runs-grid">' +
            '<span class="admin-col">' +
            escapeHtml(r.started || "")
              .slice(0, 19)
              .replace("T", " ") +
            "</span>" +
            '<span class="admin-col">' +
            escapeHtml(r.node_id || "\u2014") +
            "</span>" +
            '<span class="admin-col"><span class="' +
            statusCls +
            '">' +
            escapeHtml(r.status) +
            "</span></span>" +
            '<span class="admin-col">' +
            escapeHtml(r.error || "\u2014") +
            "</span></div>";
        }
        setSafeHtml(container, html);
      }
      window.TurnstoneHatch.openShelf(
        document.getElementById("schedule-runs-shelf"),
      );
    })
    .catch(function () {
      showToast("Failed to load run history");
    });
}

function hideScheduleRunsModal() {
  window.TurnstoneHatch.closeShelf(
    document.getElementById("schedule-runs-shelf"),
  );
}

// ---------------------------------------------------------------------------
// Watches
// ---------------------------------------------------------------------------

function _populateWatchNodeSelect() {
  const sel = document.getElementById("admin-watch-node");
  const current = sel.value;
  const seen = {};
  setSafeHtml(sel, '<option value="">All nodes</option>');
  for (let i = 0; i < _adminWatches.length; i++) {
    const nid = _adminWatches[i].node_id || "";
    if (nid && !seen[nid]) {
      seen[nid] = true;
      const opt = document.createElement("option");
      opt.value = nid;
      opt.textContent = nid;
      sel.appendChild(opt);
    }
  }
  if (current) sel.value = current;
}

function loadAdminWatches() {
  authFetch("/v1/api/admin/watches")
    .then(function (r) {
      if (!r.ok) throw new Error("Failed to load watches");
      return r.json();
    })
    .then(function (data) {
      _adminWatches = data.watches || [];
      _populateWatchNodeSelect();
      const nodeFilter = document.getElementById("admin-watch-node").value;
      let filtered = _adminWatches;
      if (nodeFilter) {
        filtered = _adminWatches.filter(function (w) {
          return w.node_id === nodeFilter;
        });
      }
      _renderWatches(filtered);
    })
    .catch(function () {
      setSafeHtml(
        document.getElementById("admin-watches-table"),
        '<div class="dashboard-empty">Failed to load watches</div>',
      );
    });
}

function _formatInterval(secs) {
  if (!secs || secs <= 0) return "\u2014";
  if (secs >= 3600) return Math.round(secs / 3600) + "h";
  if (secs >= 60) return Math.round(secs / 60) + "m";
  return secs + "s";
}

function _renderWatches(watches) {
  const container = document.getElementById("admin-watches-table");
  if (!watches.length) {
    setSafeHtml(
      container,
      '<div class="dashboard-empty">No active watches. Watches are created when workstreams use the watch tool.</div>',
    );
    return;
  }
  let html = "";
  for (let i = 0; i < watches.length; i++) {
    const w = watches[i];
    const name = w.name || w.watch_id || "\u2014";
    const nodeShort = (w.node_id || "").slice(0, 8);
    const cmd = w.command || "";
    const cmdTrunc = cmd.length > 40 ? cmd.slice(0, 40) + "\u2026" : cmd;
    const interval = _formatInterval(w.interval_secs);
    const pollMax = w.max_polls ? w.max_polls : "\u221e";
    const pollLabel = (w.poll_count || 0) + "/" + pollMax;
    const cond = w.stop_on || "on change";
    const condTrunc = cond.length > 30 ? cond.slice(0, 30) + "\u2026" : cond;
    const active = w.active;
    const statusCls = active ? "watch-active" : "watch-completed";
    const statusLabel = active ? "active" : "done";
    const statusDot = active ? "\u25cf " : "\u25cb ";
    // Only active watches can be cancelled; completed rows render no menu.
    const cancelBtn = _kebabMenu([
      active
        ? {
            label: "cancel",
            kind: "danger",
            title: "Cancel watch",
            attrs: {
              "data-cancel-watch": w.watch_id,
              "data-watch-node": w.node_id || "",
              "data-watch-name": name,
            },
          }
        : null,
    ]);
    html +=
      '<div class="admin-row" role="listitem">' +
      '<span class="admin-col admin-col-wname">' +
      escapeHtml(name) +
      "</span>" +
      '<span class="admin-col admin-col-wnode" title="' +
      escapeHtml(w.node_id || "") +
      '"><code>' +
      escapeHtml(nodeShort) +
      "</code></span>" +
      '<span class="admin-col admin-col-wcmd" title="' +
      escapeHtml(cmd) +
      '"><code>' +
      escapeHtml(cmdTrunc) +
      "</code></span>" +
      '<span class="admin-col admin-col-winterval">' +
      escapeHtml(interval) +
      "</span>" +
      '<span class="admin-col admin-col-wpoll"><code>' +
      escapeHtml(pollLabel) +
      "</code></span>" +
      '<span class="admin-col admin-col-wcond" title="' +
      escapeHtml(cond) +
      '">' +
      escapeHtml(condTrunc) +
      "</span>" +
      '<span class="admin-col admin-col-wstatus"><span class="' +
      statusCls +
      '">' +
      statusDot +
      statusLabel +
      "</span></span>" +
      '<span class="admin-col admin-col-actions">' +
      cancelBtn +
      "</span></div>";
  }
  setSafeHtml(container, html);
  // Bind cancel buttons
  const btns = container.querySelectorAll("[data-cancel-watch]");
  for (let j = 0; j < btns.length; j++) {
    btns[j].addEventListener("click", function () {
      _cancelWatch(
        this.getAttribute("data-cancel-watch"),
        this.getAttribute("data-watch-node"),
        this.getAttribute("data-watch-name"),
      );
    });
  }
}

function _cancelWatch(watchId, nodeId, name) {
  showConfirmModal(
    "Cancel Watch",
    "Cancel watch \u2018" + name + "\u2019? This will stop future polling.",
    "Stop watch",
    function () {
      authFetch(
        "/v1/api/admin/watches/" + encodeURIComponent(watchId) + "/cancel",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ node_id: nodeId }),
        },
      )
        .then(function (r) {
          if (!r.ok) throw new Error("Cancel failed");
          showToast("Watch '" + name + "' cancelled");
          loadAdminWatches();
        })
        .catch(function () {
          showToast("Failed to cancel watch");
        });
    },
  );
}

// ---------------------------------------------------------------------------
// Create Channel Link Modal
// ---------------------------------------------------------------------------

let _channelWired = false;

function _channelWire() {
  if (_channelWired) return;
  _channelWired = true;
  const ctSel = document.getElementById("cc-type");
  ctSel.addEventListener("change", function () {
    document.getElementById("cc-uid").placeholder = _notifyIdPlaceholder(
      ctSel.value,
    );
  });
  document
    .getElementById("cc-submit")
    .addEventListener("click", submitCreateChannel);
}

function showCreateChannelModal() {
  if (!_adminChannelUserId) {
    showToast("Select a user first");
    return;
  }
  _channelWire();
  const shelf = document.getElementById("channel-shelf");
  document.getElementById("channel-shelf-error").classList.remove("is-visible");
  const ctSel = document.getElementById("cc-type");
  const uidInput = document.getElementById("cc-uid");
  ctSel.value = "discord";
  uidInput.value = "";
  uidInput.placeholder = _notifyIdPlaceholder(ctSel.value);
  window.TurnstoneHatch.openShelf(shelf);
  ctSel.focus();
}

function hideCreateChannelModal() {
  window.TurnstoneHatch.closeShelf(document.getElementById("channel-shelf"));
}

function submitCreateChannel() {
  const shelf = document.getElementById("channel-shelf");
  const channelType = document.getElementById("cc-type").value;
  const channelUserId = (document.getElementById("cc-uid").value || "").trim();
  const errEl = document.getElementById("channel-shelf-error");

  if (!channelUserId)
    return _showModalError(errEl, "External user ID is required");

  errEl.classList.remove("is-visible");
  window.TurnstoneHatch.setBusy(shelf, true);
  authFetch(
    "/v1/api/admin/users/" +
      encodeURIComponent(_adminChannelUserId) +
      "/channels",
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        channel_type: channelType,
        channel_user_id: channelUserId,
      }),
    },
  )
    .then(function (r) {
      if (r.status === 409)
        return r.json().then(function (d) {
          throw new Error(d.error || "Already linked");
        });
      if (!r.ok)
        return r.json().then(function (d) {
          throw new Error(d.error || "Failed");
        });
      return r.json();
    })
    .then(function () {
      window.TurnstoneHatch.setBusy(shelf, false);
      hideCreateChannelModal();
      showToast("Channel account linked");
      loadAdminChannels();
    })
    .catch(function (err) {
      window.TurnstoneHatch.setBusy(shelf, false);
      _showModalError(errEl, err.message || "Failed to link channel account");
    });
}

// ---------------------------------------------------------------------------
// Create Token Modal
// ---------------------------------------------------------------------------

let _tokenWired = false;

function _tokenWire() {
  if (_tokenWired) return;
  _tokenWired = true;
  document
    .getElementById("ct-submit")
    .addEventListener("click", submitCreateToken);
}

function showCreateTokenModal() {
  if (!_adminTokenUserId) {
    showToast("Select a user first");
    return;
  }
  _tokenWire();
  const shelf = document.getElementById("token-shelf");
  document.getElementById("token-shelf-error").classList.remove("is-visible");
  document.getElementById("ct-name").value = "";
  document.getElementById("ct-scopes").value = "read,write,approve";
  document.getElementById("ct-expires").value = "";
  window.TurnstoneHatch.openShelf(shelf);
  document.getElementById("ct-name").focus();
}

function hideCreateTokenModal() {
  window.TurnstoneHatch.closeShelf(document.getElementById("token-shelf"));
}

function submitCreateToken() {
  const shelf = document.getElementById("token-shelf");
  const name = (document.getElementById("ct-name").value || "").trim();
  const scopes = document.getElementById("ct-scopes").value;
  const expiresDays = document.getElementById("ct-expires").value;
  const errEl = document.getElementById("token-shelf-error");

  const body = { name: name, scopes: scopes };
  if (expiresDays) body.expires_days = parseInt(expiresDays, 10);

  errEl.classList.remove("is-visible");
  window.TurnstoneHatch.setBusy(shelf, true);
  authFetch(
    "/v1/api/admin/users/" + encodeURIComponent(_adminTokenUserId) + "/tokens",
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    },
  )
    .then(function (r) {
      if (!r.ok)
        return r.json().then(function (d) {
          throw new Error(d.error || "Failed");
        });
      return r.json();
    })
    .then(function (data) {
      window.TurnstoneHatch.setBusy(shelf, false);
      hideCreateTokenModal();
      _lastCreatedToken = data.token;
      showTokenCreatedModal(data.token);
      loadAdminTokens();
    })
    .catch(function (err) {
      window.TurnstoneHatch.setBusy(shelf, false);
      _showModalError(errEl, err.message || "Failed to create token");
    });
}

// ---------------------------------------------------------------------------
// Token Created Modal (show-once)
// ---------------------------------------------------------------------------

function showTokenCreatedModal(token) {
  document.getElementById("token-created-value").textContent = token;
  window.TurnstoneHatch.openDialog(
    document.getElementById("token-created-dialog"),
    {
      onClose: function () {
        _lastCreatedToken = "";
      },
    },
  );
}

function hideTokenCreatedModal() {
  const d = document.getElementById("token-created-dialog");
  if (d.open) d.close();
}

function copyCreatedToken() {
  if (!_lastCreatedToken) return;
  if (navigator.clipboard) {
    navigator.clipboard.writeText(_lastCreatedToken).then(function () {
      showToast("Token copied to clipboard");
    });
  } else {
    // Fallback: select the text
    const el = document.getElementById("token-created-value");
    const range = document.createRange();
    range.selectNodeContents(el);
    const sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
    showToast("Select and copy the token");
  }
}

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

// ---------------------------------------------------------------------------
// Settings — form-based editor grouped by section
// ---------------------------------------------------------------------------

let _settingsOriginal = {}; // original values for dirty detection

// Section display order
const _settingsSectionOrder = [
  "model",
  "session",
  "tools",
  "server",
  "cluster",
  "channels",
  "mcp",
  "ratelimit",
  "health",
  "judge",
  "skills",
  "memory",
];

function _settingsSectionLabel(section) {
  const labels = {
    model: "Model",
    session: "Session",
    tools: "Tools",
    server: "Server",
    cluster: "Cluster",
    channels: "Channels",
    audio: "Voice",
    mcp: "MCP",
    ratelimit: "Rate Limiting",
    health: "Health",
    judge: "Judge",
    skills: "Skills",
    memory: "Memory",
  };
  return labels[section] || section;
}

// ---------------------------------------------------------------------------
// TLS tab
// ---------------------------------------------------------------------------

function loadTlsCerts() {
  const statusEl = document.getElementById("tls-ca-status");
  const listEl = document.getElementById("tls-cert-list");
  if (!statusEl || !listEl) return;

  // Fetch CA status and cert list in parallel
  Promise.all([
    authFetch("/v1/api/admin/tls/ca").then(function (r) {
      if (!r.ok) throw new Error("Failed");
      return r.json();
    }),
    authFetch("/v1/api/admin/tls/certs").then(function (r) {
      if (!r.ok) return { certs: [] };
      return r.json();
    }),
  ])
    .then(function (results) {
      const data = results[0];
      const certData = results[1];
      while (statusEl.firstChild) statusEl.removeChild(statusEl.firstChild);
      while (listEl.firstChild) listEl.removeChild(listEl.firstChild);

      if (!data.enabled) {
        const msg = document.createElement("div");
        msg.className = "dashboard-empty";
        msg.textContent =
          "TLS is not enabled. Set tls.enabled = true in Settings.";
        statusEl.appendChild(msg);
        return;
      }

      // CA status bar
      const bar = document.createElement("div");
      bar.className = "tls-ca-bar";
      const caLabel = document.createElement("span");
      caLabel.textContent = "CA: " + data.ca_cn;
      const countLabel = document.createElement("span");
      countLabel.textContent = "Certificates: " + data.cert_count;
      bar.appendChild(caLabel);
      bar.appendChild(countLabel);
      statusEl.appendChild(bar);

      const certs = certData.certs || [];
      if (certs.length === 0) {
        const empty = document.createElement("div");
        empty.className = "dashboard-empty";
        empty.textContent = "No certificates issued yet.";
        listEl.appendChild(empty);
        return;
      }

      // Cert rows
      certs.forEach(function (c) {
        const row = document.createElement("div");
        row.className = "admin-row";
        row.setAttribute("role", "listitem");

        const colDomain = document.createElement("span");
        colDomain.className = "admin-col";
        colDomain.textContent = c.domain;

        const colSans = document.createElement("span");
        colSans.className = "admin-col";
        colSans.textContent = (c.domains || [c.domain]).join(", ");

        const colIssued = document.createElement("span");
        colIssued.className = "admin-col";
        colIssued.textContent = (c.issued_at || "")
          .slice(0, 16)
          .replace("T", " ");

        const colExpires = document.createElement("span");
        colExpires.className = "admin-col";
        const expires = new Date(c.expires_at);
        const isExpired = expires < new Date();
        colExpires.textContent =
          (isExpired ? "EXPIRED " : "") +
          (c.expires_at || "").slice(0, 16).replace("T", " ");
        if (isExpired) colExpires.style.color = "var(--red)";

        const colActions = document.createElement("span");
        colActions.className = "admin-col admin-col-actions";
        const kebab = _kebabMenuEl([
          {
            label: "Renew",
            attrs: {
              "data-tls-renew": c.domain,
              "aria-label": "Renew certificate for " + c.domain,
            },
          },
          {
            label: "Delete",
            kind: "danger",
            attrs: {
              "data-tls-delete": c.domain,
              "aria-label": "Delete certificate for " + c.domain,
            },
          },
        ]);
        colActions.appendChild(kebab);

        row.appendChild(colDomain);
        row.appendChild(colSans);
        row.appendChild(colIssued);
        row.appendChild(colExpires);
        row.appendChild(colActions);
        listEl.appendChild(row);
      });
      // Bind by attribute (matching the Models call site) rather than by
      // positional index into the kebab items, so this survives any future
      // single-item degrade (where _kebabMenu returns a bare button).
      listEl.querySelectorAll("[data-tls-renew]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          tlsRenewCert(this.getAttribute("data-tls-renew"));
        });
      });
      listEl.querySelectorAll("[data-tls-delete]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          tlsDeleteCert(this.getAttribute("data-tls-delete"));
        });
      });
    })
    .catch(function () {
      while (statusEl.firstChild) statusEl.removeChild(statusEl.firstChild);
      while (listEl.firstChild) listEl.removeChild(listEl.firstChild);
      const errMsg = document.createElement("div");
      errMsg.className = "dashboard-empty";
      errMsg.textContent = "Failed to load TLS status";
      statusEl.appendChild(errMsg);
    });
}

function tlsRenewCert(domain) {
  showConfirmModal(
    "Renew Certificate",
    "Force renew certificate for \u2018" + domain + "\u2019?",
    "Renew",
    function () {
      authFetch(
        "/v1/api/admin/tls/certs/" + encodeURIComponent(domain) + "/renew",
        { method: "POST" },
      )
        .then(function (r) {
          if (!r.ok) throw new Error("Renew failed");
          showToast("Certificate renewed for " + domain);
          loadTlsCerts();
        })
        .catch(function () {
          showToast("Failed to renew certificate", "error");
        });
    },
  );
}

function tlsDeleteCert(domain) {
  showConfirmModal(
    "Delete Certificate",
    "Delete certificate for \u2018" + domain + "\u2019? This cannot be undone.",
    "Delete",
    function () {
      authFetch("/v1/api/admin/tls/certs/" + encodeURIComponent(domain), {
        method: "DELETE",
      })
        .then(function (r) {
          if (!r.ok) throw new Error("Delete failed");
          showToast("Certificate deleted for " + domain);
          loadTlsCerts();
        })
        .catch(function () {
          showToast("Failed to delete certificate", "error");
        });
    },
  );
}

// ---------------------------------------------------------------------------
// Settings tab
// ---------------------------------------------------------------------------

function loadSettings() {
  const el = document.getElementById("admin-settings-content");
  if (!el) return;

  Promise.all([
    authFetch("/v1/api/admin/settings").then(function (r) {
      if (!r.ok) throw new Error("Failed to load settings");
      return r.json();
    }),
    authFetch("/v1/api/admin/settings/schema").then(function (r) {
      if (!r.ok) throw new Error("Failed to load schema");
      return r.json();
    }),
    authFetch("/v1/api/admin/model-definitions").then(function (r) {
      if (!r.ok) return { models: [] };
      return r.json();
    }),
  ])
    .then(function (results) {
      const valuesArr = results[0].settings || [];
      const schemaArr = results[1].schema || [];
      const modelDefs = results[2].models || [];

      // Build schema lookup
      const schemaMap = {};
      for (let i = 0; i < schemaArr.length; i++) {
        schemaMap[schemaArr[i].key] = schemaArr[i];
      }

      // Merge values + schema.  Skip what the Models page of the settings
      // chooses (model_settings.js names the keys itself, so a new role can't
      // drift back into this list).  judge.* keeps its own prefix skip
      // below: it covers more than the two judge role aliases (the output-guard
      // toggle, thresholds, ...), all of which live on the Judge tab.
      const merged = {};
      for (let j = 0; j < valuesArr.length; j++) {
        const v = valuesArr[j];
        if (v.key.startsWith("judge.")) continue;
        if (window.MODEL_ROLE_KEYS.includes(v.key)) continue;
        const s = schemaMap[v.key] || {};
        merged[v.key] = {
          key: v.key,
          value: v.value,
          source: v.source,
          type: v.type || s.type || "str",
          default_value: s.default !== undefined ? s.default : "",
          description: v.description || s.description || "",
          section: v.section || s.section || "",
          is_secret: v.is_secret || false,
          min_value: s.min_value,
          max_value: s.max_value,
          choices: s.choices || null,
          restart_required: v.restart_required || false,
          changed_by: v.changed_by || "",
          updated: v.updated || "",
          help: s.help || "",
          reference_url: s.reference_url || "",
        };
      }

      // Inject dynamic choices for model alias settings from model definitions.
      const enabledAliases = [""];
      for (let m = 0; m < modelDefs.length; m++) {
        if (modelDefs[m].enabled) enabledAliases.push(modelDefs[m].alias);
      }
      if (enabledAliases.length > 1) {
        for (let ak = 0; ak < ALIAS_SETTING_KEYS.length; ak++) {
          const aliasKey = ALIAS_SETTING_KEYS[ak];
          if (merged[aliasKey]) merged[aliasKey].choices = enabledAliases;
        }
      }

      _settingsOriginal = {};

      // Group by section
      const grouped = {};
      const keys = Object.keys(merged);
      for (let k = 0; k < keys.length; k++) {
        const item = merged[keys[k]];
        const sec = item.section || "other";
        if (!grouped[sec]) grouped[sec] = [];
        grouped[sec].push(item);
      }

      _renderSettings(el, grouped);
    })
    .catch(function (err) {
      // NOTE: escapeHtml sanitises err.message before insertion.
      setSafeHtml(
        el,
        '<div class="dashboard-empty">Failed to load settings: ' +
          escapeHtml(err.message || String(err)) +
          "</div>",
      );
    });
}

function _renderSettings(container, grouped) {
  let html = "";

  for (let i = 0; i < _settingsSectionOrder.length; i++) {
    const sec = _settingsSectionOrder[i];
    const items = grouped[sec];
    if (!items || items.length === 0) continue;

    html +=
      '<div class="settings-section" data-section="' +
      sec +
      '" data-collapsed>';
    html +=
      '<div class="settings-section-header" role="button" tabindex="0" aria-expanded="false" aria-controls="settings-body-' +
      sec +
      '">';
    html += "<span>" + _settingsSectionLabel(sec) + "</span>";
    html += "</div>";
    html +=
      '<div class="settings-section-body" id="settings-body-' + sec + '">';

    for (let j = 0; j < items.length; j++) {
      html += _renderSettingRow(items[j]);
    }

    html += "</div></div>";
  }

  // Render any sections not in the explicit order
  const allSections = Object.keys(grouped);
  for (let s = 0; s < allSections.length; s++) {
    if (_settingsSectionOrder.indexOf(allSections[s]) === -1) {
      const extra = grouped[allSections[s]];
      html +=
        '<div class="settings-section" data-section="' +
        allSections[s] +
        '" data-collapsed>';
      html +=
        '<div class="settings-section-header" role="button" tabindex="0" aria-expanded="false" aria-controls="settings-body-' +
        allSections[s] +
        '">';
      html += "<span>" + _settingsSectionLabel(allSections[s]) + "</span>";
      html += "</div>";
      html +=
        '<div class="settings-section-body" id="settings-body-' +
        allSections[s] +
        '">';
      for (let x = 0; x < extra.length; x++) {
        html += _renderSettingRow(extra[x]);
      }
      html += "</div></div>";
    }
  }

  setSafeHtml(container, html);

  // Bind handlers via data-* attributes — a key with an apostrophe
  // would otherwise break out of the JS string when the HTML parser
  // decodes &#39; before JS evaluation.
  const sectionHeaders = container.querySelectorAll(".settings-section-header");
  for (let sh = 0; sh < sectionHeaders.length; sh++) {
    sectionHeaders[sh].addEventListener("click", function () {
      _toggleSettingsSection(this);
    });
    sectionHeaders[sh].addEventListener("keydown", function (e) {
      _onSettingsHeaderKey(e, this);
    });
  }
  // Help-button clicks are handled by the document-delegated listener
  // below; no per-button binding is needed here (and re-binding on each
  // render would leak listeners onto reused DOM).

  // Store original values for dirty detection + wire per-key change
  // handlers off data-setting-key (no key interpolation into JS).
  const inputs = container.querySelectorAll("[data-setting-key]");
  for (let n = 0; n < inputs.length; n++) {
    const inp = inputs[n];
    const key = inp.getAttribute("data-setting-key");
    if (inp.type === "checkbox") {
      _settingsOriginal[key] = inp.checked;
    } else {
      _settingsOriginal[key] = inp.value;
    }
    const evtName =
      inp.type === "checkbox" || inp.tagName === "SELECT" ? "change" : "input";
    inp.addEventListener(evtName, function () {
      _onSettingChange(this);
    });
  }
  const saveBtns = container.querySelectorAll("[data-save-key]");
  for (let sb = 0; sb < saveBtns.length; sb++) {
    saveBtns[sb].addEventListener("click", function () {
      _saveSettingValue(this.getAttribute("data-save-key"));
    });
  }
  const resetBtns = container.querySelectorAll("[data-reset-key]");
  for (let rb = 0; rb < resetBtns.length; rb++) {
    resetBtns[rb].addEventListener("click", function () {
      _resetSetting(this.getAttribute("data-reset-key"));
    });
  }
}

function _renderSettingRow(item) {
  const shortKey =
    item.key.indexOf(".") !== -1
      ? item.key.substring(item.key.indexOf(".") + 1)
      : item.key;
  const escapedKey = escapeHtml(item.key);
  const escapedShort = escapeHtml(shortKey);
  const escapedDesc = escapeHtml(item.description);

  // Description (short TLDR) renders inline below the key.  The ? button
  // gates the long-form help paragraph + any reference_url link.
  const hasHelp = !!(item.help || item.reference_url);
  const helpId = escapedKey + "-help";

  let html = '<div class="settings-row" data-row-key="' + escapedKey + '">';

  // Label column
  html += '<div class="settings-label-col">';
  html += '<div class="settings-label">';
  html += escapeHtml(shortKey);
  if (hasHelp) {
    html +=
      ' <button type="button" class="settings-help-btn" ' +
      'data-help-target="' +
      helpId +
      '" aria-label="Help for ' +
      escapedShort +
      '" aria-expanded="false" title="More info"></button>';
  }
  html += "</div>";
  if (item.description) {
    html += '<div class="settings-desc">' + escapedDesc + "</div>";
  }
  if (hasHelp) {
    html +=
      '<div id="' +
      helpId +
      '" class="settings-help-popover" style="display:none">';
    if (item.help) {
      html +=
        '<span class="settings-help-text">' + escapeHtml(item.help) + "</span>";
    }
    if (item.reference_url) {
      html +=
        ' <a href="' +
        escapeHtml(item.reference_url) +
        '" target="_blank" rel="noopener" class="settings-help-ref">learn more</a>';
    }
    html += "</div>";
  }
  html += "</div>";

  // Input column
  html += '<div class="settings-input">';
  if (item.is_secret) {
    html +=
      '<input type="password" data-setting-key="' +
      escapedKey +
      '" aria-label="Secret value for ' +
      escapedShort +
      '" autocomplete="off" value="" placeholder="' +
      (item.source === "storage" ? "***" : "not set") +
      '">';
  } else if (item.type === "bool") {
    const checked =
      item.value === true || item.value === "true" ? " checked" : "";
    html +=
      '<label class="settings-toggle"><input type="checkbox" data-setting-key="' +
      escapedKey +
      '" aria-label="' +
      escapedShort +
      '"' +
      checked +
      '><span class="settings-toggle-slider"></span></label>';
  } else if (item.choices && item.choices.length > 0) {
    html +=
      '<select data-setting-key="' +
      escapedKey +
      '" aria-label="' +
      escapedShort +
      '">';
    for (let c = 0; c < item.choices.length; c++) {
      const sel = item.choices[c] === String(item.value) ? " selected" : "";
      let label;
      if (item.choices[c] !== "") {
        label = escapeHtml(item.choices[c]);
      } else if (ALIAS_SETTING_KEYS.indexOf(item.key) !== -1) {
        label = "(server default)";
      } else if (INHERIT_EMPTY_LABEL_KEYS.indexOf(item.key) !== -1) {
        label = "(inherit)";
      } else {
        label = "(none)";
      }
      html +=
        '<option value="' +
        escapeHtml(item.choices[c]) +
        '"' +
        sel +
        ">" +
        label +
        "</option>";
    }
    html += "</select>";
  } else if (item.type === "int" || item.type === "float") {
    const step = item.type === "float" ? "0.01" : "1";
    const minAttr =
      item.min_value !== null && item.min_value !== undefined
        ? ' min="' + item.min_value + '"'
        : "";
    const maxAttr =
      item.max_value !== null && item.max_value !== undefined
        ? ' max="' + item.max_value + '"'
        : "";
    // A null registry default means "unset = inherit" (e.g.
    // model.temperature): blank is a saveable state, not a validation
    // error — the save handler maps it to reset-to-default.
    const nullableAttr =
      item.default_value === null
        ? ' data-nullable="1" placeholder="(inherit model default)"'
        : "";
    html +=
      '<input type="number" data-setting-key="' +
      escapedKey +
      '" aria-label="' +
      escapedShort +
      '" value="' +
      escapeHtml(String(item.value != null ? item.value : "")) +
      '" step="' +
      step +
      '"' +
      minAttr +
      maxAttr +
      nullableAttr +
      ">";
  } else {
    // str
    html +=
      '<input type="text" data-setting-key="' +
      escapedKey +
      '" aria-label="' +
      escapedShort +
      '" value="' +
      escapeHtml(String(item.value != null ? item.value : "")) +
      '">';
  }
  html += "</div>";

  // Actions column
  html += '<div class="settings-actions">';

  // Restart badge (left of source badge, hidden until dirty or post-save)
  if (item.restart_required) {
    html +=
      '<span class="settings-restart-badge" data-restart-key="' +
      escapedKey +
      '">restart</span>';
  }

  // Source badge
  if (item.source === "storage") {
    html += '<span class="scope-badge scope-write">storage</span>';
  } else {
    html += '<span class="scope-badge settings-badge-default">default</span>';
  }

  // Save button (hidden until value changes)
  html +=
    '<button class="settings-save-btn" data-save-key="' +
    escapedKey +
    '">save</button>';

  // Reset link (when stored — including secrets, to clear legacy overrides)
  if (item.source === "storage") {
    html +=
      '<button class="settings-reset-btn" data-reset-key="' +
      escapedKey +
      '">reset</button>';
  }

  html += "</div>";
  html += "</div>";
  return html;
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

function _onSettingsHeaderKey(e, el) {
  if ((e.key === "Enter" || e.key === " ") && !e.repeat) {
    e.preventDefault();
    _toggleSettingsSection(el);
  }
}

function _toggleSettingsSection(headerEl) {
  const section = headerEl.parentElement;
  if (section.hasAttribute("data-collapsed")) {
    section.removeAttribute("data-collapsed");
    headerEl.setAttribute("aria-expanded", "true");
  } else {
    section.setAttribute("data-collapsed", "");
    headerEl.setAttribute("aria-expanded", "false");
  }
}

function _onSettingChange(inp) {
  // ``inp`` is the input element the listener fired on — passed in by
  // the per-input event-listener callback so we avoid a document-wide
  // selector per keystroke.  Save button + restart badge for this key
  // live inside the same ``.settings-row`` (which carries the unique
  // ``data-row-key``).
  const row = inp.closest(".settings-row");
  if (!row) return;
  const saveBtn = row.querySelector("[data-save-key]");
  if (!saveBtn) return;
  const key = inp.getAttribute("data-setting-key");

  let current;
  if (inp.type === "checkbox") {
    current = inp.checked;
  } else {
    current = inp.value;
  }

  const orig = _settingsOriginal[key];
  let dirty;
  if (inp.type === "checkbox") {
    dirty = current !== orig;
  } else if (inp.type === "number" && current !== "" && orig !== "") {
    // Compare numerically to avoid false positives (0.1 vs 0.10)
    dirty = Number(current) !== Number(orig);
  } else {
    dirty = String(current) !== String(orig);
  }

  // Disable save for empty number fields (server will reject) — EXCEPT
  // nullable-default settings, where blank is a saveable state meaning
  // "inherit" (the save handler maps it to reset-to-default).
  const emptyNumber =
    inp.type === "number" &&
    current === "" &&
    inp.getAttribute("data-nullable") !== "1";
  if (dirty && !emptyNumber) {
    saveBtn.classList.add("visible");
  } else {
    saveBtn.classList.remove("visible");
  }

  // Show/hide restart badge alongside dirty state (but keep it if already saved)
  const restartBadge = row.querySelector("[data-restart-key]");
  if (restartBadge && !restartBadge.classList.contains("saved")) {
    restartBadge.classList.toggle("visible", dirty);
  }
}

function _saveSettingValue(key) {
  const inp = document.querySelector('[data-setting-key="' + key + '"]');
  const saveBtn = document.querySelector('[data-save-key="' + key + '"]');
  if (!inp) return;

  let value;
  if (inp.type === "checkbox") {
    value = inp.checked;
  } else if (inp.type === "number") {
    if (inp.value === "") {
      if (inp.getAttribute("data-nullable") === "1") {
        // Blank on a nullable-default setting means "inherit": clear any
        // stored override (reset), or nothing to do if already default.
        if (document.querySelector('[data-reset-key="' + key + '"]')) {
          _resetSetting(key);
        } else if (saveBtn) {
          saveBtn.classList.remove("visible");
        }
        return;
      }
      showToast("Value is required");
      return;
    }
    value = Number(inp.value);
  } else if (inp.type === "password") {
    if (inp.value === "") {
      // Nothing to save — user didn't enter a value.
      if (saveBtn) saveBtn.classList.remove("visible");
      return;
    }
    value = inp.value;
  } else {
    value = inp.value;
  }

  if (saveBtn) {
    saveBtn.textContent = "saving\u2026";
    saveBtn.disabled = true;
  }

  authFetch("/v1/api/admin/settings/" + encodeURIComponent(key), {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ value: value }),
  })
    .then(function (r) {
      if (!r.ok)
        return r.json().then(function (d) {
          throw new Error(d.error || "Save failed");
        });
      return r.json();
    })
    .then(function () {
      // Update original so dirty detection resets
      if (inp.type === "checkbox") {
        _settingsOriginal[key] = inp.checked;
      } else if (inp.type === "password") {
        // Clear the field after save; show "***" placeholder.
        inp.value = "";
        inp.placeholder = "***";
        _settingsOriginal[key] = "";
      } else {
        _settingsOriginal[key] = inp.value;
      }
      if (saveBtn) {
        saveBtn.textContent = "save";
        saveBtn.disabled = false;
        saveBtn.classList.remove("visible");
      }

      // Update source badge to "storage"
      const row = document.querySelector('[data-row-key="' + key + '"]');
      if (row) {
        const badge = row.querySelector(".scope-badge");
        if (badge) {
          badge.className = "scope-badge scope-write";
          badge.textContent = "storage";
        }
        // Add reset button if not present
        if (!row.querySelector('[data-reset-key="' + key + '"]')) {
          const actions = row.querySelector(".settings-actions");
          if (actions) {
            const resetBtn = document.createElement("button");
            resetBtn.className = "settings-reset-btn";
            resetBtn.setAttribute("data-reset-key", key);
            resetBtn.textContent = "reset";
            resetBtn.onclick = function () {
              _resetSetting(key);
            };
            actions.appendChild(resetBtn);
          }
        }
      }

      // Show restart badge post-save (stays until page reload = restart)
      const restartBadge = document.querySelector(
        '[data-restart-key="' + key + '"]',
      );
      if (restartBadge) {
        restartBadge.classList.add("visible");
        restartBadge.classList.add("saved");
      }

      // Brief row flash for visual feedback
      if (
        row &&
        !window.matchMedia("(prefers-reduced-motion: reduce)").matches
      ) {
        row.style.background = "var(--accent-glow)";
        setTimeout(function () {
          row.style.background = "";
        }, 600);
      }

      showToast(
        "Saved " + key + (restartBadge ? " \u2014 restart required" : ""),
      );

      // If this is a theme setting, apply it immediately.  Don't call
      // onThemeChange — it would fire a redundant PUT since the settings
      // save above already persisted the value.
      if (key === "interface.theme") {
        const isLight = value === "light";
        document.documentElement.dataset.theme = isLight ? "light" : "";
        localStorage.setItem(
          "turnstone_interface.theme",
          isLight ? "light" : "dark",
        );
        const themeBtn = document.getElementById("theme-toggle");
        if (themeBtn) {
          themeBtn.textContent = isLight ? "\u2600" : "\u263E";
          themeBtn.title = isLight
            ? "Switch to dark theme"
            : "Switch to light theme";
          themeBtn.setAttribute(
            "aria-label",
            isLight ? "Switch to dark theme" : "Switch to light theme",
          );
        }
      }
    })
    .catch(function (err) {
      if (saveBtn) {
        saveBtn.textContent = "save";
        saveBtn.disabled = false;
      }
      showToast("Error: " + (err.message || err));
    });
}

function _resetSetting(key) {
  showConfirmModal(
    "Reset Setting",
    "Reset \u2018" +
      key +
      "\u2019 to its default value? The stored override will be removed.",
    "Reset",
    function () {
      authFetch("/v1/api/admin/settings/" + encodeURIComponent(key), {
        method: "DELETE",
      })
        .then(function (r) {
          if (!r.ok)
            return r.json().then(function (d) {
              throw new Error(d.error || "Reset failed");
            });
          showToast("Reset " + key + " to default");
          loadSettings();
        })
        .catch(function (err) {
          showToast("Error: " + (err.message || err));
        });
    },
  );
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

// Show an error message in a shelf's sh-alert element. The .is-visible class
// is the canonical toggle — see `.sh-alert` in hatch.css. Do NOT use
// `el.style.display = "block"` here; the CSS rule `.sh-alert { display: none }`
// is selector-equivalent and will hide the element again as soon as the
// inline style is cleared. Hide side is `el.classList.remove("is-visible")`.
function _showModalError(el, msg) {
  el.textContent = msg;
  el.classList.add("is-visible");
  // The alert sits at the top of the scrollable body; the submit button in
  // the sticky foot. At scroll-bottom a failed submit would otherwise paint
  // nothing in view.
  if (el.scrollIntoView) el.scrollIntoView({ block: "nearest" });
}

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
  const tcCopy = document.getElementById("tc-copy");
  if (tcCopy) tcCopy.addEventListener("click", copyCreatedToken);
})();

// ---------------------------------------------------------------------------
// Node Metadata tab
// ---------------------------------------------------------------------------

let _nodeMetaCache = {};

function loadAdminNodeMetadata() {
  const container = document.getElementById("admin-node-metadata-content");
  if (!container) return;
  setSafeHtml(container, '<div class="dashboard-empty">Loading\u2026</div>');

  // Single bulk fetch for all node metadata
  authFetch("/v1/api/admin/node-metadata")
    .then(function (r) {
      if (!r.ok) throw new Error("Failed");
      return r.json();
    })
    .then(function (data) {
      _nodeMetaCache = data.nodes || {};
      _renderNodeMetadata();
    })
    .catch(function () {
      setSafeHtml(
        container,
        '<div class="dashboard-empty">Failed to load node metadata</div>',
      );
    });
}

function _renderNodeMetadata() {
  const container = document.getElementById("admin-node-metadata-content");
  if (!container) return;
  const nodeIds = Object.keys(_nodeMetaCache).sort();
  if (!nodeIds.length) {
    setSafeHtml(
      container,
      '<div class="dashboard-empty">No nodes registered</div>',
    );
    return;
  }

  let html = "";
  nodeIds.forEach(function (nid) {
    const meta = _nodeMetaCache[nid] || [];
    html +=
      '<div class="settings-section" data-section="nm-' +
      escapeHtml(nid) +
      '" data-collapsed>';
    html +=
      '<div class="settings-section-header" role="button" tabindex="0" aria-expanded="false" ';
    html += 'aria-controls="nm-body-' + escapeHtml(nid) + '">';
    html +=
      "<span>" +
      escapeHtml(nid) +
      " <small>(" +
      meta.length +
      " keys)</small></span>";
    html += "</div>";
    html +=
      '<div class="settings-section-body" id="nm-body-' +
      escapeHtml(nid) +
      '">';

    // Table of metadata — all values passed through escapeHtml()
    if (meta.length) {
      html += '<table class="nm-table">';
      html +=
        '<caption class="sr-only">Metadata for node ' +
        escapeHtml(nid) +
        "</caption>";
      html += '<thead><tr><th scope="col">Key</th>';
      html += '<th scope="col">Value</th>';
      html += '<th scope="col">Source</th>';
      html +=
        '<th scope="col"><span class="sr-only">Actions</span></th></tr></thead><tbody>';
      meta.forEach(function (m) {
        const valStr =
          typeof m.value === "object"
            ? JSON.stringify(m.value)
            : String(m.value);
        const isAuto = m.source === "auto";
        html += "<tr>";
        html += '<td class="nm-key">' + escapeHtml(m.key) + "</td>";
        html +=
          '<td class="nm-val" title="' +
          escapeHtml(valStr) +
          '">' +
          escapeHtml(valStr) +
          "</td>";
        html +=
          '<td><span class="nm-source-badge nm-source-' +
          escapeHtml(m.source) +
          '">' +
          escapeHtml(m.source) +
          "</span></td>";
        html += "<td>";
        if (!isAuto) {
          html +=
            '<button class="admin-btn-danger nm-del-btn" aria-label="Delete ' +
            escapeHtml(m.key) +
            '" data-node="' +
            escapeHtml(nid) +
            '" data-key="' +
            escapeHtml(m.key) +
            '">Del</button>';
        }
        html += "</td></tr>";
      });
      html += "</tbody></table>";
    } else {
      html +=
        '<div class="dashboard-empty" style="padding:8px">No metadata</div>';
    }

    // Add metadata form
    html += '<div class="nm-add-row">';
    html +=
      '<input id="nm-key-' +
      escapeHtml(nid) +
      '" type="text" placeholder="key" aria-label="Metadata key">';
    html +=
      '<input id="nm-val-' +
      escapeHtml(nid) +
      '" type="text" placeholder="value (JSON or string)" aria-label="Metadata value">';
    html +=
      '<button class="admin-btn-action nm-add-btn" data-node="' +
      escapeHtml(nid) +
      '" style="white-space:nowrap">Add</button>';
    html += "</div>";

    html += "</div></div>";
  });
  setSafeHtml(container, html);

  // Bind section-header click/keydown (no inline handlers — keys come
  // from operator-controlled node IDs and would be a footgun in a
  // ``onclick="..._('NID')"`` attribute).
  const nmHeaders = container.querySelectorAll(".settings-section-header");
  for (let nh = 0; nh < nmHeaders.length; nh++) {
    nmHeaders[nh].addEventListener("click", function () {
      _toggleSettingsSection(this);
    });
    nmHeaders[nh].addEventListener("keydown", function (e) {
      _onSettingsHeaderKey(e, this);
    });
  }

  // Bind button handlers (data-* attrs carry node/key context)
  const delBtns = container.querySelectorAll(".nm-del-btn");
  for (let d = 0; d < delBtns.length; d++) {
    delBtns[d].addEventListener("click", function () {
      _deleteNodeMeta(
        this.getAttribute("data-node"),
        this.getAttribute("data-key"),
      );
    });
  }
  const addBtns = container.querySelectorAll(".nm-add-btn");
  for (let a = 0; a < addBtns.length; a++) {
    addBtns[a].addEventListener("click", function () {
      _addNodeMeta(this.getAttribute("data-node"));
    });
  }
}

function _addNodeMeta(nodeId) {
  const keyEl = document.getElementById("nm-key-" + nodeId);
  const valEl = document.getElementById("nm-val-" + nodeId);
  if (!keyEl || !valEl) return;
  const key = keyEl.value.trim();
  const rawVal = valEl.value.trim();
  if (!key) {
    showToast("Key is required", "error");
    return;
  }

  let value;
  try {
    value = JSON.parse(rawVal);
  } catch (e) {
    value = rawVal;
  }

  authFetch(
    "/v1/api/admin/nodes/" +
      encodeURIComponent(nodeId) +
      "/metadata/" +
      encodeURIComponent(key),
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ value: value }),
    },
  )
    .then(function (r) {
      if (!r.ok)
        return r
          .json()
          .catch(function () {
            return {};
          })
          .then(function (d) {
            throw new Error(d.error || "Failed");
          });
      showToast("Metadata set");
      loadAdminNodeMetadata();
    })
    .catch(function (e) {
      showToast(e.message, "error");
    });
}

function _deleteNodeMeta(nodeId, key) {
  showConfirmModal(
    "Delete Metadata",
    'Delete key "' + key + '" from node ' + nodeId + "?",
    "Delete",
    function () {
      authFetch(
        "/v1/api/admin/nodes/" +
          encodeURIComponent(nodeId) +
          "/metadata/" +
          encodeURIComponent(key),
        {
          method: "DELETE",
        },
      )
        .then(function (r) {
          if (!r.ok)
            return r
              .json()
              .catch(function () {
                return {};
              })
              .then(function (d) {
                throw new Error(d.error || "Failed");
              });
          showToast("Metadata deleted");
          loadAdminNodeMetadata();
        })
        .catch(function (e) {
          showToast(e.message, "error");
        });
    },
  );
}

// Wire the shared row-action menu once.  admin.js loads at the end of the
// console <body>, so the document-level delegation below covers every admin
// table (including those rendered by governance.js, which loads after).
_initKebabMenus();
