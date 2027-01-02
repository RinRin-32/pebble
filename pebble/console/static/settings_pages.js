"use strict";
/* What is on the settings page (shared/settings_frame.js), and who gets it.
   Everybody has the first group.  The second is built only from entries the
   person has the right for; the server checks each of them again.
   SettingsUI holds the parts the pages are built from. */
(function () {
  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text) node.textContent = text;
    return node;
  }

  function card(...rows) {
    const c = el("div", "set-card");
    c.append(...rows);
    return c;
  }

  /** Label and note at the left, controls at the right.  With `stack` a phone
      puts the controls below. */
  function row(label, note, controls = [], stack = false) {
    const r = el("div", "set-row" + (stack ? " set-row--stack" : ""));
    const text = el("div", "set-text");
    text.append(el("b", "", label));
    if (note) text.append(el("small", "", note));
    r.append(text);
    if (controls.length) {
      const box = el("div", "set-control");
      box.append(...controls);
      r.append(box);
    }
    return r;
  }

  /** `name` completes the label for screen readers: "Disconnect: my phone". */
  function button(label, onClick, { kind = "", name = "" } = {}) {
    const b = el("button", "set-btn" + (kind ? " set-btn--" + kind : ""), label);
    b.type = "button";
    if (name) b.setAttribute("aria-label", label + ": " + name);
    b.addEventListener("click", () => onClick(b));
    return b;
  }

  function face(name) {
    const parts = name.trim().split(/\s+/);
    const letters =
      parts.length > 1 ? parts[0][0] + parts[parts.length - 1][0] : name.slice(0, 2);
    return letters.toUpperCase();
  }

  /** A row that opens another page. */
  function link(label, note, onClick, initials = "") {
    const b = el("button", "set-row set-link");
    b.type = "button";
    if (initials) {
      const circle = el("span", "set-face", initials);
      circle.setAttribute("aria-hidden", "true");
      b.append(circle);
    }
    const text = el("span", "set-text");
    text.append(el("b", "", label), el("small", "", note));
    b.append(text);
    b.addEventListener("click", onClick);
    return b;
  }

  /** On and off, with its words at the left. */
  function toggle(label, note, checked) {
    const r = el("label", "set-row");
    const text = el("span", "set-text");
    text.append(el("b", "", label), el("small", "", note));
    const input = el("input", "set-switch");
    input.type = "checkbox";
    input.setAttribute("role", "switch");
    input.checked = checked;
    r.append(text, input);
    return { row: r, input, note: text.lastChild };
  }

  function field(label, type = "text", attributes = {}) {
    const box = el("label", "set-field");
    const input = el("input", "set-input");
    input.type = type;
    for (const [name, value] of Object.entries(attributes))
      input.setAttribute(name, value);
    box.append(el("span", "", label), input);
    return { box, input };
  }

  /** Save, Cancel and what went wrong.  `save` may refuse with an error. */
  function saving(label, save, cancel) {
    const problem = el("p", "set-note");
    problem.setAttribute("role", "alert");
    const go = button(
      label,
      () => {
        go.disabled = true;
        problem.textContent = "";
        Promise.resolve()
          .then(save)
          .catch((err) => (problem.textContent = err.message))
          .finally(() => (go.disabled = false));
      },
      { kind: "main" },
    );
    const buttons = el("div", "set-buttons");
    buttons.append(go);
    if (cancel) buttons.append(button("Cancel", cancel));
    return [problem, buttons];
  }

  function radios(name, choices, chosen, onChange) {
    return choices.map(([value, ...content]) => {
      const label = el("label");
      const input = el("input");
      input.type = "radio";
      input.name = name;
      input.value = value;
      input.checked = value === chosen;
      input.addEventListener("change", () => onChange(value));
      label.append(input, ...content);
      return label;
    });
  }

  function note(text) {
    return el("p", "set-note", text);
  }

  /** A link to the web, as a list: empty when it is no web address. */
  function webLink(text, address, name = "") {
    if (!/^https?:\/\//i.test(address || "")) return [];
    const a = el("a", "set-btn", text + " ↗");
    a.href = address;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    if (name) a.setAttribute("aria-label", text + ": " + name);
    return [a];
  }

  /** What is stored but not offered stays visible, so a save keeps it. */
  function select(label, choices, chosen, onChange = () => {}) {
    const s = el("select");
    s.setAttribute("aria-label", label);
    const all = choices.some(([v]) => v === chosen)
      ? choices
      : [...choices, [chosen, chosen + " (not available now)"]];
    for (const [value, text] of all) {
      const option = el("option", "", text);
      option.value = value;
      s.append(option);
    }
    s.value = chosen;
    s.addEventListener("change", () => onChange(s.value, s));
    return s;
  }

  function input(type, value, attributes = {}) {
    const i = el(type === "area" ? "textarea" : "input", "set-input");
    if (type !== "area") i.type = type;
    for (const [name, v] of Object.entries(attributes)) i.setAttribute(name, v);
    i.value = value;
    return i;
  }

  function line(label, about, control) {
    control.setAttribute("aria-label", label);
    const r = row(label, about, [control], true);
    r.className += control.tagName === "TEXTAREA" ? " set-row--area" : " set-row--wide";
    return r;
  }

  /** Rows that open below their heading; `say` changes the words in it. */
  function fold(label, text, ...rows) {
    const box = el("details", "set-card set-fold");
    const head = el("summary", "set-row");
    const body = el("span", "set-text");
    const small = el("small", "", text);
    body.append(el("b", "", label), small);
    head.append(body);
    box.append(head, ...rows);
    return { box, say: (t) => (small.textContent = t) };
  }

  /** An error that belongs to an input. */
  const wrong = (i, text) => Object.assign(new Error(text), { input: i });

  /** `problem` belongs to one of `inputs`: mark it, open its part, go there. */
  function pointOut(problem, inputs) {
    for (const i of inputs) i.removeAttribute("aria-invalid");
    if (!problem || !problem.input) return;
    problem.input.setAttribute("aria-invalid", "true");
    const closed = problem.input.closest("details");
    if (closed) closed.open = true;
    problem.input.focus();
  }

  /** JSON from the server; an error carries the answer as `data`. */
  async function ask(url, method = "GET", body = null) {
    const options = { method };
    if (body) {
      options.headers = { "Content-Type": "application/json" };
      options.body = JSON.stringify(body);
    }
    const res = await authFetch(url, options);
    const data = await res.json().catch(() => ({}));
    if (!res.ok)
      throw Object.assign(new Error(data.error || "failed"), { data });
    return data;
  }

  /** What a chat does, in words. */
  const CHAT_STATES = {
    running: "Working",
    thinking: "Working",
    attention: "Waiting for an answer",
    idle: "Done for now",
    error: "Stopped with an error",
    closed: "Closed",
  };
  const chatState = (state) => CHAT_STATES[state] || state;

  window.SettingsUI = {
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
    webLink,
    select,
    input,
    line,
    fold,
    wrong,
    pointOut,
    ask,
    holds,
    githubForm,
    chatState,
  };

  // ----- General -----
  const LOOKS = [
    ["", "System"],
    ["light", "Light"],
    ["dark", "Dark"],
  ];

  // ----- The name of one's agent -----
  const AGENT_NAME = "/v1/api/agent-name";

  function nameCard(state) {
    const name = input("text", state.name, {
      placeholder: state.default,
      autocomplete: "off",
      spellcheck: "false",
    });
    const row = line(
      "Agent name",
      `What your agent is called in your chats, up to ${state.max_length} characters. Empty: ${state.default}.`,
      name,
    );
    if (!state.may_change) {
      name.disabled = true;
      return card(row, note("You are signed in for reading only, so you cannot change it."));
    }
    const save = async () => {
      pointOut(null, [name]);
      try {
        const saved = await ask(AGENT_NAME, "PUT", { name: name.value });
        name.value = saved.name;
        window.TS_AGENT.set(saved.name);
        showToast("Saved");
      } catch (err) {
        err.input = name;
        pointOut(err, [name]);
        throw err;
      }
    };
    const [problem, buttons] = saving("Save", save);
    name.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.isComposing) buttons.firstChild.click();
    });
    return card(row, problem, buttons);
  }

  function renderAgentName(box) {
    ask(AGENT_NAME).then(
      (state) =>
        box.replaceChildren(
          nameCard(state),
          note(
            "For you, on all your devices. The agent itself learns a new name in new chats; one that is open may still go by the old one.",
          ),
        ),
      () => box.replaceChildren(note("Could not load the name of your agent")),
    );
  }

  function renderGeneral(root) {
    const look = el("div", "set-seg");
    look.setAttribute("role", "radiogroup");
    look.setAttribute("aria-label", "Appearance");
    look.append(...radios("set-look", LOOKS, themeChoice(), setThemeChoice));
    const menu = el("input", "set-switch");
    menu.type = "checkbox";
    menu.setAttribute("role", "switch");
    menu.setAttribute("aria-label", "Side menu");
    menu.checked = window.TS_SHELL.sideMenuOpen();
    menu.addEventListener("change", () =>
      window.TS_SHELL.setSideMenu(menu.checked),
    );
    const agent = el("div", "set-after-note");
    root.append(
      card(
        row(
          "Appearance",
          "Dark, light, or the same as your device.",
          [look],
          true,
        ),
        row("Side menu", "Keep the list of chats open on a large screen.", [
          menu,
        ]),
      ),
      note("For this browser only."),
      agent,
    );
    renderAgentName(agent);
  }

  // ----- GitHub -----
  const GITHUB = "/v1/api/github";

  function githubLinked(root, state) {
    const since = new Date(state.updated + "Z");
    const when = isNaN(since) ? "" : ", linked on " + since.toLocaleDateString();
    const tag = el("span", "set-tag", "Linked");
    const unlink = button(
      "Unlink",
      (b) => {
        if (!window.confirm("Unlink GitHub? Agents can then no longer push in your name."))
          return;
        b.disabled = true;
        ask(GITHUB, "DELETE")
          .then(() => showToast("GitHub is unlinked"))
          .catch(() => showToast("Could not unlink GitHub", "error"))
          .finally(() => renderGithub(root));
      },
      { kind: "bad" },
    );
    const rows = [
      row(
        state.login || "An account GitHub did not name",
        "Token ending in " + state.hint + when,
        [tag],
      ),
    ];
    if (holds("write"))
      rows.push(
        row("Stop using GitHub", "Agents can no longer push in your name.", [
          unlink,
        ]),
      );
    return card(...rows);
  }

  /** `url` and `more` are for an admin who does this for somebody else. */
  function githubForm(state, done, url = GITHUB, more = {}) {
    const form = el("form", "set-form");
    const input = el("input", "set-input");
    input.type = "password";
    input.placeholder = "github_pat_…";
    input.autocomplete = "off";
    input.spellcheck = false;
    input.required = true;
    input.setAttribute("aria-label", "GitHub token");
    const problem = el("p", "set-note");
    problem.setAttribute("role", "alert");
    const save = el("button", "set-btn set-btn--main", "Check and save");
    let acceptWide = false;
    const create = el("a", "set-btn", "Create a token on GitHub ↗");
    create.href =
      "https://" +
      state.host +
      (state.host === "github.com"
        ? "/settings/personal-access-tokens/new"
        : "/settings/tokens");
    create.target = "_blank";
    create.rel = "noopener noreferrer";
    const buttons = el("div", "set-buttons");
    buttons.append(save, create);
    input.addEventListener("input", () => {
      acceptWide = false;
      save.textContent = "Check and save";
    });
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      save.disabled = true;
      problem.textContent = "";
      ask(url, "PUT", {
        ...more,
        token: input.value.trim(),
        accept_wide_scopes: acceptWide,
      })
        .then((saved) => {
          showToast(
            saved.identified
              ? "Linked to " + saved.login
              : "Saved, but GitHub could not be asked whose token it is",
          );
          return done();
        })
        .catch((err) => {
          save.disabled = false;
          const wide = err.data && err.data.wide_scopes;
          if (wide) {
            // The next press is the answer to this, and only for this token.
            acceptWide = true;
            save.textContent = "Save it anyway";
            problem.textContent =
              "This token may do more than pebble needs (" +
              wide.join(", ") +
              "). Better make one only for the repositories pebble may use.";
          } else
            problem.textContent = err.data
              ? err.message
              : "Could not save the token";
        });
    });
    form.append(
      input,
      note(
        "Needs read and write for Contents and Pull requests, only for the repositories pebble may use. It is stored encrypted and never shown again.",
      ),
      problem,
      buttons,
    );
    return form;
  }

  function roomy(form) {
    const box = el("div", "set-row");
    form.classList.add("set-text");
    box.append(form);
    return box;
  }

  function renderGithub(root) {
    return ask(GITHUB)
      .then((state) => {
        const parts = state.linked ? [githubLinked(root, state)] : [];
        if (!holds("write")) {
          root.replaceChildren(
            ...parts,
            note("Your account may only read, so you cannot change this."),
          );
          return;
        }
        parts.push(
          el("h3", "", state.linked ? "Replace the token" : "Link your account"),
          state.storage_ready
            ? card(roomy(githubForm(state, () => renderGithub(root))))
            : note("This server cannot store tokens yet. An admin has to set PEBBLE_SECRET_KEY."),
        );
        root.replaceChildren(...parts);
      })
      .catch((err) => {
        root.replaceChildren(
          note(err.data && err.data.error ? err.message : "Could not load this"),
        );
      });
  }

  // ----- Account -----
  function renderAccount(root) {
    root.append(
      card(
        row(sessionStorage.getItem("ts.username") || "Your account", "Your name"),
        row(
          isAdmin() ? "Administrator" : "Member",
          isAdmin()
            ? "You can change settings for everyone."
            : "You can change your own settings.",
        ),
      ),
    );
  }

  /** The right each tab of the administration needs. */
  const RIGHTS = {
    users: "admin.users",
    tokens: "admin.users",
    channels: "admin.users",
    "coding-jobs": "admin.users",
    knowledge: "admin.users",
    "skills-graph": "admin.users",
    schedules: "admin.schedules",
    watches: "admin.watches",
    projects: "project.read",
    personas: "persona.read",
    roles: "admin.roles",
    policies: "admin.policies",
    "prompt-policies": "admin.prompt_policies",
    judge: "admin.judge",
    skills: "admin.skills",
    mcp: "admin.mcp",
    usage: "admin.usage",
    audit: "admin.audit",
    memories: "admin.memories",
    models: "admin.models",
    "node-metadata": "admin.nodes",
    settings: "admin.settings",
    tls: "admin.settings",
  };

  // ----- Administration: the pages of the admin area, by today's rights -----
  const ADMIN = [
    {
      id: "users",
      label: "Users",
      lead: "Who can sign in, and what they may use.",
      icon: "M12.5 8a3.5 3.5 0 1 1-7 0a3.5 3.5 0 1 1 7 0M3 20c0-4 3-6 6-6s6 2 6 6M16 5a3.5 3.5 0 0 1 0 6M18 14c2 1 3 3 3 6",
      tabs: { users: "Users" },
      load: "loadPeople",
    },
    {
      id: "roles",
      label: "Roles",
      lead: "Which rights belong together.",
      icon: "M16 8a4 4 0 1 1-8 0a4 4 0 1 1 8 0M4 21c1-5 4-7 8-7s7 2 8 7",
      tabs: { roles: "Roles" },
      load: "loadRoles",
    },
    {
      id: "tokens",
      label: "API tokens",
      lead: "Access for scripts and other programs.",
      icon: "M12 14a4 4 0 1 1-8 0a4 4 0 1 1 8 0M11 11l8-8M16 6l3 3",
      tabs: { tokens: "API tokens" },
      load: "loadTokens",
    },
    {
      id: "chat-apps",
      label: "Chat apps",
      lead: "Whose Discord or Slack account belongs to whom.",
      icon: "M4 5h16v11H10l-5 4v-4H4z",
      tabs: { channels: "Chat apps" },
      load: "loadChatApps",
    },
    {
      id: "agents",
      label: "Projects, personas, jobs",
      lead: "What agents work on, and as whom.",
      icon: "M7 8h10a3 3 0 0 1 3 3v5a3 3 0 0 1-3 3H7a3 3 0 0 1-3-3v-5a3 3 0 0 1 3-3M12 8V4M9 13v1M15 13v1",
      tabs: {
        projects: "Projects",
        personas: "Personas",
        "coding-jobs": "Coding jobs",
        knowledge: "Knowledge",
      },
      loads: {
        projects: "loadProjects",
        personas: "loadPersonas",
        "coding-jobs": "loadCodingJobs",
        knowledge: "loadKnowledge",
      },
    },
    {
      id: "tools",
      label: "Skills and MCP servers",
      lead: "What agents can do.",
      icon: "M9 3v5M15 3v5M6 8h12v4a6 6 0 0 1-12 0zM12 18v3",
      tabs: { skills: "Skills", "skills-graph": "Map of skills", mcp: "MCP servers" },
      loads: {
        skills: "loadSkills",
        "skills-graph": "loadSkillsMap",
        mcp: "loadMcpServers",
      },
    },
    {
      id: "automation",
      label: "Schedules and watches",
      lead: "What runs by itself.",
      icon: "M20.5 12a8.5 8.5 0 1 1-17 0a8.5 8.5 0 1 1 17 0M12 7v5l3 2",
      tabs: { schedules: "Schedules", watches: "Watches" },
      load: "loadAutomation",
    },
    {
      id: "rules",
      label: "Tool and prompt rules",
      lead: "What is allowed, and what every agent is told.",
      icon: "M6 3h9l4 4v14H6zM9 12h6M9 16h6",
      tabs: { policies: "Tool rules", "prompt-policies": "Prompt rules" },
      loads: { policies: "loadToolRules", "prompt-policies": "loadPromptRules" },
    },
    {
      id: "safety",
      label: "Safety check",
      lead: "How pebble judges a step before it runs.",
      icon: "M12 3l7 3v5c0 5-3 8-7 10-4-2-7-5-7-10V6zM9 12l2 2 4-4",
      tabs: { judge: "Safety check" },
      load: "loadSafety",
    },
    {
      id: "models",
      label: "Models",
      lead: "Which models there are, and what each is used for.",
      icon: "M12 3l8 4.5v9L12 21l-8-4.5v-9zM12 12l8-4.5M12 12v9M12 12L4 7.5",
      tabs: { models: "Models" },
      load: "loadModels",
    },
    {
      id: "activity",
      label: "Usage and activity",
      lead: "What was used, who did what, and what is remembered.",
      icon: "M4 20V10M10 20V4M16 20v-7M21 20H3",
      tabs: { usage: "Usage", audit: "Activity log", memories: "Memories" },
      loads: { usage: "loadUsage", audit: "loadActivity", memories: "loadMemories" },
    },
    {
      id: "server",
      label: "Nodes and server settings",
      lead: "The machines pebble runs on, and how they are set up.",
      icon: "M6 4h12a2 2 0 0 1 2 2v3a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2M6 13h12a2 2 0 0 1 2 2v3a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2v-3a2 2 0 0 1 2-2M8 7.5v0M8 16.5v0",
      tabs: { "node-metadata": "Nodes", settings: "Server settings", tls: "Certificates" },
      loads: {
        "node-metadata": "loadNodes",
        settings: "loadServerSettings",
        tls: "loadCertificates",
      },
    },
  ];

  function rights() {
    return (sessionStorage.getItem("turnstone_permissions") || "").split(",");
  }

  function holds(right) {
    return rights().includes(right);
  }

  function isAdmin() {
    return rights().some((right) => right.startsWith("admin."));
  }

  // Unlike the old menu, unknown rights show nothing.
  function mayOpen(tab) {
    // The server keeps its admin addresses, personas among them, for people who
    // may approve or have an administration right.
    if (tab === "personas" && !holds("approve") && !isAdmin()) return false;
    return Object.hasOwn(RIGHTS, tab) && holds(RIGHTS[tab]);
  }

  function openTabs(entry) {
    return Object.entries(entry.tabs).filter(([tab]) => mayOpen(tab));
  }

  /** One tab of an entry that has several; each has its own address. */
  function tabPage(entry, tab, id = tab) {
    return {
      ...entry,
      id,
      menu: entry.id,
      name: entry.tabs[tab],
      render: (root) => {
        const nav = el("nav", "set-seg set-tabs");
        nav.setAttribute("aria-label", entry.label);
        let current;
        for (const [other, label] of openTabs(entry)) {
          const b = el("button", "", label);
          b.type = "button";
          if (other === tab) {
            b.setAttribute("aria-current", "page");
            current = b;
          }
          b.addEventListener("click", () => {
            window.TS_SHELL.settings.open(other);
            document.querySelector(".set-tabs [aria-current]")?.focus();
          });
          nav.append(b);
        }
        const box = el("div");
        root.append(...(openTabs(entry).length > 1 ? [nav] : []), box);
        // On a phone the row of tabs can be wider than the screen.
        // It has no size before the settings are on the screen.
        queueMicrotask(() => {
          nav.scrollLeft = current.offsetLeft - nav.offsetLeft - 40;
        });
        window[entry.loads[tab]](box);
      },
    };
  }

  function administration() {
    return ADMIN.filter((e) => openTabs(e).length).map((e) =>
      e.loads
        ? tabPage(e, openTabs(e)[0][0], e.id)
        : { ...e, render: (root) => window[e.load](root) },
    );
  }

  // ----- Everybody's pages -----
  const PERSONAL = [
    {
      id: "general",
      label: "General",
      lead: "How pebble looks and behaves for you.",
      icon: "M4 7h10M18 7h2M4 17h2M10 17h10M18 7a2 2 0 1 1-4 0a2 2 0 1 1 4 0M10 17a2 2 0 1 1-4 0a2 2 0 1 1 4 0",
      render: renderGeneral,
      value: () => LOOKS.find(([v]) => v === themeChoice())[1],
    },
    {
      id: "voice",
      label: "Voice",
      lead: "Which voice reads to you. Changes are heard from the next sentence.",
      icon: "M12 3a3 3 0 0 1 3 3v5a3 3 0 0 1-6 0V6a3 3 0 0 1 3-3M5 11a7 7 0 0 0 14 0M12 18v3",
      render: (root) => window.loadVoiceSettings(root, "mine"),
    },
    {
      id: "approvals",
      label: "Approvals",
      lead: "When pebble asks you before it does something.",
      icon: "M12 3l7 3v5c0 5-3 8-7 10-4-2-7-5-7-10V6zM9 12l2 2 4-4",
      render: (root) => window.loadApprovalSettings(root),
      value: () =>
        ask("/v1/api/approval-default").then((s) =>
          s.mode === "auto" ? "Auto" : "Ask",
        ),
    },
    {
      id: "devices",
      label: "Devices",
      lead: "Your Macs and phones with the pebble app.",
      icon: "M5 5h9a2 2 0 0 1 2 2v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2M2 19h12M18.5 9h2a1.500 1.500 0 0 1 1.500 1.500v7a1.500 1.500 0 0 1-1.500 1.500h-2a1.500 1.500 0 0 1-1.500-1.500v-7a1.500 1.500 0 0 1 1.500-1.500",
      render: (root) => window.loadDevices(root),
      value: () =>
        ask("/v1/api/devices").then(
          ({ devices }) =>
            String(devices.filter((d) => d.connected).length || ""),
        ),
    },
    {
      id: "browser-logins",
      label: "Browser logins",
      lead: "Sites the agents' browser stays signed in to for you.",
      icon: "M12 15a4 4 0 1 1-8 0a4 4 0 1 1 8 0M10.800 12.200L20 3M16 7l3 3",
      render: (root) => window.loadBrowserLogins(root),
    },
    {
      id: "github",
      label: "GitHub",
      lead: "pebble pushes your work and opens pull requests in your name.",
      icon: "M8.5 6a2.5 2.5 0 1 1-5 0a2.5 2.5 0 1 1 5 0M8.5 18a2.5 2.5 0 1 1-5 0a2.5 2.5 0 1 1 5 0M20.5 8a2.5 2.5 0 1 1-5 0a2.5 2.5 0 1 1 5 0M6 8.5v7M18 10.5c0 4-6 3-10 5.5",
      render: renderGithub,
      value: () => ask(GITHUB).then((s) => (s.linked ? "Linked" : "")),
    },
    {
      id: "account",
      label: "Account",
      lead: "Who you are signed in as.",
      icon: "M16 8a4 4 0 1 1-8 0a4 4 0 1 1 8 0M4 21c1-5 4-7 8-7s7 2 8 7",
      render: renderAccount,
    },
  ];

  const EVERYONES_VOICES = {
    id: "everyones-voices",
    label: "Voices for everyone",
    lead: "Used by people who choose none.",
    parent: "models",
    render: (root) => window.loadVoiceSettings(root, "everyone"),
  };

  window.TS_SETTINGS = {
    /** Tabs of the old admin area that are pages here now. */
    has: (tab) =>
      PERSONAL.some((p) => p.id === tab) ||
      ADMIN.some(
        (p) => (p.load || p.loads?.[tab]) && tab in p.tabs && mayOpen(tab),
      ),

    groups() {
      const groups = [{ title: "", pages: PERSONAL }];
      const admin = administration();
      // Projects and personas have rights of their own, without any admin right.
      if (admin.length)
        groups.push({
          title: isAdmin() ? "Administration" : "Agents",
          pages: admin,
        });
      return groups;
    },

    /** Also finds an entry by the name of one of its old tabs. */
    find(id) {
      const one = /^(user|role|model|skill|mcp|project|persona|note|safety|memory|tokens|chat-apps|schedule|tool-rule|prompt-rule)-([\w-]+)$/.exec(
        id,
      );
      if (one) {
        const [tab, page] = {
          user: ["users", window.personPage],
          role: ["roles", window.rolePage],
          model: ["models", window.modelPage],
          skill: ["skills", window.skillPage],
          mcp: ["mcp", window.mcpPage],
          project: ["projects", window.projectPage],
          persona: ["personas", window.personaPage],
          note: ["knowledge", window.notePage],
          safety: ["judge", window.safetyPage],
          memory: ["memories", window.memoryPage],
          tokens: ["tokens", window.tokensPage],
          "chat-apps": ["channels", window.chatAppsPage],
          schedule: ["schedules", window.schedulePage],
          "tool-rule": ["policies", window.toolRulePage],
          "prompt-rule": ["prompt-policies", window.promptRulePage],
        }[one[1]];
        return mayOpen(tab) ? page(id, one[2]) : null;
      }
      if (id === EVERYONES_VOICES.id)
        return holds("admin.models") ? EVERYONES_VOICES : null;
      const pages = this.groups().flatMap((g) => g.pages);
      const page =
        pages.find((p) => p.id === id) ||
        pages.find((p) => p.tabs && id in p.tabs && mayOpen(id));
      if (!page) return null;
      return page.loads && id !== page.id ? tabPage(page, id) : page;
    },
  };
})();
