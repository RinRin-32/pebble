"use strict";
/* Browser logins tab: keep the user's logins between browser sessions, the
   list of saved sites, and Forget. */
(function () {
  const URL = "/v1/api/browser/logins";

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text) node.textContent = text;
    return node;
  }

  function button(label, name, onClick) {
    const btn = el("button", "admin-btn-action", label);
    btn.type = "button";
    if (name) btn.setAttribute("aria-label", label + ": " + name);
    btn.addEventListener("click", () => {
      btn.disabled = true;
      onClick();
    });
    return btn;
  }

  function row(label, text, action) {
    const r = el("div", "settings-row");
    const left = el("div", "settings-label-col");
    left.append(el("div", "settings-label", label));
    r.append(left, el("div", "settings-input", text), action);
    return r;
  }

  function day(seconds) {
    return new Date(seconds * 1000).toLocaleDateString();
  }

  function render(state) {
    const root = document.getElementById("admin-browser-logins-content");
    if (state.unavailable) {
      root.replaceChildren(el("div", "dashboard-empty", state.unavailable));
      return;
    }
    const n = state.sites.length;
    const rows = [
      row(
        "Keep my logins",
        state.on
          ? "On. Log in with Take over, then Hand back. Clicks and typing on these sites always ask you."
          : "Off. The browser forgets everything when it closes.",
        state.on
          ? button(n ? "Switch off and forget all" : "Switch off", "", () =>
              change({ action: "off" }),
            )
          : button("Switch on", "", () => change({ action: "on" })),
      ),
    ];
    for (const { site, saved } of state.sites) {
      const forget = () => change({ action: "forget", site });
      rows.push(row(site, "Saved " + day(saved), button("Forget", site, forget)));
    }
    if (state.on && !n) rows.push(el("div", "dashboard-empty", "No saved sites"));
    root.replaceChildren(...rows);
  }

  function ask(options) {
    return authFetch(URL, options).then((res) => {
      if (!res.ok) throw new Error("failed");
      return res.json();
    });
  }

  function change(body) {
    ask({
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    })
      .then(render)
      .catch(() => {
        showToast("Could not change this", "error");
        loadBrowserLogins();
      });
  }

  function loadBrowserLogins() {
    ask()
      .then(render)
      .catch(() => render({ unavailable: "The browser is not reachable." }));
  }

  window.loadBrowserLogins = loadBrowserLogins;
})();
