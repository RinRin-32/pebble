/* Governance tabs — policies, skills, usage, audit */

// ---------------------------------------------------------------------------
// Module state
// ---------------------------------------------------------------------------
let _govPolicies = [];
let _govUsageRange = "7d";
let _govUsageGroupBy = "day";
let _govAuditEvents = [];
let _govAuditTotal = 0;
let _govAuditOffset = 0;

// ---------------------------------------------------------------------------
// Tool Policies
// ---------------------------------------------------------------------------

function loadGovPolicies() {
  authFetch("/v1/api/admin/policies")
    .then(function (r) {
      if (!r.ok) throw new Error("Failed");
      return r.json();
    })
    .then(function (data) {
      _govPolicies = data.policies || [];
      _renderGovPolicies(_govPolicies);
    })
    .catch(function () {
      setSafeHtml(
        document.getElementById("admin-policies-table"),
        '<div class="dashboard-empty">Failed to load policies</div>',
      );
    });
}

function _renderGovPolicies(items) {
  const el = document.getElementById("admin-policies-table");
  if (!items.length) {
    setSafeHtml(
      el,
      '<div class="dashboard-empty">No tool policies defined</div>',
    );
    return;
  }
  let html = "";
  for (let i = 0; i < items.length; i++) {
    const p = items[i];
    const actionCls = "policy-badge policy-" + p.action;
    const statusDot = p.enabled
      ? '<span class="watch-active" title="Enabled">\u25CF active</span>'
      : '<span class="watch-completed" title="Disabled">\u25CB disabled</span>';
    html +=
      '<div class="admin-row" role="listitem">' +
      '<span class="admin-col admin-col-pname">' +
      escapeHtml(p.name) +
      "</span>" +
      '<span class="admin-col admin-col-ppattern"><code>' +
      escapeHtml(p.tool_pattern) +
      "</code></span>" +
      '<span class="admin-col admin-col-paction"><span class="' +
      actionCls +
      '">' +
      escapeHtml(p.action) +
      "</span></span>" +
      '<span class="admin-col admin-col-ppriority">' +
      p.priority +
      "</span>" +
      '<span class="admin-col admin-col-pstatus">' +
      statusDot +
      "</span>" +
      '<span class="admin-col admin-col-actions">' +
      _kebabMenu([
        { label: "edit", attrs: { "data-edit-policy": p.policy_id } },
        {
          label: "delete",
          kind: "danger",
          attrs: {
            "data-delete-policy": p.policy_id,
            "data-policy-name": p.name,
          },
        },
      ]) +
      "</span></div>";
  }
  setSafeHtml(el, html);
  el.querySelectorAll("[data-edit-policy]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      showEditPolicyModal(this.getAttribute("data-edit-policy"));
    });
  });
  el.querySelectorAll("[data-delete-policy]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      const pid = this.getAttribute("data-delete-policy");
      const pname = this.getAttribute("data-policy-name");
      showConfirmModal(
        "Delete Policy",
        'Delete policy "' + pname + '"?',
        "Delete",
        function () {
          authFetch("/v1/api/admin/policies/" + pid, { method: "DELETE" })
            .then(function (r) {
              if (!r.ok) throw new Error();
              return r.json();
            })
            .then(function () {
              showToast("Policy deleted");
              loadGovPolicies();
            })
            .catch(function () {
              showToast("Failed to delete policy");
            });
        },
      );
    });
  });
}

// --- Tool-policy shelf (create + edit) ---
// One pane-scoped shelf; the priority field is annotated with its evaluation
// neighbors from the already-loaded _govPolicies (highest priority first), so
// "where does 200 land?" answers itself while typing. No backend involved.

let _polWired = false;

function _polChip(text) {
  const span = document.createElement("span");
  span.className = "match-chip";
  span.textContent = text;
  return span;
}

function _polRenderNeighbors() {
  const strip = document.getElementById("pol-neighbors");
  while (strip.firstChild) strip.removeChild(strip.firstChild);
  const selfId = document.getElementById("pol-id").value;
  const pr = parseInt(document.getElementById("pol-priority").value, 10) || 0;
  const others = _govPolicies.filter(function (q) {
    return q.policy_id !== selfId;
  });
  if (!others.length) return;
  // Highest priority evaluates first: the policy just BEFORE us is the
  // smallest priority above ours; just AFTER us, the largest below.
  let before = null;
  let after = null;
  others.forEach(function (q) {
    if (q.priority > pr && (!before || q.priority < before.priority))
      before = q;
    if (q.priority <= pr && (!after || q.priority > after.priority)) after = q;
  });
  const count = document.createElement("span");
  count.className = "match-count";
  count.textContent = "evaluates";
  strip.appendChild(count);
  if (before) {
    const lbl = document.createElement("span");
    lbl.className = "match-count";
    lbl.textContent = "after";
    strip.appendChild(lbl);
    strip.appendChild(_polChip(before.name + " (" + before.priority + ")"));
  } else {
    const first = document.createElement("span");
    first.className = "match-count";
    first.textContent = "first";
    strip.appendChild(first);
  }
  if (after) {
    const lbl2 = document.createElement("span");
    lbl2.className = "match-count";
    lbl2.textContent = "\u00b7 before";
    strip.appendChild(lbl2);
    strip.appendChild(_polChip(after.name + " (" + after.priority + ")"));
  } else if (before) {
    const last = document.createElement("span");
    last.className = "match-count";
    last.textContent = "\u00b7 last";
    strip.appendChild(last);
  }
}

function _polWire() {
  if (_polWired) return;
  _polWired = true;
  document
    .getElementById("pol-priority")
    .addEventListener("input", _polRenderNeighbors);
  document
    .getElementById("pol-submit")
    .addEventListener("click", _submitPolicyShelf);
}

function showCreatePolicyModal() {
  _polWire();
  document.getElementById("policy-shelf-error").classList.remove("is-visible");
  document.getElementById("pol-id").value = "";
  document.getElementById("pol-name").value = "";
  document.getElementById("pol-pattern").value = "";
  document.getElementById("pol-action").value = "ask";
  document.getElementById("pol-priority").value = "0";
  document.getElementById("pol-enabled").checked = true;
  document.getElementById("pol-enabled-row").hidden = true;
  document.getElementById("policy-shelf-title").textContent = "New tool policy";
  document.getElementById("policy-shelf-tag").textContent = "POL-NEW";
  const shelf = document.getElementById("policy-shelf");
  shelf.setAttribute("data-kind", "create");
  document.getElementById("pol-submit").textContent = "Create";
  _polRenderNeighbors();
  window.TurnstoneHatch.openShelf(shelf);
  document.getElementById("pol-name").focus();
}

function hideCreatePolicyModal() {
  window.TurnstoneHatch.closeShelf(document.getElementById("policy-shelf"));
}

function showEditPolicyModal(policyId) {
  _polWire();
  let policy = null;
  for (let i = 0; i < _govPolicies.length; i++) {
    if (_govPolicies[i].policy_id === policyId) {
      policy = _govPolicies[i];
      break;
    }
  }
  if (!policy) return;
  document.getElementById("policy-shelf-error").classList.remove("is-visible");
  document.getElementById("pol-id").value = policyId;
  document.getElementById("pol-name").value = policy.name;
  document.getElementById("pol-pattern").value = policy.tool_pattern;
  document.getElementById("pol-action").value = policy.action;
  document.getElementById("pol-priority").value = policy.priority;
  document.getElementById("pol-enabled").checked = policy.enabled;
  document.getElementById("pol-enabled-row").hidden = false;
  document.getElementById("policy-shelf-title").textContent =
    "Edit tool policy \u2014 " + policy.name;
  document.getElementById("policy-shelf-tag").textContent = "POL-EDIT";
  const shelf = document.getElementById("policy-shelf");
  shelf.setAttribute("data-kind", "edit");
  document.getElementById("pol-submit").textContent = "Save";
  _polRenderNeighbors();
  window.TurnstoneHatch.openShelf(shelf);
  document.getElementById("pol-name").focus();
}

function hideEditPolicyModal() {
  hideCreatePolicyModal();
}

function _submitPolicyShelf() {
  const shelf = document.getElementById("policy-shelf");
  const errEl = document.getElementById("policy-shelf-error");
  const policyId = document.getElementById("pol-id").value;
  const name = document.getElementById("pol-name").value.trim();
  const pattern = document.getElementById("pol-pattern").value.trim();
  if (!name || !pattern) {
    errEl.textContent = "Name and pattern are required";
    errEl.classList.add("is-visible");
    return;
  }
  const body = {
    name: name,
    tool_pattern: pattern,
    action: document.getElementById("pol-action").value,
    priority: parseInt(document.getElementById("pol-priority").value, 10) || 0,
  };
  if (policyId) body.enabled = document.getElementById("pol-enabled").checked;
  errEl.classList.remove("is-visible");
  window.TurnstoneHatch.setBusy(shelf, true);
  authFetch(
    policyId ? "/v1/api/admin/policies/" + policyId : "/v1/api/admin/policies",
    {
      method: policyId ? "PUT" : "POST",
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
      hideCreatePolicyModal();
      showToast(policyId ? "Policy updated" : "Policy created");
      loadGovPolicies();
    })
    .catch(function (e) {
      window.TurnstoneHatch.setBusy(shelf, false);
      errEl.textContent = e.message;
      errEl.classList.add("is-visible");
    });
}

// ---------------------------------------------------------------------------
// Usage
// ---------------------------------------------------------------------------

