"use strict";
/* Settings, Server settings: what holds for the whole server.  Which there are,
   their limits and their explanations come from the server
   (core/settings_registry.py); here they get a name and a place. */
(function () {
  const {
    el,
    button,
    toggle,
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
  } = window.SettingsUI;
  const SETTINGS = "/v1/api/admin/settings";
  const fail = (err) => showToast(err.message, "error");

  const GROUPS = [
    ["model", "Answers", "Length, thinking, temperature"],
    ["session", "Chats", "Instructions, summaries, how long they are kept"],
    ["tools", "Tools", "Approvals, search, time limits"],
    ["agents", "Coding agents", "Their models, and who may start them"],
    ["coordinator", "Coordinator", "Limits for coordinator chats"],
    ["memory", "Memories", "How many, how long, reminders"],
    ["audio", "Speech", "Hints for speech to text, the voice"],
    ["mcp", "MCP servers", "Where they are listed"],
    ["skills", "Skills", "Where they are found"],
    ["server", "Load", "How many chats at once"],
    ["cluster", "Several nodes", "Limits for all nodes together"],
    ["node", "Share of a node", "How many chats it gets"],
    ["ratelimit", "Limits for requests", "Per address"],
    ["health", "Broken models", "When one counts as broken"],
    ["tls", "Encryption", "Between the nodes, and for the console"],
  ];
  const NAMES = {
    "model.default_alias": "Default model",
    "agents.coder_model_alias": "Model for writing code",
    "agents.dispatch_requires_grant": "Only with an extra right",
    "agents.reviewer_model_alias": "Model for reviews",
    "audio.stt_prompt": "Hint for speech to text",
    "audio.tts_voice": "Voice",
    "cluster.mcp_max_servers": "MCP servers, at most",
    "cluster.node_fan_out_limit": "Requests to nodes at once",
    "coordinator.max_active": "Coordinator chats at once",
    "coordinator.session_jwt_ttl_seconds":
      "Login of a coordinator chat, in seconds",
    "health.failure_threshold": "Failures in a row",
    "mcp.config_path": "File with MCP servers",
    "mcp.registry_url": "Address of the public list",
    "memory.fetch_limit": "Memories looked at",
    "memory.max_content": "Longest memory, in letters",
    "memory.nudge_cooldown": "Seconds between reminders",
    "memory.nudges": "Remind the agent of its memories",
    "memory.relevance_k": "Memories added to a message",
    "model.max_tokens": "Longest answer, in tokens",
    "model.reasoning_effort": "Thinking",
    "model.temperature": "Temperature",
    "node.weight": "Weight",
    "ratelimit.burst": "Extra requests in a burst",
    "ratelimit.enabled": "Limit the requests",
    "ratelimit.requests_per_second": "Requests per second",
    "ratelimit.trusted_proxies": "Trusted proxies",
    "server.max_workstreams": "Open chats on a node",
    "server.workstream_idle_timeout": "Minutes until an unused chat is closed",
    "session.auto_compact_pct": "Sum up when this full",
    "session.compact_max_tokens": "Longest summary, in tokens",
    "session.instructions": "Instructions for every chat",
    "session.retention_days": "Days chats are kept",
    "skills.discovery_url": "Address of the public list",
    "tls.acme_directory": "Certificate service",
    "tls.enabled": "Encrypt between the nodes",
    "tools.agent_max_turns": "Steps of a sub-agent",
    "tools.allow_private_network": "Reach addresses in the own network",
    "tools.auto_approve_requires_full_access":
      "Full access needs an extra right",
    "tools.browser_url": "Address of the browser",
    "tools.rerank_bm25": "Sort found tools and memories by a model",
    "tools.rerank_bm25_threshold": "Lowest score for a memory",
    "tools.rerank_instruction": "Instruction for sorting",
    "tools.rerank_web_search": "Sort web results by a model",
    "tools.search": "Look tools up",
    "tools.search_max_results": "Tools found at once",
    "tools.search_threshold": "Look up from this many tools",
    "tools.searxng_engines": "SearxNG engines",
    "tools.searxng_url": "Address of SearxNG",
    "tools.skip_permissions": "Never ask before a tool runs",
    "tools.timeout": "Seconds a tool may take",
    "tools.truncation": "Longest result of a tool, in letters",
    "tools.web_search_backend": "Web search",
  };
  // The value that takes a protection away, and what that means.
  const DANGER = {
    "tools.skip_permissions": [
      true,
      "When this is on, agents run commands and change files on every node without anybody being asked.",
    ],
    "tools.auto_approve_requires_full_access": [
      false,
      "When this is off, everybody who may start chats can start one that never asks.",
    ],
    "tools.allow_private_network": [
      true,
      "When this is on, agents can reach devices and pages in your own network, once somebody approves it.",
    ],
    "agents.dispatch_requires_grant": [
      false,
      "When this is off, everybody who may start chats can also start coding agents, which use the server's own accounts.",
    ],
  };
  const ALIASES = [
    "model.default_alias",
    "agents.coder_model_alias",
    "agents.reviewer_model_alias",
  ];
  const LONG = [
    "session.instructions",
    "tools.rerank_instruction",
    "audio.stt_prompt",
  ];

  // Chosen elsewhere: the default model and what models are used for, and the
  // safety check.  Nothing reads interface.*: everybody chooses their own look
  // under General.
  const elsewhere = (key) =>
    /^(judge|interface)\./.test(key) ||
    (key === "model.default_alias" && holds("admin.models")) ||
    window.MODEL_ROLE_KEYS.includes(key);

  /** What stands in the field, and how to read it again. */
  function control(s, aliases) {
    const value = s.value ?? "";
    if (s.is_secret) {
      const i = input("password", "", {
        autocomplete: "off",
        placeholder: s.source === "storage" ? "Stored" : "Not set",
      });
      return { i, read: () => i.value };
    }
    const choices = ALIASES.includes(s.key) ? aliases : s.choices;
    if (choices?.length) {
      const i = select(
        "",
        choices.map((c) => [c, c || "As usual"]),
        String(value),
      );
      return { i, read: () => i.value };
    }
    if (s.type !== "int" && s.type !== "float") {
      const long = LONG.includes(s.key);
      const i = input(
        long ? "area" : "text",
        String(value),
        long ? { rows: "4" } : {},
      );
      return { i, read: () => i.value };
    }
    const limits = { step: s.type === "int" ? "1" : "any" };
    if (s.min_value != null) limits.min = String(s.min_value);
    if (s.max_value != null) limits.max = String(s.max_value);
    if (s.default === null) limits.placeholder = "As the model does";
    const i = input("number", String(value), limits);
    const read = () => {
      // Only a few may be empty; that is the same as never set.
      if (!i.value.trim() && !i.validity?.badInput && s.default === null)
        return null;
      const n = Number(i.value);
      if (!i.value.trim() || !Number.isFinite(n))
        throw wrong(i, "Enter a number");
      if (s.type === "int" && !Number.isInteger(n))
        throw wrong(i, "Enter a whole number");
      return n;
    };
    return { i, read };
  }

  const shown = (value) =>
    value === true
      ? "on"
      : value === false
        ? "off"
        : value === "" || value === null || value === undefined
          ? "empty"
          : String(value);

  /** Draws one setting into `box`; `s` may bring a name, a warning and the
      address it is saved at.  After a save only this one is drawn again,
      so that what somebody typed into another one stays. */
  function drawSetting(box, s, aliases) {
    const name = s.name || NAMES[s.key] || s.key;
    const again = (now) => drawSetting(box, { ...s, ...now }, aliases).focus();
    const about = [
      s.description,
      s.restart_required && "Counts after a restart.",
    ]
      .filter(Boolean)
      .join(" · ");
    let row, i, read;
    if (s.type === "bool") {
      const t = toggle(name, about, s.value === true || s.value === "true");
      ({ row, input: i } = t);
      read = () => i.checked;
    } else {
      ({ i, read } = control(s, aliases));
      row = line(name, about, i);
    }
    const before = i.type === "checkbox" ? i.checked : i.value;

    const [bad, warning] = s.danger || DANGER[s.key] || [];
    const isBad = (value) =>
      typeof bad === "function" ? bad(value) : value === bad;
    /** False when somebody thinks better of it. */
    const sure = (value) =>
      !warning || !isBad(value) || window.confirm(warning + " Save it?");
    const danger = el("p", "set-note", warning || "");

    const problem = el("p", "set-note");
    problem.setAttribute("role", "alert");
    const send = (b, method, body) => {
      b.disabled = true;
      return ask(
        (s.url || SETTINGS) + "/" + encodeURIComponent(s.key),
        method,
        body,
      )
        .then((d) => {
          showToast(
            (method === "PUT" ? "Saved" : "Back to the usual value") +
              (s.restart_required ? ". It counts after a restart." : ""),
          );
          again(
            method === "PUT"
              ? { value: d.value, source: "storage" }
              : { value: d.default, source: "default" },
          );
        })
        .catch((err) => {
          b.disabled = false;
          throw err;
        });
    };
    const reset = (b) => send(b, "DELETE");
    const save = button(
      "Save",
      async (b) => {
        problem.textContent = "";
        try {
          pointOut(null, [i]);
          const value = read();
          if (!sure(value)) return;
          if (value !== null) await send(b, "PUT", { value });
          else if (s.source === "storage") await reset(b);
          else again({});
        } catch (err) {
          problem.textContent = err.message;
          pointOut(err, [i]);
        }
      },
      { kind: "main", name },
    );
    const cancel = button("Cancel", () => again({}), { name });
    const usual = button(
      "Back to usual",
      (b) => {
        const what =
          (s.is_secret ? "" : " It is: " + shown(s.default) + ".") +
          (warning && isBad(s.default) ? " " + warning : "");
        if (!window.confirm(`Use the usual value for “${name}”?${what}`))
          return;
        reset(b).catch(fail);
      },
      { name },
    );
    const help = note(s.help || "");
    help.hidden = true;
    const more = button("More about it", () => (help.hidden = !help.hidden), {
      kind: "quiet",
      name,
    });

    const changed = () => {
      const now = i.type === "checkbox" ? i.checked : i.value;
      // Always there to read, and red while the dangerous value is chosen.
      danger.className = "set-note" + (isBad(now) ? " set-danger" : "");
      save.hidden = cancel.hidden = now === before && !i.validity?.badInput;
    };
    changed();
    i.addEventListener("input", changed);
    i.addEventListener("change", changed);

    const buttons = el("div", "set-buttons");
    buttons.append(
      save,
      cancel,
      ...(s.source === "storage" ? [usual] : []),
      ...(s.help ? [more] : []),
      ...webLink("Read more", s.reference_url, name),
    );
    box.replaceChildren(row, danger, problem, help, buttons);
    return i;
  }

  async function loadServerSettings(root) {
    let settings, schema;
    let aliases = [];
    try {
      [{ settings }, { schema }] = await Promise.all([
        ask(SETTINGS),
        ask(SETTINGS + "/schema"),
      ]);
    } catch {
      root.replaceChildren(note("Could not load the server settings"));
      return;
    }
    // Another right than this page's own; without it the names are typed.
    if (holds("admin.models"))
      try {
        const { models } = await ask("/v1/api/admin/model-definitions");
        aliases = models.filter((m) => m.enabled).map((m) => m.alias);
        if (aliases.length) aliases.unshift("");
      } catch {
        // typed, too
      }
    const known = new Map(schema.map((s) => [s.key, s]));
    const all = settings
      .filter((s) => !elsewhere(s.key))
      .map((s) => ({ ...known.get(s.key), ...s }));
    const groups = [...GROUPS];
    for (const { section } of all)
      if (!groups.some(([id]) => id === section))
        groups.push([section, section, ""]);

    const parts = groups.flatMap(([id, label, text]) => {
      const rows = all
        .filter((s) => s.section === id)
        .map((s) => {
          const place = el("div", "set-setting");
          drawSetting(place, s, aliases);
          const words = [NAMES[s.key], s.key, s.description, s.help]
            .join("\n")
            .toLowerCase();
          return { place, words };
        });
      if (!rows.length) return [];
      const { box } = fold(label, text, ...rows.map((r) => r.place));
      return [{ box, rows }];
    });

    const search = input("search", "", {
      placeholder: "Search",
      "aria-label": "Search server settings",
    });
    const nothing = note("Nothing found");
    nothing.hidden = true;
    search.addEventListener("input", () => {
      const wanted = search.value.trim().toLowerCase();
      for (const { box, rows } of parts) {
        for (const r of rows) r.place.hidden = !r.words.includes(wanted);
        box.hidden = rows.every((r) => r.place.hidden);
        box.open = Boolean(wanted) && !box.hidden;
      }
      nothing.hidden = parts.some((p) => !p.box.hidden);
    });
    const tools = el("div", "set-tools");
    tools.append(search);
    root.replaceChildren(
      tools,
      note(
        "Which model is used for what is chosen under Models, and how steps are judged under Safety check.",
      ),
      ...parts.map((p) => p.box),
      nothing,
    );
  }

  window.SettingsUI.drawSetting = drawSetting;
  window.loadServerSettings = loadServerSettings;
})();
