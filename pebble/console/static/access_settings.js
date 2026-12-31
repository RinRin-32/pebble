"use strict";
/* Settings, API tokens and Chat apps: choose a person, then see and change
   what is theirs. */
(function () {
  const { el, card, row, button, face, link, field, saving, radios, note, ask } =
    window.SettingsUI;
  const USERS = "/v1/api/admin/users";
  const ADMIN = "/v1/api/admin/";
  const settings = () => window.TS_SHELL.settings;
  const nameOf = (user) => user.display_name || user.username;

  // Times of the server are UTC, without saying so.
  const time = (text) => new Date(/Z|\+/.test(text) ? text : text + "Z");
  const day = (text) => time(text).toLocaleDateString();
  const over = (token) => Boolean(token.expires) && time(token.expires) < new Date();

  /** The same people as under Users; each leads to a page of `entry`. */
  function chooser(entry) {
    return async (root) => {
      try {
        const { users } = await ask(USERS);
        users.sort((a, b) => nameOf(a).localeCompare(nameOf(b)));
        root.replaceChildren(
          card(
            ...users.map((u) =>
              link(
                nameOf(u),
                u.username,
                () => settings().open(entry + "-" + u.user_id),
                face(nameOf(u)),
              ),
            ),
          ),
        );
      } catch {
        root.replaceChildren(note("Could not load the users"));
      }
    };
  }

  /** One of several, with its label. */
  function choice(label, name, options, chosen) {
    let value = chosen;
    const box = el("div", "set-field");
    const group = el("div", "set-seg");
    group.setAttribute("role", "radiogroup");
    group.setAttribute("aria-label", label);
    group.append(...radios(name, options, chosen, (v) => (value = v)));
    box.append(el("span", "", label), group);
    return { box, value: () => value };
  }

  function panel(...parts) {
    const box = el("div", "set-panel");
    box.append(...parts);
    return card(box);
  }

  function removing(label, name, question, url, done, again) {
    return button(
      label,
      (b) => {
        if (!window.confirm(question)) return;
        b.disabled = true;
        ask(url, "DELETE")
          .then(() => showToast(done))
          .catch((err) => showToast(err.message, "error"))
          .finally(again);
      },
      { kind: "bad", name },
    );
  }

  /** A person's page: a main button, and below it what `rows` makes. */
  function pageOf({ parent, word, load, rows, empty, add, form }) {
    return (page, userId) => {
      const url = USERS + "/" + encodeURIComponent(userId);
      const render = async (root) => {
        try {
          const [{ users }, data] = await Promise.all([
            ask(USERS),
            ask(url + load),
          ]);
          const user = users.find((u) => u.user_id === userId);
          if (!user) {
            root.replaceChildren(note("This person is not there any more"));
            return;
          }
          settings().describe(page, {
            label: nameOf(user),
            lead: word,
            face: face(nameOf(user)),
          });
          const again = () => render(root);
          const found = rows(data, again);
          const tools = el("div", "set-tools");
          tools.append(
            button(
              add,
              () => root.replaceChildren(form(url + load, again)),
              { kind: "main" },
            ),
          );
          root.replaceChildren(tools, found.length ? card(...found) : note(empty));
        } catch {
          root.replaceChildren(note("Could not load this page"));
        }
      };
      return { id: page, label: "Person", lead: "", parent, render };
    };
  }

  // ----- API tokens -----
  const MAY = [
    ["read", "Read"],
    ["read,write", "Read and write"],
    ["read,write,approve", "Everything"],
  ];

  function mayDo(scopes) {
    const held = scopes
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean)
      .sort()
      .join();
    const known = MAY.find(([value]) => value.split(",").sort().join() === held);
    return known ? known[1] : scopes;
  }

  function tokenRow(token, again) {
    const name = token.name || token.token_prefix + "…";
    const end = !token.expires
      ? "never ends"
      : (over(token) ? "ended " : "ends ") + day(token.expires);
    const about = [
      mayDo(token.scopes || ""),
      token.token_prefix + "…",
      "made " + day(token.created),
      end,
    ].join(", ");
    const question =
      "Revoke " +
      name +
      "? Who has signed in with it stays signed in for up to 24 hours. This cannot be undone.";
    const url = ADMIN + "tokens/" + encodeURIComponent(token.token_id);
    return row(name, about, [
      removing("Revoke", name, question, url, "Token revoked", again),
    ]);
  }

  let signOuts = 0;
  let shownNow = null;
  window.addEventListener("pebble:signed-out", () => {
    signOuts += 1; // the next person must not see it
    if (shownNow) shownNow.close();
  });

  /** The only time the token can be seen.  A dialog of its own: the page below
      may be drawn again, or be another one by now. */
  function showOnce(name, token) {
    const box = el("dialog", "settings set-once");
    const title = "New token: " + name;
    box.setAttribute("aria-label", title);
    const shown = field("The token", "text", {
      readonly: "",
      autocomplete: "off",
      spellcheck: "false",
    });
    shown.input.value = token;
    const copy = () => {
      shown.input.select();
      // Without https a page may not copy; then it is selected at least.
      const copied = navigator.clipboard
        ? navigator.clipboard.writeText(token)
        : Promise.reject();
      copied.then(
        () => showToast("Token copied"),
        () => showToast("It is selected, please copy it yourself"),
      );
    };
    const buttons = el("div", "set-buttons");
    buttons.append(
      button("Copy", copy, { kind: "main" }),
      button("Done", () => box.close()),
    );
    box.append(
      el("h2", "", title),
      shown.box,
      note("You see it only now. Keep it in a safe place."),
      buttons,
    );
    // Escape is pressed too easily for something that never comes back.  Chrome
    // lets a page refuse "cancel" only sometimes; the phone's Back is one too.
    box.addEventListener("keydown", (e) => {
      if (e.key === "Escape") e.preventDefault();
    });
    box.addEventListener("cancel", (e) => e.preventDefault());
    box.addEventListener("close", () => {
      shownNow = null;
      box.remove();
      settings().heading?.focus();
    });
    document.body.append(box);
    shownNow = box;
    box.showModal();
  }

  function tokenForm(url, again) {
    const name = field("What it is for", "text", { autocomplete: "off" });
    const may = choice("It may", "set-token-may", MAY, "read");
    const ends = choice(
      "It ends after",
      "set-token-ends",
      [
        ["30", "30 days"],
        ["90", "90 days"],
        ["365", "A year"],
        ["", "Never"],
      ],
      "90",
    );
    const save = async () => {
      const body = { name: name.input.value.trim(), scopes: may.value() };
      if (!body.name) throw new Error("Say what it is for");
      if (ends.value()) body.expires_days = Number(ends.value());
      const before = signOuts;
      const { token } = await ask(url, "POST", body);
      if (before !== signOuts) return;
      showOnce(body.name, token);
      again();
    };
    return panel(name.box, may.box, ends.box, ...saving("Make it", save, again));
  }

  // ----- chat apps -----
  const APPS = [
    ["discord", "Discord"],
    ["slack", "Slack"],
  ];

  function appRow(account, again) {
    const { channel_type: type, channel_user_id: id } = account;
    const known = APPS.find(([value]) => value === type);
    const app = known ? known[1] : type;
    const url =
      ADMIN +
      "channels/" +
      encodeURIComponent(type) +
      "/" +
      encodeURIComponent(id);
    const question =
      "Unlink " + app + " " + id + "? They can link it again there with /link.";
    return row(app, id + ", since " + day(account.created), [
      removing("Unlink", app + " " + id, question, url, "Unlinked", again),
    ]);
  }

  function appForm(url, again) {
    const app = choice("App", "set-chat-app", APPS, "discord");
    const id = field("Their user ID in that app", "text", {
      autocomplete: "off",
      spellcheck: "false",
    });
    const save = async () => {
      const channel_user_id = id.input.value.trim();
      if (!channel_user_id) throw new Error("The user ID is needed");
      await ask(url, "POST", { channel_type: app.value(), channel_user_id });
      showToast("Linked");
      again();
    };
    return panel(
      app.box,
      id.box,
      note("They can also do this themselves in the app, with /link."),
      ...saving("Link", save, again),
    );
  }

  Object.assign(window.SettingsUI, { panel, removing, time });

  window.loadTokens = chooser("tokens");
  window.loadChatApps = chooser("chat-apps");
  window.tokensPage = pageOf({
    parent: "tokens",
    word: "API tokens",
    load: "/tokens",
    rows: ({ tokens }, again) => tokens.map((t) => tokenRow(t, again)),
    empty: "No tokens yet",
    add: "Make a token",
    form: tokenForm,
  });
  window.chatAppsPage = pageOf({
    parent: "chat-apps",
    word: "Chat apps",
    load: "/channels",
    rows: ({ channels }, again) => channels.map((c) => appRow(c, again)),
    empty: "Nothing linked yet",
    add: "Link an account",
    form: appForm,
  });
})();