function loadGovUsage() {
  const now = new Date();
  let since;
  if (_govUsageRange === "24h") since = new Date(now - 24 * 60 * 60 * 1000);
  else if (_govUsageRange === "30d")
    since = new Date(now - 30 * 24 * 60 * 60 * 1000);
  else since = new Date(now - 7 * 24 * 60 * 60 * 1000);
  const sinceStr = since.toISOString().slice(0, 19);

  // A single request returns both the window-total `summary` (one SUM
  // row, computed independent of group_by) and the grouped `breakdown`
  // rows — the readout cards read the former, the bar chart the latter.
  const url =
    "/v1/api/admin/usage?since=" +
    encodeURIComponent(sinceStr) +
    "&group_by=" +
    _govUsageGroupBy;

  authFetch(url)
    .then(function (r) {
      return r.json();
    })
    .then(function (data) {
      _renderGovUsage(data);
    })
    .catch(function () {
      setSafeHtml(
        document.getElementById("admin-usage-content"),
        '<div class="dashboard-empty">Failed to load usage data</div>',
      );
    });
}

function _renderGovUsage(data) {
  const container = document.getElementById("admin-usage-content");
  // Cards show the window total (the SUM row), NOT breakdown[0] — the
  // latter is the oldest bucket and silently understated every headline.
  const s = (data.summary && data.summary[0]) || {};
  const prompt = s.prompt_tokens || 0;
  const completion = s.completion_tokens || 0;
  const total = prompt + completion;
  const tools = s.tool_calls_count || 0;
  const cacheWrite = s.cache_creation_tokens || 0;
  const cacheRead = s.cache_read_tokens || 0;

  const cacheZero = cacheWrite === 0 && cacheRead === 0;
  const cacheCls =
    "usage-readout usage-readout-secondary" +
    (cacheZero ? " usage-readout-zero" : "");

  let html =
    '<div class="usage-summary">' +
    '<div class="usage-readout"><span class="usage-readout-value">' +
    formatTokens(total) +
    '</span><span class="usage-readout-label">total tokens</span></div>' +
    '<div class="usage-readout"><span class="usage-readout-value">' +
    formatTokens(prompt) +
    '</span><span class="usage-readout-label">prompt</span></div>' +
    '<div class="usage-readout"><span class="usage-readout-value">' +
    formatTokens(completion) +
    '</span><span class="usage-readout-label">completion</span></div>' +
    '<div class="usage-readout"><span class="usage-readout-value">' +
    formatCount(tools) +
    '</span><span class="usage-readout-label">tool calls</span></div>' +
    '<div class="usage-summary-divider"></div>' +
    '<div class="' +
    cacheCls +
    '"><span class="usage-readout-value">' +
    formatTokens(cacheWrite) +
    '</span><span class="usage-readout-label">cache write</span></div>' +
    '<div class="' +
    cacheCls +
    '"><span class="usage-readout-value">' +
    formatTokens(cacheRead) +
    '</span><span class="usage-readout-label">cache read</span></div>' +
    "</div>";

  // Bar chart breakdown
  const items = data.breakdown || [];
  if (items.length) {
    let maxVal = 0;
    for (let i = 0; i < items.length; i++) {
      const v =
        (items[i].prompt_tokens || 0) + (items[i].completion_tokens || 0);
      if (v > maxVal) maxVal = v;
    }
    html += '<div class="usage-chart">';
    for (let j = 0; j < items.length; j++) {
      const item = items[j];
      const val = (item.prompt_tokens || 0) + (item.completion_tokens || 0);
      const pct = maxVal > 0 ? Math.round((val / maxVal) * 100) : 0;
      const label = item.key || "\u2014";
      html +=
        '<div class="usage-bar-row">' +
        '<span class="usage-bar-label">' +
        escapeHtml(label) +
        "</span>" +
        '<div class="usage-bar-track"><div class="usage-bar-fill" style="width:' +
        pct +
        '%"></div></div>' +
        '<span class="usage-bar-value">' +
        formatTokens(val) +
        "</span>" +
        "</div>";
    }
    html += "</div>";
  } else {
    html += '<div class="dashboard-empty">No usage data for this period</div>';
  }

  setSafeHtml(container, html);
}

function setUsageRange(range) {
  _govUsageRange = range;
  // Update button states
  const btns = document.querySelectorAll(".usage-range-btn");
  for (let i = 0; i < btns.length; i++) {
    btns[i].classList.toggle(
      "active",
      btns[i].getAttribute("data-range") === range,
    );
    btns[i].setAttribute(
      "aria-pressed",
      btns[i].classList.contains("active") ? "true" : "false",
    );
  }
  loadGovUsage();
}

function setUsageGroupBy(groupBy) {
  _govUsageGroupBy = groupBy;
  const btns = document.querySelectorAll(".usage-group-btn");
  for (let i = 0; i < btns.length; i++) {
    btns[i].classList.toggle(
      "active",
      btns[i].getAttribute("data-group") === groupBy,
    );
    btns[i].setAttribute(
      "aria-pressed",
      btns[i].classList.contains("active") ? "true" : "false",
    );
  }
  loadGovUsage();
}

// ---------------------------------------------------------------------------
// Audit
// ---------------------------------------------------------------------------

function loadGovAudit(append) {
  if (!append) {
    _govAuditOffset = 0;
    _govAuditEvents = [];
  }
  let url = "/v1/api/admin/audit?limit=50&offset=" + _govAuditOffset;
  const actionFilter = document.getElementById("audit-action-filter");
  const userFilter = document.getElementById("audit-user-filter");
  if (actionFilter && actionFilter.value)
    url += "&action=" + encodeURIComponent(actionFilter.value);
  if (userFilter && userFilter.value)
    url += "&user_id=" + encodeURIComponent(userFilter.value);

  authFetch(url)
    .then(function (r) {
      if (!r.ok) throw new Error("Failed");
      return r.json();
    })
    .then(function (data) {
      _govAuditTotal = data.total || 0;
      const events = data.events || [];
      _govAuditEvents = _govAuditEvents.concat(events);
      _renderGovAudit(_govAuditEvents, _govAuditTotal);
    })
    .catch(function () {
      setSafeHtml(
        document.getElementById("admin-audit-table"),
        '<div class="dashboard-empty">Failed to load audit events</div>',
      );
    });
}

function _relativeTime(isoStr) {
  const now = Date.now();
  const then = new Date(isoStr + "Z").getTime();
  const diff = Math.max(0, Math.floor((now - then) / 1000));
  if (diff < 60) return diff + "s ago";
  if (diff < 3600) return Math.floor(diff / 60) + "m ago";
  if (diff < 86400) return Math.floor(diff / 3600) + "h ago";
  return Math.floor(diff / 86400) + "d ago";
}

function _renderGovAudit(events, total) {
  const el = document.getElementById("admin-audit-table");
  if (!events.length) {
    setSafeHtml(el, '<div class="dashboard-empty">No audit events</div>');
    return;
  }
  let html = "";
  for (let i = 0; i < events.length; i++) {
    const ev = events[i];
    let detail = "";
    try {
      const d = JSON.parse(ev.detail || "{}");
      const keys = Object.keys(d);
      if (keys.length) {
        const parts = [];
        for (let k = 0; k < Math.min(keys.length, 3); k++) {
          parts.push(keys[k] + "=" + String(d[keys[k]]).slice(0, 30));
        }
        detail = parts.join(", ");
      }
    } catch (e) {
      detail = ev.detail;
    }

    let actionCls = "audit-badge";
    if (ev.action.indexOf("delete") >= 0 || ev.action.indexOf("revoke") >= 0)
      actionCls += " audit-danger";
    else if (
      ev.action.indexOf("create") >= 0 ||
      ev.action.indexOf("assign") >= 0
    )
      actionCls += " audit-success";

    html +=
      '<div class="admin-row" role="listitem">' +
      '<span class="admin-col admin-col-atime" title="' +
      escapeHtml(ev.timestamp) +
      '">' +
      _relativeTime(ev.timestamp) +
      "</span>" +
      '<span class="admin-col admin-col-auser">' +
      escapeHtml(
        ev.username || (ev.user_id ? ev.user_id.slice(0, 8) : "\u2014"),
      ) +
      "</span>" +
      '<span class="admin-col admin-col-aaction"><span class="' +
      actionCls +
      '">' +
      escapeHtml(ev.action) +
      "</span></span>" +
      '<span class="admin-col admin-col-aresource">' +
      escapeHtml(
        ev.resource_type
          ? ev.resource_type + "/" + (ev.resource_id || "").slice(0, 8)
          : "\u2014",
      ) +
      "</span>" +
      '<span class="admin-col admin-col-adetail" title="' +
      escapeHtml(ev.detail) +
      '">' +
      escapeHtml(detail || "\u2014") +
      "</span>" +
      "</div>";
  }
  // Pagination
  if (events.length < total) {
    html +=
      '<div class="pagination"><button class="audit-load-more">Load more (' +
      events.length +
      " of " +
      total +
      ")</button></div>";
  }
  setSafeHtml(el, html);

  const loadMoreBtn = el.querySelector(".audit-load-more");
  if (loadMoreBtn) loadMoreBtn.addEventListener("click", loadMoreAudit);
}

function loadMoreAudit() {
  _govAuditOffset = _govAuditEvents.length;
  loadGovAudit(true);
}

// Populate audit user filter from admin users list
function _populateAuditUserFilter() {
  // Same bug as the token picker had: this read _adminUsers, which only the
  // Users tab filled, so opening Audit first offered "All users" and nothing
  // to narrow by.
  _fillUserSelect("audit-user-filter", "All users");
}

// ---------------------------------------------------------------------------
// Memories tab
// ---------------------------------------------------------------------------

let _adminMemories = [];
let _memSearchTimer = null;
let _memSearchBound = false;

