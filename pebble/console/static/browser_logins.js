"use strict";
/* Settings, Browser logins: keep the person's logins between browser sessions,
   the list of saved sites, and Forget. */
(function () {
  const { el, card, row, button, note, ask, holds } = window.SettingsUI;
  const URL = "/v1/api/browser/logins";

  function render(root, state) {
    if (state.unavailable) {
      root.replaceChildren(note(state.unavailable));
      return;
    }
    const mayChange = holds("write");
    const act = (label, body, options) =>
      mayChange
        ? [
            button(
              label,
              (b) => {
                b.disabled = true;
                change(root, body);
              },
              options,
            ),
          ]
        : [];
    const n = state.sites.length;
    const parts = [
      card(
        row(
          "Keep my logins",
          state.on
            ? "On. Log in with Take over, then Hand back. Clicks and typing on these sites always ask you."
            : "Off. The browser forgets everything when it closes.",
          state.on
            ? act(
                n ? "Switch off and forget all" : "Switch off",
                { action: "off" },
                { kind: n ? "bad" : "" },
              )
            : act("Switch on", { action: "on" }),
          true,
        ),
      ),
    ];
    if (n)
      parts.push(
        el("h3", "", "Saved sites"),
        card(
          ...state.sites.map(({ site, saved }) =>
            row(
              site,
              "Saved " + new Date(saved * 1000).toLocaleDateString(),
              act("Forget", { action: "forget", site }, { name: site }),
            ),
          ),
        ),
      );
    else if (state.on) parts.push(note("No saved sites"));
    if (!mayChange)
      parts.push(note("Your account may only read, so you cannot change this."));
    root.replaceChildren(...parts);
  }

  function change(root, body) {
    ask(URL, "POST", body)
      .then((state) => render(root, state))
      .catch(() => {
        showToast("Could not change this", "error");
        loadBrowserLogins(root);
      });
  }

  function loadBrowserLogins(root) {
    ask(URL)
      .then((state) => render(root, state))
      .catch(() =>
        render(root, { unavailable: "The browser is not reachable." }),
      );
  }

  window.loadBrowserLogins = loadBrowserLogins;
})();
