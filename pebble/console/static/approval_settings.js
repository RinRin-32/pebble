"use strict";
/* Approvals tab: how the user's own new chats ask for approval. */
(function () {
  const CHOICES = {
    ask: "Ask: every tool call that needs approval asks you",
    auto: "Auto: routine calls run when the judge finds them safe",
  };

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text) node.textContent = text;
    return node;
  }

  function render(state) {
    const row = el("div", "settings-row");
    const left = el("div", "settings-label-col");
    left.append(el("div", "settings-label", "New chats"));
    const select = el("select");
    select.setAttribute("aria-label", "How new chats ask for approval");
    for (const [mode, label] of Object.entries(CHOICES)) {
      const option = el("option", "", label);
      option.value = mode;
      select.append(option);
    }
    select.value = state.mode;
    select.addEventListener("change", () => {
      select.disabled = true;
      authFetch("/v1/api/approval-default", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode: select.value }),
      })
        .then((res) => {
          if (!res.ok) throw new Error("failed");
          showToast("Saved for new chats");
        })
        .catch(() => showToast("Could not save this", "error"))
        .finally(loadApprovalSettings);
    });
    const input = el("div", "settings-input");
    input.append(select);
    row.append(left, input);
    let help =
      "Only for chats you start yourself. You can switch each chat at its message box at any time.";
    if (state.from_server)
      help += " This is the server's setting until you choose.";
    if (!state.judge)
      help += " The judge is off on this server, so Auto asks you every time.";
    document
      .getElementById("admin-approvals-content")
      .replaceChildren(row, el("p", "sh-hint", help));
  }

  function loadApprovalSettings() {
    authFetch("/v1/api/approval-default")
      .then((res) => {
        if (!res.ok) throw new Error("load failed");
        return res.json();
      })
      .then(render)
      .catch(() => {
        document
          .getElementById("admin-approvals-content")
          .replaceChildren(el("div", "dashboard-empty", "Could not load this"));
      });
  }

  window.loadApprovalSettings = loadApprovalSettings;
})();