function loadAdminMemories() {
  clearTimeout(_memSearchTimer);
  // Bind search debounce on first load
  if (!_memSearchBound) {
    const searchEl = document.getElementById("mem-search");
    if (searchEl) {
      searchEl.addEventListener("input", function () {
        clearTimeout(_memSearchTimer);
        _memSearchTimer = setTimeout(loadAdminMemories, 300);
      });
    }
    _memSearchBound = true;
  }

  const memType = document.getElementById("mem-filter-type").value;
  const scope = document.getElementById("mem-filter-scope").value;
  const query = (document.getElementById("mem-search").value || "").trim();

  let url;
  if (query) {
    url =
      "/v1/api/admin/memories/search?q=" +
      encodeURIComponent(query) +
      (memType ? "&type=" + encodeURIComponent(memType) : "") +
      (scope ? "&scope=" + encodeURIComponent(scope) : "");
  } else {
    url =
      "/v1/api/admin/memories?limit=200" +
      (memType ? "&type=" + encodeURIComponent(memType) : "") +
      (scope ? "&scope=" + encodeURIComponent(scope) : "");
  }

  authFetch(url)
    .then(function (r) {
      if (!r.ok) throw new Error("Failed to load memories");
      return r.json();
    })
    .then(function (data) {
      _adminMemories = data.memories || [];
      _renderAdminMemories(_adminMemories, data.total || _adminMemories.length);
    })
    .catch(function () {
      setSafeHtml(
        document.getElementById("admin-memories-table"),
        '<div class="dashboard-empty">Failed to load memories</div>',
      );
    });
}

function _renderAdminMemories(items, total) {
  const el = document.getElementById("admin-memories-table");
  if (!items.length) {
    setSafeHtml(el, '<div class="dashboard-empty">No memories found</div>');
    return;
  }

  let html = "";
  for (let i = 0; i < items.length; i++) {
    const m = items[i];

    // Type badge
    const typeCls = "scope-badge mem-type-" + escapeHtml(m.type);
    const typeBadge =
      '<span class="' + typeCls + '">' + escapeHtml(m.type) + "</span>";

    // Scope: a short colored pill (the scope) + the resolved human target —
    // project / workstream / user NAME (server-supplied scope_label), not the
    // raw hex id — which truncates so it can't collide with the preview column.
    const scopeCls = "scope-badge mem-scope-" + escapeHtml(m.scope);
    let scopeBadge =
      '<span class="' + scopeCls + '">' + escapeHtml(m.scope) + "</span>";
    const scopeTarget = m.scope_label || m.scope_id || "";
    if (scopeTarget) {
      scopeBadge +=
        '<span class="mem-scope-target" title="' +
        escapeHtml(scopeTarget) +
        '">' +
        escapeHtml(scopeTarget) +
        "</span>";
    }

    // Description (truncated)
    let desc = m.description || "";
    if (desc.length > 60) desc = desc.substring(0, 57) + "…";

    html +=
      '<div class="admin-row" role="listitem">' +
      '<span class="admin-col admin-col-mname">' +
      escapeHtml(m.name) +
      "</span>" +
      '<span class="admin-col admin-col-mtype">' +
      typeBadge +
      "</span>" +
      '<span class="admin-col admin-col-mscope">' +
      scopeBadge +
      "</span>" +
      '<span class="admin-col admin-col-mdesc">' +
      escapeHtml(desc) +
      "</span>" +
      '<span class="admin-col admin-col-mupdated">' +
      _relativeTime(m.updated) +
      "</span>" +
      '<span class="admin-col admin-col-actions">' +
      _kebabMenu([
        { label: "view", attrs: { "data-view-memory": m.memory_id } },
        {
          label: "delete",
          kind: "danger",
          attrs: {
            "data-delete-memory": m.memory_id,
            "data-delete-name": m.name,
          },
        },
      ]) +
      "</span>" +
      "</div>";
  }

  setSafeHtml(el, html);

  // Bind view buttons
  const viewBtns = el.querySelectorAll("[data-view-memory]");
  for (let v = 0; v < viewBtns.length; v++) {
    viewBtns[v].addEventListener("click", function () {
      showMemoryDetailModal(this.getAttribute("data-view-memory"));
    });
  }

  // Bind delete buttons
  const delBtns = el.querySelectorAll("[data-delete-memory]");
  for (let d = 0; d < delBtns.length; d++) {
    delBtns[d].addEventListener("click", function () {
      const mid = this.getAttribute("data-delete-memory");
      const mname = this.getAttribute("data-delete-name");
      deleteAdminMemory(mid, mname);
    });
  }
}

function showMemoryDetailModal(memoryId) {
  const shelf = document.getElementById("memory-detail-shelf");
  setSafeHtml(
    document.getElementById("memory-detail-body"),
    '<div class="dashboard-empty">Loading…</div>',
  );

  // Disable delete button and clear stale handler while loading
  const delBtn = document.getElementById("mem-detail-delete");
  delBtn.disabled = true;
  delBtn.onclick = null;

  window.TurnstoneHatch.openShelf(shelf);
  // Focus the close button for keyboard accessibility
  const closeBtn = shelf.querySelector(".sh-x");
  if (closeBtn) closeBtn.focus();

  authFetch("/v1/api/admin/memories/" + encodeURIComponent(memoryId))
    .then(function (r) {
      if (!r.ok) throw new Error("Not found");
      return r.json();
    })
    .then(function (m) {
      let scopeLabel = m.scope;
      if (m.scope_id) scopeLabel += ":" + m.scope_id;

      const html =
        '<div class="mem-detail-grid">' +
        '<div class="mem-detail-field"><span class="mem-detail-label">Name</span>' +
        escapeHtml(m.name) +
        "</div>" +
        '<div class="mem-detail-field"><span class="mem-detail-label">Type</span>' +
        '<span class="scope-badge mem-type-' +
        escapeHtml(m.type) +
        '">' +
        escapeHtml(m.type) +
        "</span></div>" +
        '<div class="mem-detail-field"><span class="mem-detail-label">Scope</span>' +
        '<span class="scope-badge mem-scope-' +
        escapeHtml(m.scope) +
        '">' +
        escapeHtml(scopeLabel) +
        "</span></div>" +
        '<div class="mem-detail-field"><span class="mem-detail-label">Created</span>' +
        _relativeTime(m.created) +
        "</div>" +
        '<div class="mem-detail-field"><span class="mem-detail-label">Updated</span>' +
        _relativeTime(m.updated) +
        "</div>" +
        '<div class="mem-detail-field"><span class="mem-detail-label">Accessed</span>' +
        (m.access_count || 0) +
        " times</div>" +
        "</div>" +
        '<div class="mem-detail-label" style="margin-top:12px">Description</div>' +
        '<div class="mem-detail-desc">' +
        escapeHtml(m.description || "(none)") +
        "</div>" +
        '<div class="mem-detail-label" style="margin-top:12px">Content</div>' +
        '<pre class="memory-content-block">' +
        escapeHtml(m.content) +
        "</pre>";

      setSafeHtml(document.getElementById("memory-detail-body"), html);

      // Wire delete button now that data is loaded
      delBtn.disabled = false;
      delBtn.onclick = function () {
        deleteAdminMemory(m.memory_id, m.name);
      };
    })
    .catch(function () {
      setSafeHtml(
        document.getElementById("memory-detail-body"),
        '<div class="dashboard-empty">Failed to load memory</div>',
      );
    });
}

function hideMemoryDetailModal() {
  window.TurnstoneHatch.closeShelf(
    document.getElementById("memory-detail-shelf"),
  );
}

function deleteAdminMemory(memoryId, memoryName) {
  if (!confirm("Delete memory '" + memoryName + "'?")) return;

  authFetch("/v1/api/admin/memories/" + encodeURIComponent(memoryId), {
    method: "DELETE",
  })
    .then(function (r) {
      if (!r.ok)
        return r.json().then(function (d) {
          throw new Error(d.error || "Failed");
        });
      return r.json();
    })
    .then(function () {
      showToast("Memory deleted");
      // Close detail shelf if open
      if (document.getElementById("memory-detail-shelf").open) {
        hideMemoryDetailModal();
      }
      loadAdminMemories();
    })
    .catch(function (e) {
      showToast("Error: " + e.message);
    });
}

// ---------------------------------------------------------------------------
// Prompt Policies (system message composition)
// ---------------------------------------------------------------------------

let _promptPolicies = [];

function loadPromptPolicies() {
  authFetch("/v1/api/admin/prompt-policies")
    .then(function (r) {
      if (!r.ok) throw new Error("Failed");
      return r.json();
    })
    .then(function (data) {
      _promptPolicies = data.policies || [];
      _renderPromptPolicies(_promptPolicies);
    })
    .catch(function () {
      const el = document.getElementById("admin-prompt-policies-table");
      el.textContent = "";
      const empty = document.createElement("div");
      empty.className = "dashboard-empty";
      empty.textContent = "Failed to load prompts";
      el.appendChild(empty);
    });
}

