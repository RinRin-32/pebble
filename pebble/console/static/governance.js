/* Governance tabs — policies, skills, usage, audit */

// ---------------------------------------------------------------------------
// Module state
// ---------------------------------------------------------------------------
let _govPolicies = [];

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
