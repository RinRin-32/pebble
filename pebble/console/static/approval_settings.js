"use strict";
/* Settings, Approvals: how the user's own new chats ask for approval. */
(function () {
  const { el, card, row, radios, note, ask } = window.SettingsUI;
  const URL = "/v1/api/approval-default";
  const CHOICES = {
    ask: ["Ask", "Every step that needs approval waits for you."],
    auto: [
      "Auto",
      "Routine steps run when the safety check finds them harmless. Everything else asks you.",
    ],
  };

  function render(root, state) {
    const choices = Object.entries(CHOICES).map(([mode, [label, text]]) => {
      const box = el("span", "set-text");
      box.append(el("b", "", label), el("small", "", text));
      return [mode, box];
    });
    const picks = radios("set-approval", choices, state.mode, (mode) => {
      ask(URL, "PUT", { mode })
        .then(() => showToast("Saved for new chats"))
        .catch(() => showToast("Could not save this", "error"))
        .finally(() => loadApprovalSettings(root));
    });
    for (const pick of picks) pick.className = "set-pick";
    const group = card(...picks);
    group.setAttribute("role", "radiogroup");
    group.setAttribute("aria-label", "Your new chats");
    let help = "You can change this in each chat, next to the message box.";
    if (state.from_server)
      help += " This is the server's setting until you choose.";
    if (!state.judge)
      help +=
        " The safety check is off on this server, so Auto asks you every time.";
    // Keep the keyboard where it was when the same choices are drawn again.
    const had = root.contains(document.activeElement);
    root.replaceChildren(
      el("h3", "", "Your new chats"),
      group,
      note(help),
      el("h3", "", "Full access"),
      card(
        row(
          "Only for one chat at a time",
          "Nothing asks you. You switch it on in the chat itself, never here for all chats.",
        ),
      ),
    );
    if (had) group.querySelector("input:checked").focus();
  }

  function loadApprovalSettings(root) {
    ask(URL)
      .then((state) => render(root, state))
      .catch(() => root.replaceChildren(note("Could not load this")));
  }

  window.loadApprovalSettings = loadApprovalSettings;
})();