function _renderPromptPolicies(items) {
  const el = document.getElementById("admin-prompt-policies-table");
  el.textContent = "";
  if (!items.length) {
    const empty = document.createElement("div");
    empty.className = "dashboard-empty";
    empty.textContent = "No prompts defined";
    el.appendChild(empty);
    return;
  }
  for (let i = 0; i < items.length; i++) {
    const p = items[i];
    const row = document.createElement("div");
    row.className = "admin-row";
    row.setAttribute("role", "listitem");

    const colName = document.createElement("span");
    colName.className = "admin-col admin-col-pname";
    colName.textContent = p.name;
    row.appendChild(colName);

    const colGate = document.createElement("span");
    colGate.className = "admin-col admin-col-ppattern";
    if (p.tool_gate) {
      const code = document.createElement("code");
      code.textContent = p.tool_gate;
      colGate.appendChild(code);
    } else {
      const em = document.createElement("em");
      em.textContent = "unconditional";
      colGate.appendChild(em);
    }
    row.appendChild(colGate);

    const colPri = document.createElement("span");
    colPri.className = "admin-col admin-col-ppriority";
    colPri.textContent = String(p.priority);
    row.appendChild(colPri);

    const colStatus = document.createElement("span");
    colStatus.className = "admin-col admin-col-pstatus";
    const dot = document.createElement("span");
    dot.className = p.enabled ? "watch-active" : "watch-completed";
    dot.title = p.enabled ? "Enabled" : "Disabled";
    dot.textContent = p.enabled ? "\u25CF active" : "\u25CB disabled";
    colStatus.appendChild(dot);
    row.appendChild(colStatus);

    const colActions = document.createElement("span");
    colActions.className = "admin-col admin-col-actions";
    const ppKebab = _kebabMenuEl([
      {
        label: "edit",
        attrs: {
          "data-edit-ppolicy": p.policy_id,
          "aria-label": "Edit prompt " + p.name,
        },
      },
      {
        label: "delete",
        kind: "danger",
        attrs: {
          "data-delete-ppolicy": p.policy_id,
          "data-ppolicy-name": p.name,
          "aria-label": "Delete prompt " + p.name,
        },
      },
    ]);
    if (ppKebab) colActions.appendChild(ppKebab);
    row.appendChild(colActions);

    el.appendChild(row);
  }
  el.querySelectorAll("[data-edit-ppolicy]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      showEditPromptPolicyModal(this.getAttribute("data-edit-ppolicy"));
    });
  });
  el.querySelectorAll("[data-delete-ppolicy]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      const pid = this.getAttribute("data-delete-ppolicy");
      const pname = this.getAttribute("data-ppolicy-name");
      showConfirmModal(
        "Delete Prompt",
        'Delete prompt "' + pname + '"?',
        "Delete",
        function () {
          authFetch("/v1/api/admin/prompt-policies/" + pid, {
            method: "DELETE",
          })
            .then(function (r) {
              if (!r.ok) throw new Error();
              return r.json();
            })
            .then(function () {
              showToast("Prompt deleted");
              loadPromptPolicies();
            })
            .catch(function () {
              showToast("Failed to delete prompt");
            });
        },
      );
    });
  });
}

// --- Prompt-policy shelf (create + edit) ---
// One pane-scoped shelf; a hidden ppolicy-id decides POST vs PUT and the
// Enabled toggle is edit-only.

let _ppolicyWired = false;

function _ppolicyWire() {
  if (_ppolicyWired) return;
  _ppolicyWired = true;
  document
    .getElementById("ppolicy-submit")
    .addEventListener("click", _submitPromptPolicyShelf);
}

function showCreatePromptPolicyModal() {
  _ppolicyWire();
  const shelf = document.getElementById("ppolicy-shelf");
  document.getElementById("ppolicy-shelf-error").classList.remove("is-visible");
  document.getElementById("ppolicy-id").value = "";
  document.getElementById("ppolicy-name").value = "";
  document.getElementById("ppolicy-gate").value = "";
  document.getElementById("ppolicy-content").value = "";
  document.getElementById("ppolicy-priority").value = "0";
  document.getElementById("ppolicy-enabled").checked = true;
  document.getElementById("ppolicy-enabled-row").hidden = true;
  shelf.setAttribute("data-kind", "create");
  document.getElementById("ppolicy-shelf-title").textContent =
    "New prompt policy";
  document.getElementById("ppolicy-shelf-tag").textContent = "PPO-NEW";
  document.getElementById("ppolicy-submit").textContent = "Create";
  window.TurnstoneHatch.openShelf(shelf);
  document.getElementById("ppolicy-name").focus();
}

function hideCreatePromptPolicyModal() {
  window.TurnstoneHatch.closeShelf(document.getElementById("ppolicy-shelf"));
}

function showEditPromptPolicyModal(policyId) {
  _ppolicyWire();
  let p = null;
  for (let i = 0; i < _promptPolicies.length; i++) {
    if (_promptPolicies[i].policy_id === policyId) {
      p = _promptPolicies[i];
      break;
    }
  }
  if (!p) return;
  const shelf = document.getElementById("ppolicy-shelf");
  document.getElementById("ppolicy-shelf-error").classList.remove("is-visible");
  document.getElementById("ppolicy-id").value = p.policy_id;
  document.getElementById("ppolicy-name").value = p.name;
  document.getElementById("ppolicy-gate").value = p.tool_gate || "";
  document.getElementById("ppolicy-content").value = p.content || "";
  document.getElementById("ppolicy-priority").value = p.priority || 0;
  document.getElementById("ppolicy-enabled").checked = p.enabled;
  document.getElementById("ppolicy-enabled-row").hidden = false;
  shelf.setAttribute("data-kind", "edit");
  document.getElementById("ppolicy-shelf-title").textContent =
    "Edit prompt — " + p.name;
  document.getElementById("ppolicy-shelf-tag").textContent = "PPO-EDIT";
  document.getElementById("ppolicy-submit").textContent = "Save";
  window.TurnstoneHatch.openShelf(shelf);
  document.getElementById("ppolicy-name").focus();
}

function hideEditPromptPolicyModal() {
  hideCreatePromptPolicyModal();
}

function _submitPromptPolicyShelf() {
  const shelf = document.getElementById("ppolicy-shelf");
  const errEl = document.getElementById("ppolicy-shelf-error");
  const policyId = document.getElementById("ppolicy-id").value;
  const name = document.getElementById("ppolicy-name").value.trim();
  const content = document.getElementById("ppolicy-content").value.trim();
  if (!name || !content) {
    errEl.textContent = "Name and content are required";
    errEl.classList.add("is-visible");
    return;
  }
  const body = {
    name: name,
    content: content,
    tool_gate: document.getElementById("ppolicy-gate").value.trim(),
    priority:
      parseInt(document.getElementById("ppolicy-priority").value, 10) || 0,
    enabled: policyId
      ? document.getElementById("ppolicy-enabled").checked
      : true,
  };
  errEl.classList.remove("is-visible");
  window.TurnstoneHatch.setBusy(shelf, true);
  authFetch(
    policyId
      ? "/v1/api/admin/prompt-policies/" + policyId
      : "/v1/api/admin/prompt-policies",
    {
      method: policyId ? "PUT" : "POST",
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
      hideCreatePromptPolicyModal();
      showToast(policyId ? "Prompt updated" : "Prompt created");
      loadPromptPolicies();
    })
    .catch(function (e) {
      window.TurnstoneHatch.setBusy(shelf, false);
      errEl.textContent = e.message;
      errEl.classList.add("is-visible");
    });
}

// ---------------------------------------------------------------------------
// Judge tab — settings, heuristic rules, output guard patterns
// ---------------------------------------------------------------------------

let _judgeSettings = [];
let _judgeHeuristicRules = [];
let _judgeOGPatterns = [];
let _judgeModelDefs = [];

// -- Sub-section switcher ---------------------------------------------------

function switchJudgeSection(section) {
  const sections = document.querySelectorAll(".judge-section");
  for (let i = 0; i < sections.length; i++) sections[i].style.display = "none";
  const switcher = document.querySelector(
    "#admin-judge .admin-subtab-switcher",
  );
  const btns = switcher ? switcher.querySelectorAll(".admin-subtab-btn") : [];
  for (let i = 0; i < btns.length; i++) {
    const isActive = btns[i].getAttribute("data-section") === section;
    btns[i].classList.toggle("active", isActive);
    btns[i].setAttribute("aria-selected", isActive ? "true" : "false");
    btns[i].setAttribute("tabindex", isActive ? "0" : "-1");
  }
  const target = document.getElementById(section + "-section");
  if (target) target.style.display = "";
}

// Arrow key navigation for judge sub-section tabs
(function () {
  const switcher = document.querySelector(
    "#admin-judge .admin-subtab-switcher",
  );
  if (!switcher) return;
  switcher.addEventListener("keydown", function (e) {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    const btns = switcher.querySelectorAll(".admin-subtab-btn");
    const secs = [];
    for (let i = 0; i < btns.length; i++)
      secs.push(btns[i].getAttribute("data-section"));
    const current = switcher.querySelector(".admin-subtab-btn.active");
    let idx = secs.indexOf(current ? current.getAttribute("data-section") : "");
    if (e.key === "ArrowRight") idx = (idx + 1) % secs.length;
    else idx = (idx - 1 + secs.length) % secs.length;
    e.preventDefault();
    switchJudgeSection(secs[idx]);
    btns[idx].focus();
  });
})();

// -- Load all judge data ----------------------------------------------------

function loadJudgeTab() {
  loadJudgeHeuristicRules();
  loadJudgeOGPatterns();
  // Load model definitions before settings (settings render needs the model list)
  authFetch("/v1/api/admin/model-definitions")
    .then(function (r) {
      if (!r.ok) throw new Error("Failed");
      return r.json();
    })
    .then(function (d) {
      _judgeModelDefs = d.models || [];
    })
    .catch(function () {
      _judgeModelDefs = [];
    })
    .finally(function () {
      loadJudgeSettings();
    });
}

// -- Settings section -------------------------------------------------------

function loadJudgeSettings() {
  authFetch("/v1/api/admin/judge/settings")
    .then(function (r) {
      if (!r.ok) throw new Error("Failed");
      return r.json();
    })
    .then(function (d) {
      _judgeSettings = d.settings || [];
      renderJudgeSettings();
    })
    .catch(function () {
      setSafeHtml(
        document.getElementById("judge-settings-container"),
        '<div class="dashboard-empty">Failed to load settings</div>',
      );
    });
}

