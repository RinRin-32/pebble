"use strict";
/* Settings, MCP servers: the list, one page per server, and adding one by
   hand, from the public list or from the settings of another program. */
(function () {
  const {
    el,
    card,
    row,
    button,
    link,
    toggle,
    saving,
    note,
    select,
    input,
    line,
    wrong,
    pointOut,
    ask,
  } = window.SettingsUI;
  const SERVERS = "/v1/api/admin/mcp-servers";
  const REGISTRY = "/v1/api/admin/mcp-registry";
  const settings = () => window.TS_SHELL.settings;
  const at = (what) => SERVERS + "/" + encodeURIComponent(what);
  const back = () => settings().open("mcp");
  const many = (n, word) => n + " " + word + (n === 1 ? "" : "s");

  // Who one is for the server.
  const SIGN_INS = [
    ["static", "The same headers for everybody"],
    ["none", "None"],
    ["oauth_user", "Everybody with their own account"],
    ["oauth_obo", "With the single sign-on of pebble"],
  ];
  const personal = (s) => ["oauth_user", "oauth_obo"].includes(s.auth_type);
  const isFixed = (s) => s.source === "config";

  /** Servers from the config file have no id, and names may hold dots. */
  function pageOf(s) {
    if (s.server_id) return "mcp-" + s.server_id;
    const bytes = [...new TextEncoder().encode(s.name)];
    return (
      "mcp-file-" + bytes.map((b) => b.toString(16).padStart(2, "0")).join("")
    );
  }

  function parsed(text, usual) {
    try {
      return JSON.parse(text || "") ?? usual;
    } catch {
      return usual;
    }
  }

  async function servers() {
    return (await ask(SERVERS)).servers;
  }

  /** What one server gives, and how it goes, in a few words. */
  function condition(s) {
    if (!s.enabled) return "Switched off";
    const nodes = Object.values(s.status || {});
    const on = nodes.filter((n) => n.connected);
    const bad = nodes.some((n) => n.has_error);
    if (on.length)
      return (
        "Connected, " +
        gives(on.reduce((a, b) => ((b.tools || 0) > (a.tools || 0) ? b : a))) +
        (bad ? ", but not on every node" : "")
      );
    if (bad) return "Does not work";
    return idle(s);
  }

  const idle = (s) =>
    personal(s) ? "Connects when somebody uses it" : "Not connected";

  function gives(n) {
    return [
      many(n.tools || 0, "tool"),
      n.resources && many(n.resources, "resource"),
      n.prompts && many(n.prompts, "prompt"),
    ]
      .filter(Boolean)
      .join(", ");
  }

  // ----- the list -----
  let imported = false; // the only change the nodes are not told by themselves

  /** Names the nodes that did not do it. */
  async function onNodes(url, done) {
    const { results = {} } = await ask(url, "POST");
    if (!Object.keys(results).length) throw new Error("No node answered");
    const bad = Object.keys(results).filter(
      (n) => results[n].error || results[n].status === "error",
    );
    if (bad.length) throw new Error("This did not work on " + bad.join(", "));
    const busy = Object.keys(results).filter(
      (n) => results[n].status === "skipped",
    );
    if (busy.length)
      throw new Error("Busy with it already: " + busy.join(", "));
    showToast(done);
  }

  function nodesRow(again) {
    return row(
      imported
        ? "The nodes do not have the new servers yet"
        : "Send to the nodes",
      "All nodes read the list again and connect.",
      [
        button(
          "Send",
          (b) => {
            b.disabled = true;
            onNodes(SERVERS + "/reload", "All nodes have it")
              .then(() => (imported = false))
              .catch((err) => showToast(err.message, "error"))
              .finally(again);
          },
          { kind: imported ? "main" : "", name: "to the nodes" },
        ),
      ],
    );
  }

  async function loadMcpServers(root) {
    let all;
    try {
      all = await servers();
    } catch {
      root.replaceChildren(note("Could not load the MCP servers"));
      return;
    }
    const again = () => loadMcpServers(root);
    const tools = el("div", "set-tools");
    tools.append(
      button("Add a server", () => settings().open("mcp-new"), {
        kind: "main",
      }),
      button("Find one", () => settings().open("mcp-find")),
      button("Import", () => settings().open("mcp-import")),
    );
    const rows = all.map((s) =>
      link(
        s.name,
        [
          condition(s),
          isFixed(s) && "from the server's config file",
          s.registry_name && "from the public list",
        ]
          .filter(Boolean)
          .join(", "),
        () => settings().open(pageOf(s)),
      ),
    );
    root.replaceChildren(
      ...(imported ? [card(nodesRow(again)), el("h3", "", "All servers")] : []),
      tools,
      rows.length ? card(...rows) : note("There is no MCP server yet"),
      ...(imported ? [] : [el("h3", "", "In general"), card(nodesRow(again))]),
    );
  }

  // ----- one server -----
  /** A button that asks the server for something and shows it again. */
  function act(label, url, done, again, options = {}) {
    return button(
      label,
      (b) => {
        if (options.question && !window.confirm(options.question)) return;
        b.disabled = true;
        const work = options.nodes
          ? onNodes(url, done)
          : ask(url, "POST").then(() => showToast(done));
        work.catch((err) => showToast(err.message, "error")).finally(again);
      },
      options,
    );
  }

  /** How it goes on each node, and what can be done about it. */
  function stateCard(s, again) {
    const nodes = Object.entries(s.status || {});
    const rows = nodes.length
      ? nodes.map(([node, n]) =>
          row(
            node,
            [
              n.connected && "Connected, " + gives(n),
              n.has_error && "Does not work",
            ]
              .filter(Boolean)
              .join(". ") || idle(s),
          ),
        )
      : [row(condition(s), "")];
    rows.push(
      row("Read its tools again", "", [
        act("Read", at(s.name) + "/refresh", "Tools read again", again, {
          nodes: true,
        }),
      ]),
      row("Connect again", "", [
        act("Connect", at(s.name) + "/reconnect", "Connected again", again, {
          nodes: true,
        }),
      ]),
    );
    if (s.auth_type === "oauth_user")
      rows.push(
        row("Your own account there", "Opens the sign-in in a new window.", [
          button("Sign in ↗", () => {
            const where = new URLSearchParams({
              server: s.name,
              return_url: window.location.href,
            });
            window.open(
              "/v1/api/mcp/oauth/start?" + where,
              "_blank",
              "noopener",
            );
          }),
        ]),
      );
    const people = s.consented_users_count || 0;
    if (people && s.auth_type === "oauth_user")
      rows.push(
        row(
          many(people, "account") + " linked",
          "Once taken back, everybody has to sign in there again.",
          [
            act(
              "Take back",
              at(s.name) + "/bulk-revoke",
              "Links taken back",
              again,
              {
                kind: "bad",
                question:
                  "Take back all " +
                  people +
                  " links to " +
                  s.name +
                  "? Everybody has to sign in there again. The tokens end by themselves on the other side.",
              },
            ),
          ],
        ),
      );
    if (people && s.auth_type === "oauth_obo")
      rows.push(
        row(
          "Access kept for " + (people === 1 ? "1 person" : people + " people"),
          "Forgetting it makes pebble ask for it anew. It does not lock anybody out.",
          [
            act("Forget", at(s.name) + "/bulk-revoke", "Forgotten", again, {
              kind: "bad",
              question:
                "Forget the access kept for " +
                s.name +
                "? People get it again at the next use. To lock somebody out, take their access away at your sign-in provider.",
            }),
          ],
        ),
      );
    return card(...rows);
  }

  function originCard(s) {
    const meta =
      typeof s.registry_meta === "string"
        ? parsed(s.registry_meta, {})
        : s.registry_meta || {};
    return card(
      row(
        s.registry_name,
        [
          s.registry_version && "Version " + s.registry_version,
          meta.description,
        ]
          .filter(Boolean)
          .join(". "),
        webLink("Website", meta.website_url),
      ),
    );
  }

  /** A link to the web, only for real web addresses. */
  function webLink(text, address, name = "") {
    if (!/^https?:\/\//i.test(address || "")) return [];
    const a = el("a", "set-btn", text + " ↗");
    a.href = address;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    if (name) a.setAttribute("aria-label", text + ": " + name);
    return [a];
  }

  async function renderServer(root, page) {
    const state = el("div");
    let waits = 0;
    const load = async () => {
      const s = (await servers()).find((one) => pageOf(one) === page);
      if (!s) return null;
      state.replaceChildren(el("h3", "", "How it goes"), stateCard(s, again));
      // One that was just added needs a moment.
      const known = Object.values(s.status || {}).some(
        (n) => n.connected || n.has_error,
      );
      if (s.enabled && !known && !personal(s) && waits++ < 3)
        setTimeout(() => state.isConnected && again(), 3000);
      return s;
    };
    const again = () =>
      load().catch(() => showToast("Could not load this server", "error"));
    let s;
    try {
      s = await load();
    } catch {
      root.replaceChildren(note("Could not load this server"));
      return;
    }
    if (!s) {
      root.replaceChildren(note("This server is not there any more"));
      return;
    }
    settings().describe(page, {
      label: s.name,
      lead: isFixed(s)
        ? "From the server's config file, and only changed there."
        : "",
    });
    const origin = s.registry_name
      ? [el("h3", "", "From the public list"), originCard(s)]
      : [];
    if (isFixed(s)) {
      root.replaceChildren(
        state,
        el("h3", "", "What it is"),
        card(
          s.transport === "stdio"
            ? row("Command", [s.command, ...parsed(s.args, [])].join(" "))
            : row("Address", s.url),
        ),
      );
      return;
    }
    root.replaceChildren(
      state,
      ...origin,
      el("h3", "", "What it is"),
      ...form(s),
      el("h3", "", "Delete"),
      card(
        row("Delete this server", "Agents can no longer use its tools.", [
          button(
            "Delete",
            (b) => {
              if (!window.confirm("Delete the server " + s.name + "?")) return;
              b.disabled = true;
              ask(at(s.server_id), "DELETE")
                .then(() => {
                  showToast("Server deleted");
                  back();
                })
                .catch((err) => {
                  b.disabled = false;
                  showToast(err.message, "error");
                });
            },
            { kind: "bad" },
          ),
        ]),
      ),
    );
  }

  // ----- the form -----
  const HIDDEN = "***"; // how the server sends a value it keeps to itself

  /** Names with values, one per line.  The values are secrets: they are shown
      only on request, and sent only when something was changed. */
  function pairs(label, about, mark, example, stored, reveal) {
    const text = (values) =>
      Object.entries(values)
        .map(([k, v]) => k + mark + (mark === ":" ? " " : "") + v)
        .join("\n");
    const area = input("area", text(stored), {
      rows: "3",
      spellcheck: "false",
      autocapitalize: "none",
      placeholder: example,
    });
    let before = area.value;
    const box = line(label, about, area);
    if (before) {
      const show = button(
        "Show the values",
        (b) => {
          b.disabled = true;
          reveal()
            .then((real) => {
              if (area.value === before) area.value = before = text(real);
              else area.value = text(filled(read(), real));
              b.hidden = true;
            })
            .catch(() => {
              b.disabled = false;
              showToast("Could not load the values", "error");
            });
        },
        { name: label },
      );
      box.append(show);
    }
    function read() {
      const values = {};
      for (const one of area.value.split("\n")) {
        const i = one.indexOf(mark);
        if (i > 0) values[one.slice(0, i).trim()] = one.slice(i + 1).trim();
        else if (one.trim())
          throw wrong(area, label + ": one name" + mark + "value per line");
      }
      return values;
    }
    const filled = (values, real) =>
      Object.fromEntries(
        Object.entries(values).map(([k, v]) => [
          k,
          v === HIDDEN && k in real ? real[k] : v,
        ]),
      );
    return {
      box,
      area,
      /** The values to send, or undefined when they are as before. */
      async value() {
        if (area.value === before) return undefined;
        const values = read();
        if (!Object.values(values).includes(HIDDEN)) return values;
        const all = filled(values, await reveal());
        const open = Object.keys(all).find((k) => all[k] === HIDDEN);
        if (open) throw wrong(area, "Write the value of " + open);
        return all;
      },
    };
  }

  function form(s) {
    const id = s.server_id || "";
    const plain = {
      autocomplete: "off",
      autocapitalize: "none",
      spellcheck: "false",
    };
    const reveal = (key) => () =>
      ask(at(id) + "?reveal=true").then((real) => parsed(real[key], {}));

    const name = input("text", s.name || "", { ...plain, maxlength: "64" });
    const transport = select(
      "Where it runs",
      [
        ["stdio", "On the nodes, as a program"],
        ["streamable-http", "Somewhere else, at an address"],
      ],
      s.transport || "stdio",
      draw,
    );
    const command = input("text", s.command || "", {
      ...plain,
      placeholder: "npx",
    });
    const args = input("area", parsed(s.args, []).join("\n"), {
      ...plain,
      rows: "3",
      placeholder: "-y\n@modelcontextprotocol/server-filesystem\n/tmp",
    });
    const argsBefore = args.value;
    const env = pairs(
      "Environment",
      "One NAME=value per line, for example its key.",
      "=",
      "API_KEY=…",
      parsed(s.env, {}),
      reveal("env"),
    );
    const address = input("text", s.url || "", {
      ...plain,
      inputmode: "url",
      placeholder: "https://…",
    });
    const headers = pairs(
      "Headers",
      "One name: value per line.",
      ":",
      "Authorization: Bearer …",
      parsed(s.headers, {}),
      reveal("headers"),
    );
    // A program on the nodes gets its key from the environment.
    const kindOfSignIn = () =>
      transport.value === "stdio" && personal({ auth_type: signIn.value })
        ? "static"
        : signIn.value;
    const signIn = select(
      "Sign-in there",
      SIGN_INS,
      s.auth_type || "static",
      (type) => {
        // These two mean something else for each kind, so they do not move along.
        const stored = type === (s.auth_type || "static");
        audience.value =
          (stored && s.oauth_audience) ||
          (type === "oauth_user" ? address.value.trim() : "");
        scopes.value = (stored && s.oauth_scopes) || "";
        draw();
      },
    );
    const provider = input("text", s.oauth_authorization_server_url || "", {
      ...plain,
      inputmode: "url",
      placeholder: "https://auth.example.com",
    });
    const registration = select(
      "How pebble is known there",
      [
        ["preregistered", "By an ID I got there"],
        ["dcr", "It introduces itself"],
      ],
      s.oauth_registration_mode || "preregistered",
    );
    const client = input("text", s.oauth_client_id || "", plain);
    const secret = input("password", "", {
      autocomplete: "new-password",
      placeholder: s.oauth_client_secret_ct ? "Stored" : "",
    });
    const scopes = input("text", s.oauth_scopes || "", {
      ...plain,
      placeholder: "openid profile",
    });
    const audience = input("text", s.oauth_audience || "", {
      ...plain,
      placeholder: "https://mcp.example.com",
    });
    address.addEventListener("blur", () => {
      if (signIn.value === "oauth_user" && !audience.value.trim())
        audience.value = address.value.trim();
    });
    const never = toggle(
      "Run its tools without asking",
      "For everybody, also for tools it gets later.",
      Boolean(s.auto_approve),
    );
    const on = toggle("Switched on", "", s.enabled !== false);

    const local = [
      line("Command", "", command),
      line("Arguments", "One per line.", args),
      env.box,
    ];
    const addressRow = line("Address", "", address);
    const signInRow = line("Sign-in there", "", signIn);
    const own = [
      line(
        "Address of the sign-in",
        "Only if pebble does not find it by itself.",
        provider,
      ),
      line("How pebble is known there", "", registration),
      line("Client ID", "", client),
      line(
        "Client secret",
        "Never shown again." +
          (s.oauth_client_secret_ct ? " Empty keeps the stored one." : ""),
        secret,
      ),
    ];
    const scopesRow = line("Scopes", "Separated by spaces.", scopes);
    const audienceRow = line(
      "Audience",
      "Whom the access is for. With own accounts the address of the server, with the single sign-on its name at your sign-in provider.",
      audience,
    );

    function draw() {
      const remote = transport.value !== "stdio";
      const type = kindOfSignIn();
      for (const r of local) r.hidden = remote;
      addressRow.hidden = signInRow.hidden = !remote;
      headers.box.hidden = !remote || type !== "static";
      for (const r of own) r.hidden = type !== "oauth_user";
      scopesRow.hidden = audienceRow.hidden = !personal({ auth_type: type });
    }

    const inputs = [name, command, env.area, address, headers.area, audience];
    async function collect() {
      const called = name.value.trim();
      if (!called) throw wrong(name, "A name is needed");
      if (!/^[a-zA-Z0-9._-]+$/.test(called) || called.includes("__"))
        throw wrong(
          name,
          "The name may have letters, digits and . _ - only, and no __",
        );
      const type = kindOfSignIn();
      const body = {
        name: called,
        transport: transport.value,
        auto_approve: never.input.checked,
        enabled: on.input.checked,
        auth_type: type,
      };
      if (transport.value === "stdio") {
        body.command = command.value.trim();
        if (!body.command) throw wrong(command, "Which program is it?");
        if (!id || args.value !== argsBefore)
          body.args = args.value
            .split("\n")
            .map((a) => a.trim())
            .filter(Boolean);
        const values = await env.value();
        if (values) body.env = values;
      } else {
        body.url = address.value.trim();
        if (!body.url) throw wrong(address, "An address is needed");
        // Headers for everybody must not stay behind another kind of sign-in.
        const values = type === "static" ? await headers.value() : {};
        if (values) body.headers = values;
      }
      if (type === "oauth_user") {
        body.oauth_authorization_server_url = provider.value.trim();
        body.oauth_registration_mode = registration.value;
        body.oauth_client_id = client.value.trim();
        if (secret.value) body.oauth_client_secret = secret.value;
      }
      if (personal({ auth_type: type })) {
        body.oauth_scopes = scopes.value.trim();
        body.oauth_audience = audience.value.trim();
        if (type === "oauth_obo" && !body.oauth_audience)
          throw wrong(audience, "An audience is needed for the single sign-on");
      }
      return body;
    }

    async function save() {
      let body;
      try {
        body = await collect();
        pointOut(null, inputs);
      } catch (err) {
        pointOut(err, inputs);
        throw err;
      }
      await ask(id ? at(id) : SERVERS, id ? "PUT" : "POST", body);
      showToast(id ? "Server saved" : "Server added");
      back();
    }

    draw();
    return [
      card(
        line("Name", "Its tools carry this name.", name),
        line("Where it runs", "", transport),
        ...local,
        addressRow,
        signInRow,
        headers.box,
        ...own,
        scopesRow,
        audienceRow,
        never.row,
        on.row,
      ),
      ...saving(id ? "Save" : "Add", save, back),
    ];
  }

  // ----- from another program -----
  function renderImport(root) {
    const area = input("area", "", {
      rows: "10",
      spellcheck: "false",
      autocapitalize: "none",
      placeholder:
        '{"mcpServers": {"files": {"command": "npx", "args": ["-y", "…"]}}}',
    });
    const result = el("div");
    result.setAttribute("role", "status");
    const save = async () => {
      let config;
      try {
        config = JSON.parse(area.value);
      } catch {
        config = null;
      }
      const ok =
        config && config.mcpServers && typeof config.mcpServers === "object";
      const problem = ok
        ? null
        : wrong(area, 'This is no JSON with "mcpServers" in it');
      pointOut(problem, [area]);
      if (problem) throw problem;
      const done = await ask(SERVERS + "/import", "POST", { config });
      if (done.imported.length) imported = true;
      result.replaceChildren(
        ...[
          "Added: " + (done.imported.join(", ") || "none"),
          done.skipped.length &&
            "There already, left as they are: " + done.skipped.join(", "),
          ...done.errors.map((e) => "Not added: " + e),
        ]
          .filter(Boolean)
          .map((text) => note(text)),
      );
    };
    root.replaceChildren(
      card(
        line(
          "The other program's settings",
          "JSON as Claude Desktop, VS Code or Cursor keep it.",
          area,
        ),
      ),
      result,
      ...saving("Import", save, back),
    );
  }

  // ----- the public list -----
  const RUNNERS = { npm: "npx", pypi: "uvx" };
  const KINDS = [
    ["", "All kinds"],
    ["remote", "Runs somewhere else"],
    ["npm", "Program from npm"],
    ["pypi", "Program from PyPI"],
  ];
  /** The packages pebble can run, each with its place in the list. */
  const programsOf = (found) =>
    (found.packages || [])
      .map((p, index) => ({ ...p, index }))
      .filter((p) => RUNNERS[p.registry_type] && !p.problem);
  const kindsOf = (found) => [
    ...(found.remotes?.length ? ["remote"] : []),
    ...programsOf(found).map((p) => p.registry_type),
  ];
  const titleOf = (found) => found.title || found.name;

  function renderFind(root) {
    const search = input("search", "", {
      placeholder: "Search",
      "aria-label": "Search the public list",
    });
    const kind = select("Kind", KINDS, "", draw);
    const results = el("div");
    const count = note("");
    count.setAttribute("role", "status");
    const more = button("Show more", () => load(true));
    let all = [];
    let without = 0; // found, but pebble cannot start them
    let next = null;
    let asked = "";
    let turn = 0;

    function draw() {
      const fit = all.filter(
        (f) => !kind.value || kindsOf(f).includes(kind.value),
      );
      results.replaceChildren(
        ...(fit.length ? [card(...fit.flatMap(offer))] : []),
      );
      more.hidden = !next;
      count.textContent = fit.length
        ? fit.length + (kind.value ? " of " + all.length : "") + " shown"
        : "Nothing found";
      if (without)
        count.textContent +=
          ". Left out: " + without + " that pebble cannot start from here";
    }

    async function load(further) {
      const mine = ++turn;
      if (!further) asked = search.value.trim();
      const which = new URLSearchParams({ limit: "20" });
      if (asked) which.set("search", asked);
      if (further) which.set("cursor", next);
      count.textContent = "Searching…";
      more.disabled = true;
      try {
        const found = await ask(REGISTRY + "/search?" + which);
        if (mine !== turn) return;
        const usable = found.servers.filter(
          (f) => f.installed || kindsOf(f).length,
        );
        all = further ? [...all, ...usable] : usable;
        without =
          (further ? without : 0) + found.servers.length - usable.length;
        next = found.next_cursor || null;
        draw();
      } catch (err) {
        if (mine === turn) count.textContent = err.message;
      } finally {
        if (mine === turn) more.disabled = false;
      }
    }

    const bar = el("form", "set-tools");
    const go = button("Search", () => load(false));
    bar.addEventListener("submit", (e) => {
      e.preventDefault();
      load(false);
    });
    bar.append(search, kind, go);
    root.replaceChildren(
      note(
        "Anybody can put a server on this list, and nobody of pebble has checked them. Look at the source before you add one.",
      ),
      bar,
      results,
      count,
      more,
    );
    load(false);
  }

  /** One server of the public list, and the questions it asks below it. */
  function offer(found) {
    const panel = el("div", "set-panel");
    panel.hidden = true;
    const controls = webLink(
      "Source",
      (found.repository || {}).url,
      titleOf(found),
    );
    if (found.installed)
      controls.push(
        button(
          "Open",
          () => settings().open("mcp-" + found.installed_server_id),
          {
            name: titleOf(found),
          },
        ),
      );
    else
      controls.push(
        button(
          "Add",
          (b) => {
            const questions = questionsOf(found);
            if (!questions) {
              b.disabled = true;
              install(found, "remote", 0, {})
                .catch((err) => showToast(err.message, "error"))
                .finally(() => (b.disabled = false));
              return;
            }
            panel.hidden = !panel.hidden;
            b.setAttribute("aria-expanded", String(!panel.hidden));
            panel.replaceChildren(
              ...(panel.hidden
                ? []
                : installForm(found, () => {
                    panel.hidden = true;
                    b.focus();
                  })),
            );
          },
          { name: titleOf(found) },
        ),
      );
    const about = [
      found.description,
      [...new Set(kindsOf(found))]
        .map((k) => (KINDS.find(([v]) => v === k) || [k, k])[1])
        .join(", "),
      found.version && "version " + found.version,
      found.update_available &&
        "you have " +
          found.installed_version +
          "; for the new one delete it and add it again",
    ];
    return [
      row(titleOf(found), about.filter(Boolean).join(" · "), controls, true),
      panel,
    ];
  }

  /** False: it runs elsewhere and needs to know nothing. */
  function questionsOf(found) {
    if (programsOf(found).length) return true;
    const [remote] = found.remotes;
    return [
      ...(remote.headers || []),
      ...Object.values(remote.variables || {}),
    ].some((q) => q.is_required);
  }

  function installForm(found, close) {
    const sources = [
      ...(found.remotes?.length ? [["remote", "Somewhere else"]] : []),
      ...programsOf(found).map((p) => [
        "package-" + p.index,
        "On the nodes: " + p.registry_type + " " + p.identifier,
      ]),
    ];
    const fields = el("div", "set-form");
    let asks = [];
    const source = select("Where it runs", sources, sources[0][0], draw);

    function draw() {
      const at = source.value === "remote" ? -1 : Number(source.value.slice(8));
      const pack = (found.packages || [])[at];
      const remote = at < 0 ? found.remotes[0] : {};
      asks = [
        ...Object.entries(remote.variables || {}).map(([name, q]) => ({
          ...q,
          name,
          goes: "variables",
        })),
        ...(remote.headers || []).map((q) => ({ ...q, goes: "headers" })),
        ...(pack?.environment_variables || []).map((q) => ({
          ...q,
          goes: "env",
        })),
      ].map((q) => {
        const label = q.name + (q.is_required ? "" : ", if you like");
        const usual = q.goes === "headers" ? "" : q.default || "";
        const control = q.choices?.length
          ? select(
              label,
              [
                ...(q.is_required ? [] : [["", "None"]]),
                ...q.choices.map((c) => [c, c]),
              ],
              q.choices.includes(usual)
                ? usual
                : q.is_required
                  ? q.choices[0]
                  : "",
            )
          : input(q.is_secret ? "password" : "text", usual, {
              autocomplete: q.is_secret ? "new-password" : "off",
              autocapitalize: "none",
              spellcheck: "false",
            });
        return { ...q, label, control };
      });
      fields.replaceChildren(
        ...(pack
          ? [
              note(
                "This downloads " +
                  pack.identifier +
                  (pack.version ? " " + pack.version : "") +
                  " and runs it with " +
                  RUNNERS[pack.registry_type] +
                  " on all nodes. Only add it if you trust where it comes from.",
              ),
            ]
          : []),
        ...asks.map((q) => {
          const box = el("label", "set-field");
          box.append(el("span", "", q.label), q.control);
          if (q.description) box.append(el("small", "set-note", q.description));
          return box;
        }),
      );
    }

    const save = () => {
      const missing = asks.find((q) => q.is_required && !q.control.value);
      const problem =
        missing && wrong(missing.control, missing.name + " is needed");
      pointOut(
        problem,
        asks.map((q) => q.control),
      );
      if (problem) throw problem;
      const values = { variables: {}, headers: {}, env: {} };
      for (const q of asks)
        if (q.control.value || q.goes === "variables")
          values[q.goes][q.name] = q.control.value;
      const isRemote = source.value === "remote";
      return install(
        found,
        isRemote ? "remote" : "package",
        isRemote ? 0 : Number(source.value.slice(8)),
        values,
      );
    };
    draw();
    return [
      ...(sources.length > 1 ? [source] : []),
      fields,
      ...saving("Add", save, close),
    ];
  }

  async function install(
    found,
    source,
    index,
    { variables = {}, headers = {}, env = {} },
  ) {
    const s = await ask(REGISTRY + "/install", "POST", {
      registry_name: found.name,
      version: found.version, // the one shown, no other
      source,
      index,
      variables,
      env,
      headers,
    });
    showToast(s.name + " is added");
    settings().open("mcp-" + s.server_id);
  }

  // ----- the pages -----
  const OWN = {
    new: ["New MCP server", "", (root) => root.replaceChildren(...form({}))],
    find: [
      "Find an MCP server",
      "In the public list of MCP servers.",
      renderFind,
    ],
    import: [
      "Import MCP servers",
      "From the settings of another program.",
      renderImport,
    ],
  };

  window.loadMcpServers = loadMcpServers;
  window.mcpPage = (page, id) => {
    const [label, lead, render] = OWN[id] || [
      "MCP server",
      "",
      (root) => renderServer(root, page),
    ];
    return { id: page, label, lead, parent: "mcp", menu: "tools", render };
  };
})();
