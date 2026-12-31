"use strict";
/* Settings, Users: who can sign in, and one page per person with everything
   an admin can change for them. */
(function () {
  const {
    el,
    card,
    row,
    button,
    face,
    link,
    toggle,
    field,
    saving,
    radios,
    note,
    ask,
    holds,
    githubForm,
  } = window.SettingsUI;
  const USERS = "/v1/api/admin/users";
  const settings = () => window.TS_SHELL.settings;
  const at = (userId) => USERS + "/" + encodeURIComponent(userId);
  const me = () => sessionStorage.getItem("ts.user_id");
  const nameOf = (user) => user.display_name || user.username;

  async function people() {
    const { users } = await ask(USERS);
    _adminUsers = users; // the choosers of a person in the other admin pages
    return users.sort((a, b) => nameOf(a).localeCompare(nameOf(b)));
  }

  function day(text) {
    const date = new Date(/Z|\+/.test(text) ? text : text + "Z");
    return isNaN(date) ? "" : date.toLocaleDateString();
  }

  // ----- the list -----
  async function loadPeople(root) {
    let users;
    try {
      users = await people();
    } catch {
      root.replaceChildren(note("Could not load the users"));
      return;
    }
    const search = el("input", "set-input");
    search.type = "search";
    search.placeholder = "Search people";
    search.setAttribute("aria-label", "Search people");
    const list = el("div");
    const show = () => {
      const wanted = search.value.trim().toLowerCase();
      const found = users.filter((u) =>
        (u.display_name + " " + u.username).toLowerCase().includes(wanted),
      );
      list.replaceChildren(
        found.length
          ? card(
              ...found.map((u) =>
                link(
                  nameOf(u),
                  u.roles.join(", ") || "No role, may only read",
                  () => settings().open("user-" + u.user_id),
                  face(nameOf(u)),
                ),
              ),
            )
          : note("Nobody found"),
      );
    };
    search.addEventListener("input", show);
    const add = button("Add a person", () => root.replaceChildren(form(root)), {
      kind: "main",
    });
    const tools = el("div", "set-tools");
    tools.append(search, add);
    root.replaceChildren(tools, list);
    show();
  }

  function form(root) {
    const name = field("Name", "text", { autocomplete: "off" });
    const login = field("User name, to sign in with", "text", {
      autocomplete: "off",
      autocapitalize: "none",
      spellcheck: "false",
    });
    const first = field("Password", "password", {
      autocomplete: "new-password",
    });
    const again = field("Password again", "password", {
      autocomplete: "new-password",
    });
    const save = async () => {
      if (first.input.value !== again.input.value)
        throw new Error("The two passwords are not the same");
      const display_name = name.input.value.trim();
      if (!display_name) throw new Error("A name is needed");
      const user = await ask(USERS, "POST", {
        username: login.input.value.trim(),
        display_name,
        password: first.input.value,
      });
      showToast(display_name + " is added. Now choose a role");
      settings().open("user-" + user.user_id);
    };
    const panel = el("div", "set-panel");
    panel.append(
      name.box,
      login.box,
      first.box,
      again.box,
      note("At least 8 characters."),
      ...saving("Add", save, () => loadPeople(root)),
    );
    return card(panel);
  }

  // ----- one person -----
  /** A part of the card that loads by itself, and again after a change. */
  function part(label, load, draw) {
    const box = el("div", "set-part");
    const again = () =>
      load()
        .then((data) => box.replaceChildren(...draw(data, again)))
        .catch(() => box.replaceChildren(row(label, "Could not load this")));
    box.append(row(label, "…"));
    again();
    return box;
  }

  /** A row whose button opens `build(close)` below it. */
  function changeable(label, text, build, word = "Change") {
    const panel = el("div", "set-panel");
    panel.hidden = true;
    const open = (yes) => {
      panel.hidden = !yes;
      panel.replaceChildren(...(yes ? build(() => open(false)) : []));
      b.setAttribute("aria-expanded", String(yes));
      if (!yes) b.focus();
    };
    const b = button(word, () => open(panel.hidden), { name: label });
    b.setAttribute("aria-expanded", "false");
    return [row(label, text, [b]), panel];
  }

  /** What to tick: [{ value, label, note, on, fixed }]. */
  function ticks(items) {
    const all = items.map((item) => {
      const t = toggle(item.label, item.note || "", item.on);
      t.input.disabled = Boolean(item.fixed);
      return [item.value, t];
    });
    return {
      box: card(...all.map(([, t]) => t.row)),
      chosen: () =>
        all
          .filter(([, t]) => t.input.checked && !t.input.disabled)
          .map(([value]) => value),
    };
  }

  /** All of them, or only some.  An empty list means all on the server, so
      "only these" with nothing ticked is never sent. */
  function allowed(words, items, stored, save) {
    const only = stored.length > 0;
    return changeable(
      words.label,
      only ? words.some(items.filter((i) => i.on).length) : words.all,
      (close) => {
        let some = only;
        const list = ticks(items);
        const how = el("div", "set-seg");
        how.setAttribute("role", "radiogroup");
        how.setAttribute("aria-label", words.label);
        const choices = [
          ["all", "All"],
          ["some", "Only these"],
        ];
        how.append(
          ...radios("set-some", choices, only ? "some" : "all", (value) => {
            some = value === "some";
            list.box.hidden = !some;
          }),
        );
        list.box.hidden = !some;
        const send = () => {
          let values = some ? list.chosen() : [];
          // The one that is always allowed, alone.
          if (some && !values.length)
            values = items.filter((i) => i.fixed).map((i) => i.value);
          if (some && !values.length) throw new Error("Choose at least one");
          return save(values);
        };
        return [how, list.box, ...saving("Save", send, close)];
      },
    );
  }

  /** What is stored but not offered now must stay visible: without it a save
      could empty the list, and an empty list allows everything. */
  function withStored(items, stored) {
    const known = new Set(items.map((i) => i.value));
    return [
      ...items.map((i) => ({ ...i, on: i.fixed || stored.includes(i.value) })),
      ...stored
        .filter((value) => !known.has(value))
        .map((value) => ({
          value,
          label: value,
          note: "Not available now",
          on: true,
        })),
    ];
  }

  /** Tokens and chat accounts that are there already act as the person, so
      they get new rights too, a token only with one of `scopes`.  True: there
      are none, or it is fine. */
  async function knowsWhoElseGetsThem(id, scopes, what) {
    const gets = (t) =>
      isActive(t) && t.scopes.split(",").some((s) => scopes.includes(s.trim()));
    // Who made a token chose its name, so say more than that.
    const words = (t) =>
      `API token: ${t.name || "no name"} (${t.token_prefix}…, made ${new Date(t.created + "Z").toLocaleDateString()})`;
    const { tokens } = await ask(at(id) + "/tokens");
    const { channels } = await ask(at(id) + "/channels");
    const have = [
      ...tokens.filter(gets).map(words),
      ...channels.map((c) => chatApp(c.channel_type) + ": " + c.channel_user_id),
    ];
    return (
      !have.length ||
      window.confirm(
        `These act as this person and get the new ${what} too:\n\n` +
          have.join("\n") +
          "\n\nIf the person does not know one of them, cancel and remove it first. Go on?",
      )
    );
  }

  function rolesPart(id) {
    const load = async () => ({
      has: (await ask(at(id) + "/roles")).roles,
      all: holds("admin.roles")
        ? (await ask("/v1/api/admin/roles")).roles
        : null,
    });
    return part("Roles", load, ({ has, all }, again) => {
      const names = has.map((r) => r.display_name).join(", ") || "None";
      if (id === me())
        return [row("Roles", names + ". Somebody else has to change your own.")];
      if (!all)
        return [row("Roles", names + ". To change them you need the right for roles.")];
      const had = has.map((r) => r.role_id);
      return changeable("Roles", names, (close) => {
        const list = ticks(
          all.map((r) => ({
            value: r.role_id,
            label: r.display_name,
            on: had.includes(r.role_id),
          })),
        );
        const save = async () => {
          const now = list.chosen();
          try {
            const rights = (ids) =>
              all.filter((r) => ids.includes(r.role_id)).flatMap((r) => r.effective);
            const held = rights(had);
            if (
              rights(now).some((p) => p.startsWith("admin.") && !held.includes(p)) &&
              !(await knowsWhoElseGetsThem(id, ["approve"], "administration rights"))
            )
              return;
            for (const role_id of now.filter((r) => !had.includes(r)))
              await ask(at(id) + "/roles", "POST", { role_id });
            for (const r of had.filter((r) => !now.includes(r)))
              await ask(at(id) + "/roles/" + encodeURIComponent(r), "DELETE");
            showToast("Roles saved");
          } catch (err) {
            // Some may be saved already, so show what is true now.
            showToast(err.message, "error");
          }
          again();
        };
        return [list.box, ...saving("Save", save, close)];
      });
    });
  }

  function saved(again) {
    showToast("Saved");
    again();
  }

  function modelsPart(id) {
    const load = () => Promise.all([ask(at(id) + "/models"), ask(at(id) + "/tts")]);
    return part("Models", load, ([models, voices], again) => {
      const items = models.available
        // Speech engines have a list of their own.
        .filter(
          (m) =>
            models.aliases.includes(m.alias) ||
            !voices.available.includes(m.alias),
        )
        .map((m) => ({
          value: m.alias,
          label: m.alias,
          note: m.model !== m.alias ? m.model : "",
        }));
      return allowed(
        {
          label: "Models",
          all: "May use all models",
          some: (n) => "May use " + n + (n === 1 ? " model" : " models"),
        },
        withStored(items, models.aliases),
        models.aliases,
        (aliases) =>
          ask(at(id) + "/models", "PUT", { aliases }).then(() => saved(again)),
      );
    });
  }

  function voicesPart(id) {
    return part("Voices", () => ask(at(id) + "/tts"), (state, again) =>
      allowed(
        {
          label: "Voices",
          all: "May use all speech engines",
          some: (n) => "May use " + n + (n === 1 ? " engine" : " engines"),
        },
        withStored(
          state.available.map((alias) => ({ value: alias, label: alias })),
          state.aliases,
        ),
        state.aliases,
        (aliases) =>
          ask(at(id) + "/tts", "PUT", { aliases }).then(() => saved(again)),
      ),
    );
  }

  function personasPart(id) {
    return part("Personas", () => ask(at(id) + "/personas"), (state, again) =>
      allowed(
        {
          label: "Personas",
          all: "May use all personas",
          some: (n) => "May use " + n + (n === 1 ? " persona" : " personas"),
        },
        withStored(
          state.available.map((p) => ({
            value: p.persona_id,
            label: p.display_name || p.name,
            note: p.is_default ? "The default, always allowed" : "",
            fixed: p.is_default,
          })),
          state.persona_ids,
        ),
        state.persona_ids,
        (persona_ids) =>
          ask(at(id) + "/personas", "PUT", { persona_ids }).then(() =>
            saved(again),
          ),
      ),
    );
  }

  function extraPart(id) {
    const url = at(id) + "/capabilities";
    return part("Extra rights", () => ask(url), (state, again) => {
      const items = state.available.map((c) => ({
        value: c.key,
        label: c.label,
        note: c.help,
        on: state.capabilities.includes(c.key),
      }));
      const held = items.filter((i) => i.on).map((i) => i.label);
      return changeable("Extra rights", held.join(", ") || "None", (close) => {
        const list = ticks(items);
        // What this page does not offer stays as it is.
        const others = state.capabilities.filter(
          (key) => !state.available.some((c) => c.key === key),
        );
        const save = async () => {
          const capabilities = [...list.chosen(), ...others];
          if (
            capabilities.some((key) => !state.capabilities.includes(key)) &&
            !(await knowsWhoElseGetsThem(id, ["write", "approve"], "extra rights"))
          )
            return;
          await ask(url, "PUT", { capabilities });
          saved(again);
        };
        const parts = [list.box, ...saving("Save", save, close)];
        if (!state.enforced)
          parts.splice(
            1,
            0,
            note(
              "Everybody may run coding agents now. The right counts once agents.dispatch_requires_grant is on in the server settings.",
            ),
          );
        return parts;
      });
    });
  }

  function githubPart(id) {
    const url = at(id) + "/git";
    return part("GitHub", () => ask(url), (state, again) => {
      const text = state.linked
        ? "Linked" +
          (state.login ? " to " + state.login : "") +
          ", token ending in " +
          state.hint
        : "Not linked. They can do this in their own settings.";
      if (!state.storage_ready && !state.linked)
        return [
          row("GitHub", "This server cannot store tokens yet. Set PEBBLE_SECRET_KEY."),
        ];
      const build = (close) => {
        const parts = state.storage_ready
          ? [githubForm(state, again, url, { host: state.host })]
          : [];
        const buttons = el("div", "set-buttons");
        if (state.linked)
          buttons.append(
            button(
              "Unlink",
              (b) => {
                if (
                  !window.confirm(
                    "Unlink GitHub? Agents can then no longer push in this person's name.",
                  )
                )
                  return;
                b.disabled = true;
                ask(url, "DELETE")
                  .then(() => showToast("GitHub is unlinked"))
                  .catch(() => showToast("Could not unlink GitHub", "error"))
                  .finally(again);
              },
              { kind: "bad" },
            ),
          );
        buttons.append(button("Cancel", close));
        return [...parts, buttons];
      };
      return changeable(
        "GitHub",
        text,
        build,
        state.linked ? "Change" : "Link for them",
      );
    });
  }

  function show(label, entry, id) {
    return button("Show", () => settings().open(entry + "-" + id), {
      name: label,
    });
  }

  const isActive = (token) =>
    !token.expires || new Date(token.expires + "Z") > new Date();

  const chatApp = (type) => type[0].toUpperCase() + type.slice(1);

  function tokensPart(id) {
    return part("API tokens", () => ask(at(id) + "/tokens"), ({ tokens }) => {
      const active = tokens.filter(isActive).length;
      return [
        row("API tokens", active ? active + " active" : "None active", [
          show("API tokens", "tokens", id),
        ]),
      ];
    });
  }

  function chatAppsPart(id) {
    return part("Chat apps", () => ask(at(id) + "/channels"), ({ channels }) => {
      const types = [...new Set(channels.map((c) => c.channel_type))].map(chatApp);
      return [
        row("Chat apps", types.length ? types.join(", ") + " linked" : "None linked", [
          show("Chat apps", "chat-apps", id),
        ]),
      ];
    });
  }

  function issuer(address) {
    try {
      return new URL(address).hostname;
    } catch {
      return address;
    }
  }

  function ssoPart(id) {
    const load = () => ask(at(id) + "/oidc-identities");
    return part("Single sign-on", load, ({ oidc_identities }, again) => {
      if (!oidc_identities.length) return [row("Single sign-on", "Not used")];
      const unlink = (one) => (b) => {
        if (
          !window.confirm(
            "Unlink this sign-in? They have to sign in there again to link it.",
          )
        )
          return;
        b.disabled = true;
        const which = new URLSearchParams({
          issuer: one.issuer,
          subject: one.subject,
        });
        ask("/v1/api/admin/oidc-identities?" + which, "DELETE")
          .then(() => showToast("Unlinked"))
          .catch(() => showToast("Could not unlink this", "error"))
          .finally(again);
      };
      return oidc_identities.map((one) =>
        row(
          "Single sign-on: " + issuer(one.issuer),
          [
            one.email || one.subject,
            one.last_login ? "last used " + day(one.last_login) : "never used",
          ].join(", "),
          [button("Unlink", unlink(one), { kind: "bad", name: issuer(one.issuer) })],
        ),
      );
    });
  }

  function removeRow(user) {
    const label = "Remove this person";
    if (user.user_id === me())
      return row(label, "You cannot remove yourself.");
    const remove = (b) => {
      if (
        !window.confirm(
          "Remove " +
            nameOf(user) +
            "? This also deletes their API tokens, linked chat apps, extra rights, saved GitHub token, browser logins and connected services, and switches off their schedules and watches. This cannot be undone.",
        )
      )
        return;
      b.disabled = true;
      ask(at(user.user_id), "DELETE")
        .then(() => {
          showToast(nameOf(user) + " is removed");
          settings().open("users");
        })
        .catch((err) => {
          b.disabled = false;
          showToast(err.message, "error");
        });
    };
    return row(label, "They can no longer sign in.", [
      button("Remove", remove, { kind: "bad" }),
    ]);
  }

  async function renderPerson(root, page, id) {
    let user;
    try {
      user = (await people()).find((u) => u.user_id === id);
    } catch {
      root.replaceChildren(note("Could not load this person"));
      return;
    }
    if (!user) {
      root.replaceChildren(note("This person is not there any more"));
      return;
    }
    settings().describe(page, {
      label: nameOf(user),
      lead: "Signs in as " + user.username + ", since " + day(user.created),
      face: face(nameOf(user)),
    });
    root.replaceChildren(
      card(
        rolesPart(id),
        modelsPart(id),
        voicesPart(id),
        personasPart(id),
        extraPart(id),
        githubPart(id),
      ),
      el("h3", "", "Sign-in"),
      card(ssoPart(id), tokensPart(id), chatAppsPart(id), removeRow(user)),
    );
  }

  window.loadPeople = loadPeople;
  window.personPage = (page, id) => ({
    id: page,
    label: "Person",
    lead: "",
    parent: "users",
    render: (root) => renderPerson(root, page, id),
  });
})();