function renderJudgeSettings() {
  const c = document.getElementById("judge-settings-container");
  if (!_judgeSettings.length) {
    setSafeHtml(
      c,
      '<div class="dashboard-empty">No judge settings found</div>',
    );
    return;
  }
  let html = "";
  for (let i = 0; i < _judgeSettings.length; i++) {
    const s = _judgeSettings[i];
    // Model-role pickers live in the settings, Models, not here, so the judge
    // model and the output-guard judge model are skipped on this tab.
    if (s.key === "judge.model" || s.key === "judge.output_guard_model")
      continue;
    const shortKey = s.key.replace("judge.", "");
    let inputHtml = "";
    const currentVal = s.value;
    const isDefault = s.source === "default";

    const eKey = escapeHtml(s.key);
    if (s.type === "bool") {
      // Toggle switch — same component used by the admin modals.
      // The delegated change handler (wired after setSafeHtml below)
      // reads ``data-judge-key`` and writes via saveJudgeSetting.  The
      // ``.toggle-label`` is a static "Enabled" because the slider
      // position is the truth — flipping the caption text on save
      // round-tripped through reload, so the slider moved instantly
      // while the caption lagged 50-300ms and looked broken.
      // ``aria-label`` carries the setting name so screen readers get
      // the row context inline.
      inputHtml =
        '<label class="toggle-switch toggle--flush">' +
        '<input type="checkbox" data-judge-key="' +
        eKey +
        '" aria-label="' +
        escapeHtml(shortKey) +
        '" ' +
        (currentVal ? "checked" : "") +
        ">" +
        '<span class="toggle-track" aria-hidden="true"></span>' +
        '<span class="toggle-label">Enabled</span></label>';
    } else if (s.type === "float") {
      // currentVal/min/max are expected to be numeric, but
      // ``admin_list_judge_settings`` can fall back to returning the
      // raw stored string when deserialization fails — escape +
      // stringify defensively so a non-numeric fallback can't break
      // out of the value/min/max attribute boundary.
      inputHtml =
        '<div style="display:flex;gap:8px;align-items:center">' +
        '<input type="number" step="0.01" data-judge-key="' +
        eKey +
        '" value="' +
        escapeHtml(String(currentVal != null ? currentVal : "")) +
        '"' +
        (s.min_value != null
          ? ' min="' + escapeHtml(String(s.min_value)) + '"'
          : "") +
        (s.max_value != null
          ? ' max="' + escapeHtml(String(s.max_value)) + '"'
          : "") +
        ' style="width:100px;padding:4px 8px;background:var(--bg);border:1px solid var(--border-strong);color:var(--fg);border-radius:3px">' +
        '<button class="admin-action-btn" data-judge-save-key="' +
        eKey +
        '">Save</button></div>';
    } else if (s.is_secret) {
      inputHtml =
        '<div style="display:flex;gap:8px;align-items:center">' +
        '<input type="password" data-judge-key="' +
        eKey +
        '" value="' +
        escapeHtml(currentVal || "") +
        '" placeholder="(not set)"' +
        ' style="width:240px;padding:4px 8px;background:var(--bg);border:1px solid var(--border-strong);color:var(--fg);border-radius:3px">' +
        '<button class="admin-action-btn" data-judge-save-key="' +
        eKey +
        '">Save</button></div>';
    } else {
      inputHtml =
        '<div style="display:flex;gap:8px;align-items:center">' +
        '<input type="text" data-judge-key="' +
        eKey +
        '" value="' +
        escapeHtml(currentVal || "") +
        '"' +
        ' style="width:240px;padding:4px 8px;background:var(--bg);border:1px solid var(--border-strong);color:var(--fg);border-radius:3px">' +
        '<button class="admin-action-btn" data-judge-save-key="' +
        eKey +
        '">Save</button></div>';
    }

    const resetBtn = !isDefault
      ? ' <button class="admin-action-btn" style="font-size:11px;padding:2px 6px" data-judge-reset-key="' +
        eKey +
        '">Reset</button>'
      : "";

    // Short description (TLDR) renders inline below the key.  The ? button
    // gates the long-form help paragraph — mirrors the pattern in
    // admin.js:_renderSettingRow so the document-delegated click handler
    // picks it up automatically.
    const helpId = eKey + "-help";
    const helpBtn = s.help
      ? ' <button type="button" class="settings-help-btn"' +
        ' data-help-target="' +
        helpId +
        '" aria-label="Help for ' +
        escapeHtml(shortKey) +
        '" aria-expanded="false" title="More info"></button>'
      : "";
    const descBlock = s.description
      ? '<div style="font-size:11px;color:var(--fg-dim);margin-bottom:5px">' +
        escapeHtml(s.description) +
        "</div>"
      : "";
    const helpPopover = s.help
      ? '<div id="' +
        helpId +
        '" class="settings-help-popover" style="display:none;margin-bottom:5px">' +
        '<span class="settings-help-text">' +
        escapeHtml(s.help) +
        "</span></div>"
      : "";

    html +=
      '<div style="margin-bottom:12px;padding-bottom:10px;border-bottom:1px solid var(--border-strong)">' +
      '<div style="display:flex;align-items:center;gap:8px;margin-bottom:4px">' +
      '<code style="font-size:12px;font-weight:600;color:var(--fg)">' +
      shortKey +
      "</code>" +
      helpBtn +
      (isDefault
        ? '<span style="font-size:11px;color:var(--fg-dim)">default</span>'
        : '<span style="font-size:11px;color:var(--green)">customized</span>') +
      resetBtn +
      "</div>" +
      descBlock +
      helpPopover +
      inputHtml +
      "</div>";
  }
  setSafeHtml(c, html);

  // Wire delegated handlers via data-* attributes — keys flow through
  // setAttribute (escapeHtml'd in the HTML builder) and are read back
  // via getAttribute, avoiding the prior ``onclick="..._('KEY')"``
  // pattern that embedded a JS-string inside an HTML-attribute and
  // would break out if a key ever contained an apostrophe.  Bool
  // checkboxes auto-save on change; text/number/password inputs are
  // paired with an explicit Save button (no per-keystroke save).
  const inputs = c.querySelectorAll("[data-judge-key]");
  for (let ii = 0; ii < inputs.length; ii++) {
    const inp = inputs[ii];
    if (inp.type === "checkbox") {
      inp.addEventListener("change", function () {
        saveJudgeSetting(this.getAttribute("data-judge-key"), this.checked);
      });
    }
    // text/number/password: no auto-save listener — the adjacent Save
    // button (data-judge-save-key) is the commit gesture.
  }
  const saveBtns = c.querySelectorAll("[data-judge-save-key]");
  for (let sb = 0; sb < saveBtns.length; sb++) {
    saveBtns[sb].addEventListener("click", function () {
      saveJudgeSettingFromInput(this.getAttribute("data-judge-save-key"));
    });
  }
  const resetBtns = c.querySelectorAll("[data-judge-reset-key]");
  for (let rb = 0; rb < resetBtns.length; rb++) {
    resetBtns[rb].addEventListener("click", function () {
      resetJudgeSetting(this.getAttribute("data-judge-reset-key"));
    });
  }
}

function saveJudgeSetting(key, value) {
  authFetch("/v1/api/admin/judge/settings/" + encodeURIComponent(key), {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ value: value }),
  })
    .then(function (r) {
      if (!r.ok)
        return r.json().then(function (d) {
          throw new Error(d.error || "Failed");
        });
      return r.json();
    })
    .then(function () {
      showToast("Setting saved");
      loadJudgeSettings();
    })
    .catch(function (e) {
      showToast("Error: " + e.message);
    });
}

function saveJudgeSettingFromInput(key) {
  // ``cssEscape`` (shared/utils.js) defends against keys that contain
  // CSS attribute-selector metacharacters (``"``, ``\``).  Keys today
  // come from a static server-side registry without those chars, but
  // the helper is cheap and makes the selector future-proof.
  const input = document.querySelector(
    '[data-judge-key="' + cssEscape(key) + '"]',
  );
  if (!input) return;
  saveJudgeSetting(key, input.value);
}

function resetJudgeSetting(key) {
  authFetch("/v1/api/admin/judge/settings/" + encodeURIComponent(key), {
    method: "DELETE",
  })
    .then(function (r) {
      if (!r.ok)
        return r.json().then(function (d) {
          throw new Error(d.error || "Failed");
        });
      return r.json();
    })
    .then(function () {
      showToast("Reset to default");
      loadJudgeSettings();
    })
    .catch(function (e) {
      showToast("Error: " + e.message);
    });
}

// -- Heuristic Rules section ------------------------------------------------

function loadJudgeHeuristicRules() {
  authFetch("/v1/api/admin/judge/heuristic-rules")
    .then(function (r) {
      if (!r.ok) throw new Error("Failed");
      return r.json();
    })
    .then(function (d) {
      _judgeHeuristicRules = d.rules || [];
      renderHeuristicRules();
    })
    .catch(function () {
      setSafeHtml(
        document.getElementById("judge-heuristic-table-container"),
        '<div class="dashboard-empty">Failed to load rules</div>',
      );
    });
}

function renderHeuristicRules() {
  const c = document.getElementById("judge-heuristic-table-container");
  if (!_judgeHeuristicRules.length) {
    setSafeHtml(c, '<div class="dashboard-empty">No rules found</div>');
    return;
  }
  let html = "";
  for (let i = 0; i < _judgeHeuristicRules.length; i++) {
    const r = _judgeHeuristicRules[i];
    const sourceBadge =
      r.source === "builtin"
        ? '<span class="scope-badge">built-in</span>'
        : r.source === "builtin-overridden"
          ? '<span class="scope-badge scope-channel">modified</span>'
          : r.source === "builtin-disabled"
            ? '<span class="scope-badge">built-in</span>'
            : '<span class="scope-badge scope-write">custom</span>';
    const statusBadge = r.enabled
      ? '<span class="scope-badge scope-scan-safe">active</span>'
      : '<span class="scope-badge scope-deny">disabled</span>';
    // Enable/Disable toggle, shared by the two DB-backed branches.  The
    // data-enabled attr carries the NEXT state (!r.enabled).
    const toggleHrItem = {
      label: r.enabled ? "Disable" : "Enable",
      attrs: {
        "data-toggle-hr": r.rule_id,
        "data-enabled": !r.enabled,
        "aria-label": (r.enabled ? "Disable " : "Enable ") + r.name,
      },
    };
    let actionItems;
    if (!r.rule_id) {
      // Pure built-in: Disable + Edit
      actionItems = [
        {
          label: "Disable",
          attrs: {
            "data-disable-builtin-hr": r.name,
            "aria-label": "Disable " + r.name,
          },
        },
        {
          label: "Edit",
          attrs: {
            "data-edit-hr-builtin": r.name,
            "aria-label": "Edit " + r.name,
          },
        },
      ];
    } else if (r.builtin) {
      // Overridden or disabled built-in: Enable/Disable + Edit + Reset
      actionItems = [
        toggleHrItem,
        {
          label: "Edit",
          attrs: { "data-edit-hr": r.rule_id, "aria-label": "Edit " + r.name },
        },
        {
          label: "Reset",
          kind: "caution",
          attrs: {
            "data-reset-hr": r.rule_id,
            "aria-label": "Reset " + r.name,
          },
        },
      ];
    } else {
      // Custom rule: Enable/Disable + Edit + Delete
      actionItems = [
        toggleHrItem,
        {
          label: "Edit",
          attrs: { "data-edit-hr": r.rule_id, "aria-label": "Edit " + r.name },
        },
        {
          label: "Delete",
          kind: "danger",
          attrs: {
            "data-delete-hr": r.rule_id,
            "aria-label": "Delete " + r.name,
          },
        },
      ];
    }
    const actions = _kebabMenu(actionItems);
    html +=
      '<div class="admin-row" role="listitem">' +
      '<span class="admin-col"><code>' +
      escapeHtml(r.name) +
      "</code></span>" +
      '<span class="admin-col admin-col-htier">' +
      escapeHtml(r.tier || r.risk_level) +
      "</span>" +
      '<span class="admin-col admin-col-hrisk">' +
      escapeHtml(r.risk_level) +
      "</span>" +
      '<span class="admin-col"><code>' +
      escapeHtml(r.tool_pattern) +
      "</code></span>" +
      '<span class="admin-col admin-col-hrec">' +
      escapeHtml(r.recommendation) +
      "</span>" +
      '<span class="admin-col">' +
      sourceBadge +
      "</span>" +
      '<span class="admin-col">' +
      statusBadge +
      "</span>" +
      '<span class="admin-col admin-col-actions">' +
      actions +
      "</span></div>";
  }
  setSafeHtml(c, html);
  // Bind data-attribute event handlers
  c.querySelectorAll("[data-disable-builtin-hr]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      disableBuiltinHeuristicRule(this.getAttribute("data-disable-builtin-hr"));
    });
  });
  c.querySelectorAll("[data-toggle-hr]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      toggleHeuristicRule(
        this.getAttribute("data-toggle-hr"),
        this.getAttribute("data-enabled") === "true",
      );
    });
  });
  c.querySelectorAll("[data-edit-hr-builtin]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      showEditBuiltinHeuristicRuleModal(
        this.getAttribute("data-edit-hr-builtin"),
      );
    });
  });
  c.querySelectorAll("[data-edit-hr]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      showEditHeuristicRuleModal(this.getAttribute("data-edit-hr"));
    });
  });
  c.querySelectorAll("[data-reset-hr]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      resetHeuristicRule(this.getAttribute("data-reset-hr"));
    });
  });
  c.querySelectorAll("[data-delete-hr]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      deleteHeuristicRule(this.getAttribute("data-delete-hr"));
    });
  });
}

function toggleHeuristicRule(ruleId, enabled) {
  authFetch("/v1/api/admin/judge/heuristic-rules/" + ruleId, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ enabled: enabled }),
  })
    .then(function (r) {
      if (!r.ok)
        return r.json().then(function (d) {
          throw new Error(d.error || "Failed");
        });
      return r.json();
    })
    .then(function () {
      showToast(enabled ? "Rule enabled" : "Rule disabled");
      loadJudgeHeuristicRules();
    })
    .catch(function (e) {
      showToast("Error: " + e.message);
    });
}

function deleteHeuristicRule(ruleId) {
  let ruleName = "";
  for (let j = 0; j < _judgeHeuristicRules.length; j++) {
    if (_judgeHeuristicRules[j].rule_id === ruleId) {
      ruleName = _judgeHeuristicRules[j].name;
      break;
    }
  }
  showConfirmModal(
    "Delete Rule",
    'Delete custom rule "' + ruleName + '"? This action cannot be undone.',
    "Delete",
    function () {
      authFetch("/v1/api/admin/judge/heuristic-rules/" + ruleId, {
        method: "DELETE",
      })
        .then(function (r) {
          if (!r.ok)
            return r.json().then(function (d) {
              throw new Error(d.error || "Failed");
            });
          return r.json();
        })
        .then(function () {
          showToast("Rule deleted");
          loadJudgeHeuristicRules();
        })
        .catch(function (e) {
          showToast("Error: " + e.message);
        });
    },
  );
}

// --- Heuristic-rule shelf (create + edit) ---
// One pane-scoped shelf; a hidden hr-id + hr-builtin flag decide PUT (DB row)
// vs override-POST (first edit of a built-in) vs plain POST (new rule). The
// name field is disabled for built-in rows.

let _hrWired = false;

function _hrWire() {
  if (_hrWired) return;
  _hrWired = true;
  document
    .getElementById("hr-submit")
    .addEventListener("click", _submitHRShelf);
}

function showCreateHeuristicRuleModal() {
  _hrWire();
  const shelf = document.getElementById("hr-shelf");
  document.getElementById("hr-shelf-error").classList.remove("is-visible");
  document.getElementById("hr-id").value = "";
  document.getElementById("hr-builtin").value = "";
  document.getElementById("hr-priority").value = "0";
  document.getElementById("hr-name").value = "";
  document.getElementById("hr-name").disabled = false;
  document.getElementById("hr-tier").value = "medium";
  document.getElementById("hr-risk").value = "medium";
  document.getElementById("hr-rec").value = "review";
  document.getElementById("hr-tool").value = "bash";
  document.getElementById("hr-args").value = "";
  document.getElementById("hr-conf").value = "0.8";
  document.getElementById("hr-intent").value = "";
  document.getElementById("hr-reason").value = "";
  shelf.setAttribute("data-kind", "create");
  document.getElementById("hr-shelf-title").textContent = "New heuristic rule";
  document.getElementById("hr-shelf-tag").textContent = "HR-NEW";
  document.getElementById("hr-submit").textContent = "Create";
  window.TurnstoneHatch.openShelf(shelf);
  document.getElementById("hr-name").focus();
}

function hideCreateHRModal() {
  window.TurnstoneHatch.closeShelf(document.getElementById("hr-shelf"));
}

// -- Heuristic Rule: disable / edit / reset ---------------------------------

function disableBuiltinHeuristicRule(name) {
  let rule = null;
  for (let i = 0; i < _judgeHeuristicRules.length; i++) {
    if (_judgeHeuristicRules[i].name === name) {
      rule = _judgeHeuristicRules[i];
      break;
    }
  }
  if (!rule) return;
  const payload = {
    name: rule.name,
    risk_level: rule.risk_level,
    confidence: rule.confidence,
    recommendation: rule.recommendation,
    tool_pattern: rule.tool_pattern,
    arg_patterns: rule.arg_patterns,
    intent_template: rule.intent_template || "",
    reasoning_template: rule.reasoning_template || "",
    tier: rule.tier || rule.risk_level,
    priority: rule.priority || 0,
    builtin: true,
    enabled: false,
  };
  authFetch("/v1/api/admin/judge/heuristic-rules", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  })
    .then(function (r) {
      if (!r.ok)
        return r.json().then(function (d) {
          throw new Error(d.error || "Failed");
        });
      return r.json();
    })
    .then(function () {
      showToast("Built-in rule disabled \u2014 Reset to restore defaults");
      loadJudgeHeuristicRules();
    })
    .catch(function (e) {
      showToast("Error: " + e.message);
    });
}

function resetHeuristicRule(ruleId) {
  let ruleName = "";
  for (let j = 0; j < _judgeHeuristicRules.length; j++) {
    if (_judgeHeuristicRules[j].rule_id === ruleId) {
      ruleName = _judgeHeuristicRules[j].name;
      break;
    }
  }
  showConfirmModal(
    "Reset to Built-in",
    'Reset "' +
      ruleName +
      '" to its built-in defaults? Your customizations will be removed.',
    "Reset",
    function () {
      authFetch("/v1/api/admin/judge/heuristic-rules/" + ruleId, {
        method: "DELETE",
      })
        .then(function (r) {
          if (!r.ok)
            return r.json().then(function (d) {
              throw new Error(d.error || "Failed");
            });
          return r.json();
        })
        .then(function () {
          showToast("Rule reset to built-in defaults");
          loadJudgeHeuristicRules();
        })
        .catch(function (e) {
          showToast("Error: " + e.message);
        });
    },
  );
}

function _showEditHRShelf(rule, isBuiltin) {
  _hrWire();
  const shelf = document.getElementById("hr-shelf");
  document.getElementById("hr-id").value = rule.rule_id || "";
  document.getElementById("hr-builtin").value = isBuiltin ? "true" : "false";
  document.getElementById("hr-priority").value = rule.priority || 0;
  document.getElementById("hr-name").value = rule.name;
  document.getElementById("hr-name").disabled = isBuiltin;
  document.getElementById("hr-tier").value = rule.tier || rule.risk_level;
  document.getElementById("hr-risk").value = rule.risk_level;
  document.getElementById("hr-rec").value = rule.recommendation;
  document.getElementById("hr-tool").value = rule.tool_pattern;
  // arg_patterns comes as JSON string from API
  let args = rule.arg_patterns || "[]";
  if (typeof args === "string") {
    try {
      args = JSON.parse(args);
    } catch (e) {
      args = [];
    }
  }
  document.getElementById("hr-args").value = args.join("\n");
  document.getElementById("hr-conf").value = rule.confidence;
  document.getElementById("hr-intent").value = rule.intent_template || "";
  document.getElementById("hr-reason").value = rule.reasoning_template || "";
  document.getElementById("hr-shelf-error").classList.remove("is-visible");
  shelf.setAttribute("data-kind", "edit");
  document.getElementById("hr-shelf-title").textContent =
    "Edit heuristic rule — " + rule.name;
  document.getElementById("hr-shelf-tag").textContent = "HR-EDIT";
  document.getElementById("hr-submit").textContent = "Save";
  window.TurnstoneHatch.openShelf(shelf);
  document.getElementById("hr-tier").focus();
}

function showEditHeuristicRuleModal(ruleId) {
  let rule = null;
  for (let i = 0; i < _judgeHeuristicRules.length; i++) {
    if (_judgeHeuristicRules[i].rule_id === ruleId) {
      rule = _judgeHeuristicRules[i];
      break;
    }
  }
  if (!rule) return;
  _showEditHRShelf(rule, !!rule.builtin);
}

function showEditBuiltinHeuristicRuleModal(name) {
  let rule = null;
  for (let i = 0; i < _judgeHeuristicRules.length; i++) {
    if (
      _judgeHeuristicRules[i].name === name &&
      !_judgeHeuristicRules[i].rule_id
    ) {
      rule = _judgeHeuristicRules[i];
      break;
    }
  }
  if (!rule) return;
  _showEditHRShelf(rule, true);
}

function hideEditHRModal() {
  hideCreateHRModal();
}

function _submitHRShelf() {
  const shelf = document.getElementById("hr-shelf");
  const errEl = document.getElementById("hr-shelf-error");
  errEl.classList.remove("is-visible");
  const argsText = document.getElementById("hr-args").value.trim();
  const argPatterns = argsText
    ? argsText.split("\n").filter(function (l) {
        return l.trim();
      })
    : [];
  const ruleId = document.getElementById("hr-id").value;
  const isBuiltin = document.getElementById("hr-builtin").value === "true";
  const payload = {
    name: document.getElementById("hr-name").value.trim(),
    tier: document.getElementById("hr-tier").value,
    risk_level: document.getElementById("hr-risk").value,
    recommendation: document.getElementById("hr-rec").value,
    tool_pattern: document.getElementById("hr-tool").value.trim(),
    arg_patterns: argPatterns,
    confidence: parseFloat(document.getElementById("hr-conf").value) || 0.8,
    intent_template: document.getElementById("hr-intent").value.trim(),
    reasoning_template: document.getElementById("hr-reason").value.trim(),
    priority: parseInt(document.getElementById("hr-priority").value, 10) || 0,
  };

  let url, method;
  if (ruleId) {
    // Existing DB row — update in place
    url = "/v1/api/admin/judge/heuristic-rules/" + ruleId;
    method = "PUT";
  } else {
    // New custom rule, or a built-in's first edit — both POST. The built-in
    // case creates an override row (builtin flag), the custom case a plain row.
    url = "/v1/api/admin/judge/heuristic-rules";
    method = "POST";
    payload.enabled = true;
    if (isBuiltin) payload.builtin = true;
  }
  window.TurnstoneHatch.setBusy(shelf, true);
  authFetch(url, {
    method: method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  })
    .then(function (r) {
      if (!r.ok)
        return r.json().then(function (d) {
          throw new Error(d.error || "Failed");
        });
      return r.json();
    })
    .then(function () {
      window.TurnstoneHatch.setBusy(shelf, false);
      hideCreateHRModal();
      showToast(
        ruleId
          ? "Rule updated"
          : isBuiltin
            ? "Rule overridden"
            : "Rule created",
      );
      loadJudgeHeuristicRules();
    })
    .catch(function (e) {
      window.TurnstoneHatch.setBusy(shelf, false);
      errEl.textContent = e.message;
      errEl.classList.add("is-visible");
    });
}

// -- Output Guard Patterns section ------------------------------------------

function loadJudgeOGPatterns() {
  authFetch("/v1/api/admin/judge/output-guard-patterns")
    .then(function (r) {
      if (!r.ok) throw new Error("Failed");
      return r.json();
    })
    .then(function (d) {
      _judgeOGPatterns = d.patterns || [];
      renderOGPatterns();
    })
    .catch(function () {
      setSafeHtml(
        document.getElementById("judge-og-table-container"),
        '<div class="dashboard-empty">Failed to load patterns</div>',
      );
    });
}

function renderOGPatterns() {
  const c = document.getElementById("judge-og-table-container");
  if (!_judgeOGPatterns.length) {
    setSafeHtml(c, '<div class="dashboard-empty">No patterns found</div>');
    return;
  }
  let html = "";
  for (let i = 0; i < _judgeOGPatterns.length; i++) {
    const p = _judgeOGPatterns[i];
    const sourceBadge =
      p.source === "builtin"
        ? '<span class="scope-badge">built-in</span>'
        : p.source === "builtin-overridden"
          ? '<span class="scope-badge scope-channel">modified</span>'
          : p.source === "builtin-disabled"
            ? '<span class="scope-badge">built-in</span>'
            : '<span class="scope-badge scope-write">custom</span>';
    const statusBadge = p.enabled
      ? '<span class="scope-badge scope-scan-safe">active</span>'
      : '<span class="scope-badge scope-deny">disabled</span>';
    // Enable/Disable toggle, shared by the two DB-backed branches.  The
    // data-enabled attr carries the NEXT state (!p.enabled).
    const toggleOgpItem = {
      label: p.enabled ? "Disable" : "Enable",
      attrs: {
        "data-toggle-ogp": p.pattern_id,
        "data-enabled": !p.enabled,
        "aria-label": (p.enabled ? "Disable " : "Enable ") + p.name,
      },
    };
    let actionItems;
    if (!p.pattern_id) {
      // Pure built-in: Disable + Edit
      actionItems = [
        {
          label: "Disable",
          attrs: {
            "data-disable-builtin-ogp": p.name,
            "aria-label": "Disable " + p.name,
          },
        },
        {
          label: "Edit",
          attrs: {
            "data-edit-ogp-builtin": p.name,
            "aria-label": "Edit " + p.name,
          },
        },
      ];
    } else if (p.builtin) {
      // Overridden or disabled built-in: Enable/Disable + Edit + Reset
      actionItems = [
        toggleOgpItem,
        {
          label: "Edit",
          attrs: {
            "data-edit-ogp": p.pattern_id,
            "aria-label": "Edit " + p.name,
          },
        },
        {
          label: "Reset",
          kind: "caution",
          attrs: {
            "data-reset-ogp": p.pattern_id,
            "aria-label": "Reset " + p.name,
          },
        },
      ];
    } else {
      // Custom rule: Enable/Disable + Edit + Delete
      actionItems = [
        toggleOgpItem,
        {
          label: "Edit",
          attrs: {
            "data-edit-ogp": p.pattern_id,
            "aria-label": "Edit " + p.name,
          },
        },
        {
          label: "Delete",
          kind: "danger",
          attrs: {
            "data-delete-ogp": p.pattern_id,
            "aria-label": "Delete " + p.name,
          },
        },
      ];
    }
    const actions = _kebabMenu(actionItems);
    html +=
      '<div class="admin-row" role="listitem">' +
      '<span class="admin-col"><code>' +
      escapeHtml(p.name) +
      "</code></span>" +
      '<span class="admin-col">' +
      escapeHtml(p.category) +
      "</span>" +
      '<span class="admin-col admin-col-ogrisk">' +
      escapeHtml(p.risk_level) +
      "</span>" +
      '<span class="admin-col admin-col-ogflag"><code>' +
      escapeHtml(p.flag_name) +
      "</code></span>" +
      '<span class="admin-col">' +
      sourceBadge +
      "</span>" +
      '<span class="admin-col">' +
      statusBadge +
      "</span>" +
      '<span class="admin-col admin-col-actions">' +
      actions +
      "</span></div>";
  }
  setSafeHtml(c, html);
  // Bind data-attribute event handlers
  c.querySelectorAll("[data-disable-builtin-ogp]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      disableBuiltinOGPattern(this.getAttribute("data-disable-builtin-ogp"));
    });
  });
  c.querySelectorAll("[data-toggle-ogp]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      toggleOGPattern(
        this.getAttribute("data-toggle-ogp"),
        this.getAttribute("data-enabled") === "true",
      );
    });
  });
  c.querySelectorAll("[data-edit-ogp-builtin]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      showEditBuiltinOGPatternModal(this.getAttribute("data-edit-ogp-builtin"));
    });
  });
  c.querySelectorAll("[data-edit-ogp]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      showEditOGPatternModal(this.getAttribute("data-edit-ogp"));
    });
  });
  c.querySelectorAll("[data-reset-ogp]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      resetOGPattern(this.getAttribute("data-reset-ogp"));
    });
  });
  c.querySelectorAll("[data-delete-ogp]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      deleteOGPattern(this.getAttribute("data-delete-ogp"));
    });
  });
}

function toggleOGPattern(patternId, enabled) {
  authFetch("/v1/api/admin/judge/output-guard-patterns/" + patternId, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ enabled: enabled }),
  })
    .then(function (r) {
      if (!r.ok)
        return r.json().then(function (d) {
          throw new Error(d.error || "Failed");
        });
      return r.json();
    })
    .then(function () {
      showToast(enabled ? "Pattern enabled" : "Pattern disabled");
      loadJudgeOGPatterns();
    })
    .catch(function (e) {
      showToast("Error: " + e.message);
    });
}

function deleteOGPattern(patternId) {
  let patName = "";
  for (let j = 0; j < _judgeOGPatterns.length; j++) {
    if (_judgeOGPatterns[j].pattern_id === patternId) {
      patName = _judgeOGPatterns[j].name;
      break;
    }
  }
  showConfirmModal(
    "Delete Pattern",
    'Delete custom pattern "' + patName + '"? This action cannot be undone.',
    "Delete",
    function () {
      authFetch("/v1/api/admin/judge/output-guard-patterns/" + patternId, {
        method: "DELETE",
      })
        .then(function (r) {
          if (!r.ok)
            return r.json().then(function (d) {
              throw new Error(d.error || "Failed");
            });
          return r.json();
        })
        .then(function () {
          showToast("Pattern deleted");
          loadJudgeOGPatterns();
        })
        .catch(function (e) {
          showToast("Error: " + e.message);
        });
    },
  );
}

// --- Output-guard shelf (create + edit) ---
// One pane-scoped shelf; a hidden ogp-id + ogp-builtin flag decide PUT (DB row)
// vs override-POST (first edit of a built-in) vs plain POST (new pattern). The
// name + flag fields are disabled for built-in rows. The Validate-regex button
// lives in the foot; its result lands in the #ogp-regex-result body strip.

let _ogpWired = false;

function _ogpWire() {
  if (_ogpWired) return;
  _ogpWired = true;
  document
    .getElementById("ogp-submit")
    .addEventListener("click", _submitOGPShelf);
  document
    .getElementById("ogp-validate")
    .addEventListener("click", validateOGRegex);
}

function showCreateOutputGuardPatternModal() {
  _ogpWire();
  const shelf = document.getElementById("ogp-shelf");
  document.getElementById("ogp-shelf-error").classList.remove("is-visible");
  document.getElementById("ogp-id").value = "";
  document.getElementById("ogp-builtin").value = "";
  document.getElementById("ogp-priority").value = "0";
  document.getElementById("ogp-name").value = "";
  document.getElementById("ogp-name").disabled = false;
  document.getElementById("ogp-cat").value = "prompt_injection";
  document.getElementById("ogp-risk").value = "medium";
  document.getElementById("ogp-pattern").value = "";
  document.getElementById("ogp-flag").value = "";
  document.getElementById("ogp-flag").disabled = false;
  document.getElementById("ogp-ann").value = "";
  document.getElementById("ogp-flags").value = "";
  document.getElementById("ogp-cred").checked = false;
  document.getElementById("ogp-redact").value = "";
  document.getElementById("ogp-regex-result").textContent = "";
  shelf.setAttribute("data-kind", "create");
  document.getElementById("ogp-shelf-title").textContent =
    "New output-guard pattern";
  document.getElementById("ogp-shelf-tag").textContent = "OGP-NEW";
  document.getElementById("ogp-submit").textContent = "Create";
  window.TurnstoneHatch.openShelf(shelf);
  document.getElementById("ogp-name").focus();
}

function hideCreateOGPModal() {
  window.TurnstoneHatch.closeShelf(document.getElementById("ogp-shelf"));
}

function validateOGRegex() {
  const pattern = document.getElementById("ogp-pattern").value;
  const resultEl = document.getElementById("ogp-regex-result");
  if (!pattern) {
    resultEl.textContent = "";
    return;
  }
  authFetch("/v1/api/admin/judge/validate-regex", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ pattern: pattern }),
  })
    .then(function (r) {
      if (!r.ok) throw new Error("Validation failed");
      return r.json();
    })
    .then(function (d) {
      if (d.valid) {
        resultEl.textContent = "Valid";
        resultEl.style.color = "var(--green)";
      } else {
        resultEl.textContent = d.error || "Invalid";
        resultEl.style.color = "var(--red)";
      }
    })
    .catch(function () {
      resultEl.textContent = "Validation failed";
      resultEl.style.color = "var(--red)";
    });
}

// -- Output Guard Pattern: disable / edit / reset ---------------------------

function disableBuiltinOGPattern(name) {
  let pat = null;
  for (let i = 0; i < _judgeOGPatterns.length; i++) {
    if (_judgeOGPatterns[i].name === name) {
      pat = _judgeOGPatterns[i];
      break;
    }
  }
  if (!pat) return;
  const payload = {
    name: pat.name,
    category: pat.category,
    risk_level: pat.risk_level,
    pattern: pat.pattern || "",
    flag_name: pat.flag_name,
    annotation: pat.annotation || "",
    pattern_flags: pat.pattern_flags || "",
    is_credential: pat.is_credential || false,
    redact_label: pat.redact_label || "",
    priority: pat.priority || 0,
    builtin: true,
    enabled: false,
  };
  authFetch("/v1/api/admin/judge/output-guard-patterns", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  })
    .then(function (r) {
      if (!r.ok)
        return r.json().then(function (d) {
          throw new Error(d.error || "Failed");
        });
      return r.json();
    })
    .then(function () {
      showToast("Built-in pattern disabled \u2014 Reset to restore defaults");
      loadJudgeOGPatterns();
    })
    .catch(function (e) {
      showToast("Error: " + e.message);
    });
}

function resetOGPattern(patternId) {
  let patName = "";
  for (let j = 0; j < _judgeOGPatterns.length; j++) {
    if (_judgeOGPatterns[j].pattern_id === patternId) {
      patName = _judgeOGPatterns[j].name;
      break;
    }
  }
  showConfirmModal(
    "Reset to Built-in",
    'Reset "' +
      patName +
      '" to its built-in defaults? Your customizations will be removed.',
    "Reset",
    function () {
      authFetch("/v1/api/admin/judge/output-guard-patterns/" + patternId, {
        method: "DELETE",
      })
        .then(function (r) {
          if (!r.ok)
            return r.json().then(function (d) {
              throw new Error(d.error || "Failed");
            });
          return r.json();
        })
        .then(function () {
          showToast("Pattern reset to built-in defaults");
          loadJudgeOGPatterns();
        })
        .catch(function (e) {
          showToast("Error: " + e.message);
        });
    },
  );
}

function _showEditOGPShelf(pat, isBuiltin) {
  _ogpWire();
  const shelf = document.getElementById("ogp-shelf");
  document.getElementById("ogp-id").value = pat.pattern_id || "";
  document.getElementById("ogp-builtin").value = isBuiltin ? "true" : "false";
  document.getElementById("ogp-priority").value = pat.priority || 0;
  document.getElementById("ogp-name").value = pat.name;
  document.getElementById("ogp-name").disabled = isBuiltin;
  document.getElementById("ogp-cat").value = pat.category;
  document.getElementById("ogp-risk").value = pat.risk_level;
  document.getElementById("ogp-pattern").value = pat.pattern || "";
  document.getElementById("ogp-flag").value = pat.flag_name || "";
  document.getElementById("ogp-flag").disabled = isBuiltin;
  document.getElementById("ogp-ann").value = pat.annotation || "";
  document.getElementById("ogp-flags").value = pat.pattern_flags || "";
  document.getElementById("ogp-cred").checked = !!pat.is_credential;
  document.getElementById("ogp-redact").value = pat.redact_label || "";
  document.getElementById("ogp-regex-result").textContent = "";
  document.getElementById("ogp-shelf-error").classList.remove("is-visible");
  shelf.setAttribute("data-kind", "edit");
  document.getElementById("ogp-shelf-title").textContent =
    "Edit output-guard pattern — " + pat.name;
  document.getElementById("ogp-shelf-tag").textContent = "OGP-EDIT";
  document.getElementById("ogp-submit").textContent = "Save";
  window.TurnstoneHatch.openShelf(shelf);
  document.getElementById("ogp-cat").focus();
}

function showEditOGPatternModal(patternId) {
  let pat = null;
  for (let i = 0; i < _judgeOGPatterns.length; i++) {
    if (_judgeOGPatterns[i].pattern_id === patternId) {
      pat = _judgeOGPatterns[i];
      break;
    }
  }
  if (!pat) return;
  _showEditOGPShelf(pat, !!pat.builtin);
}

function showEditBuiltinOGPatternModal(name) {
  let pat = null;
  for (let i = 0; i < _judgeOGPatterns.length; i++) {
    if (_judgeOGPatterns[i].name === name && !_judgeOGPatterns[i].pattern_id) {
      pat = _judgeOGPatterns[i];
      break;
    }
  }
  if (!pat) return;
  _showEditOGPShelf(pat, true);
}

function hideEditOGPModal() {
  hideCreateOGPModal();
}

function _submitOGPShelf() {
  const shelf = document.getElementById("ogp-shelf");
  const errEl = document.getElementById("ogp-shelf-error");
  errEl.classList.remove("is-visible");
  const patternId = document.getElementById("ogp-id").value;
  const isBuiltin = document.getElementById("ogp-builtin").value === "true";
  const payload = {
    name: document.getElementById("ogp-name").value.trim(),
    category: document.getElementById("ogp-cat").value,
    risk_level: document.getElementById("ogp-risk").value,
    pattern: document.getElementById("ogp-pattern").value,
    flag_name: document.getElementById("ogp-flag").value.trim(),
    annotation: document.getElementById("ogp-ann").value.trim(),
    pattern_flags: document.getElementById("ogp-flags").value.trim(),
    is_credential: document.getElementById("ogp-cred").checked,
    redact_label: document.getElementById("ogp-redact").value.trim(),
    priority: parseInt(document.getElementById("ogp-priority").value, 10) || 0,
  };

  let url, method;
  if (patternId) {
    url = "/v1/api/admin/judge/output-guard-patterns/" + patternId;
    method = "PUT";
  } else {
    // New custom pattern, or a built-in's first edit — both POST. The
    // built-in case creates an override row (builtin flag).
    url = "/v1/api/admin/judge/output-guard-patterns";
    method = "POST";
    payload.enabled = true;
    if (isBuiltin) payload.builtin = true;
  }
  window.TurnstoneHatch.setBusy(shelf, true);
  authFetch(url, {
    method: method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  })
    .then(function (r) {
      if (!r.ok)
        return r.json().then(function (d) {
          throw new Error(d.error || "Failed");
        });
      return r.json();
    })
    .then(function () {
      window.TurnstoneHatch.setBusy(shelf, false);
      hideCreateOGPModal();
      showToast(
        patternId
          ? "Pattern updated"
          : isBuiltin
            ? "Pattern overridden"
            : "Pattern created",
      );
      loadJudgeOGPatterns();
    })
    .catch(function (e) {
      window.TurnstoneHatch.setBusy(shelf, false);
      errEl.textContent = e.message;
      errEl.classList.add("is-visible");
    });
}
