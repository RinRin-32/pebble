"use strict";
/* Settings, Usage and activity: what models were used for, the log of who did
   what, and what agents remember. */
(function () {
  const { el, card, row, button, link, radios, note, select, input, ask } =
    window.SettingsUI;
  const settings = () => window.TS_SHELL.settings;
  const number = (n) => (n || 0).toLocaleString();
  const many = (n, one, more = one + "s") =>
    number(n) + " " + (n === 1 ? one : more);
  const query = (values) =>
    "?" +
    new URLSearchParams(Object.entries(values).filter(([, value]) => value));

  /** Runs `load` and shows what it gives, unless something newer was asked for
      in the meantime. */
  function latest(box, problem) {
    let turn = 0;
    return async (load) => {
      const mine = ++turn;
      let parts;
      try {
        parts = await load();
      } catch {
        parts = [note(problem)];
      }
      if (mine === turn) box.replaceChildren(...parts);
    };
  }

  function choice(label, choices, chosen, onChange) {
    const box = el("div", "set-seg");
    box.setAttribute("role", "radiogroup");
    box.setAttribute("aria-label", label);
    box.append(...radios(label, choices, chosen, onChange));
    return box;
  }

  // ----- usage -----
  const DAY = 24 * 60 * 60 * 1000;
  const tokensOf = (u) => (u.prompt_tokens || 0) + (u.completion_tokens || 0);

  function loadUsage(root) {
    let days = "7";
    let by = "day";
    const box = el("div");
    const show = latest(box, "Could not load the usage");
    const draw = () =>
      show(async () => {
        const since = new Date(Date.now() - Number(days) * DAY)
          .toISOString()
          .slice(0, 19);
        const { summary, breakdown } = await ask(
          "/v1/api/admin/usage" + query({ since, group_by: by }),
        );
        const all = summary[0] || {};
        if (!breakdown.length) return [note("Nothing was used in this time")];
        const most = Math.max(...breakdown.map(tokensOf)) || 1;
        const bars = breakdown.map((u) => {
          const name =
            u.key || (by === "user" ? "Nobody in particular" : "Not known");
          const r = row(name, many(tokensOf(u), "token"));
          const bar = el("span", "set-amount");
          bar.style.width = (tokensOf(u) / most) * 100 + "%";
          r.firstChild.append(bar);
          return r;
        });
        return [
          card(
            row(
              many(tokensOf(all), "token"),
              `${number(all.prompt_tokens)} sent to models, ${number(all.completion_tokens)} written by them`,
            ),
            row(many(all.tool_calls_count || 0, "step") + " with tools", ""),
            row(
              many(all.cache_read_tokens || 0, "token") + " from the cache",
              number(all.cache_creation_tokens) + " put into it",
            ),
          ),
          el(
            "h3",
            "",
            { day: "Each day", model: "Each model", user: "Each person" }[by],
          ),
          card(...bars),
        ];
      });
    const tools = el("div", "set-tools");
    tools.append(
      choice(
        "Time",
        [
          ["1", "24 hours"],
          ["7", "7 days"],
          ["30", "30 days"],
        ],
        days,
        (value) => {
          days = value;
          draw();
        },
      ),
      choice(
        "Split by",
        [
          ["day", "Days"],
          ["model", "Models"],
          ["user", "People"],
        ],
        by,
        (value) => {
          by = value;
          draw();
        },
      ),
    );
    root.replaceChildren(tools, box);
    return draw();
  }

  // ----- the log -----
  // A test holds these against what the server writes down.
  const ACTIONS = {
    "user.create": "Added a user",
    "user.delete": "Deleted a user",
    "user.models.set": "Changed somebody's models",
    "user.personas.set": "Changed somebody's personas",
    "user.capabilities.set": "Changed somebody's extra rights",
    "user.tts.set": "Changed somebody's voices",
    "user.approval_mode_default.set": "Changed when pebble asks them",
    "user.git.linked": "Linked GitHub",
    "user.git.unlinked": "Unlinked GitHub",
    "user.git.link_refused": "GitHub token refused",
    "user.git.wide_scope_accepted": "Accepted a GitHub token with many rights",
    "oidc_identity.delete": "Unlinked a single sign-on",
    "org.update": "Changed the organization",
    "role.create": "Added a role",
    "role.update": "Changed a role",
    "role.delete": "Deleted a role",
    "role.assign": "Gave somebody a role",
    "role.unassign": "Took a role from somebody",
    "role.overrides.set": "Changed the rights of a built-in role",
    "token.create": "Made an API token",
    "token.revoke": "Took back an API token",
    "channel.link": "Linked a chat app",
    "channel.unlink": "Unlinked a chat app",
    "workstream.created": "Started a chat",
    "workstream.opened": "Opened a chat again",
    "workstream.closed": "Closed a chat",
    "workstream.deleted": "Deleted a chat",
    "workstream.approval_mode.set": "Changed when a chat asks",
    "workstream.full_access.arm": "Switched full access on",
    "workstream.full_access.disarm": "Switched full access off",
    "conversation.retry": "Had an answer written again",
    "conversation.rewind": "Went back in a chat",
    "coordinator.create": "Started a coordinator chat",
    "coordinator.cancel": "Stopped a coordinator",
    "coordinator.close": "Closed a coordinator chat",
    "tool.auto_approved": "Step ran without asking",
    "device.act": "Did something on a device",
    "device.refused": "Refused on a device",
    "policy.create": "Added a tool rule",
    "policy.update": "Changed a tool rule",
    "policy.delete": "Deleted a tool rule",
    "prompt_policy.create": "Added a prompt rule",
    "prompt_policy.update": "Changed a prompt rule",
    "prompt_policy.delete": "Deleted a prompt rule",
    "heuristic_rule.create": "Added a safety rule",
    "heuristic_rule.update": "Changed a safety rule",
    "heuristic_rule.delete": "Took back a safety rule",
    "output_guard_pattern.create": "Added a safety pattern",
    "output_guard_pattern.update": "Changed a safety pattern",
    "output_guard_pattern.delete": "Took back a safety pattern",
    "skill.create": "Added a skill",
    "skill.install": "Installed a skill",
    "skill.update": "Changed a skill",
    "skill.update.config": "Changed how a skill runs",
    "skill.unlock": "Made an installed skill their own",
    "skill.delete": "Deleted a skill",
    "skill_resource.create": "Added a file to a skill",
    "skill_resource.delete": "Deleted a file of a skill",
    "persona.create": "Added a persona",
    "persona.update": "Changed a persona",
    "mcp_server.create": "Added an MCP server",
    "mcp_server.update": "Changed an MCP server",
    "mcp_server.delete": "Deleted an MCP server",
    "mcp_server.import": "Imported MCP servers",
    "mcp_server.registry_install": "Added an MCP server from the public list",
    "mcp_server.refresh": "Read the tools of an MCP server again",
    "mcp_server.reconnect": "Connected an MCP server again",
    "mcp_server.oauth.client_secret_set": "Stored the secret of an MCP server",
    "mcp_server.oauth.bulk_revoked": "Took back all links to an MCP server",
    "mcp_server.oauth.obo_cache_flushed": "Forgot the access to an MCP server",
    "mcp_server.oauth.token_decrypt_failure":
      "Could not read the access to an MCP server",
    "model_definition.create": "Added a model",
    "model_definition.update": "Changed a model",
    "model_definition.delete": "Deleted a model",
    "model_definition.calibrate": "Measured a model",
    "setting.update": "Changed a setting",
    "setting.delete": "Set a setting back",
    "memory.delete": "Deleted a memory",
  };
  const PAGE = 50; // as many as one request brings

  function details(event) {
    let facts;
    try {
      facts = Object.entries(JSON.parse(event.detail || "{}"));
    } catch {
      return event.detail;
    }
    return facts
      .map(
        ([name, value]) =>
          name +
          ": " +
          (typeof value === "string" ? value : JSON.stringify(value)),
      )
      .join("\n");
  }

  /** One line; opened, all that is known about it. */
  function eventRow(event) {
    const who =
      event.username || (event.user_id ? event.user_id.slice(0, 8) : "pebble");
    const box = el("details", "set-event");
    const head = el("summary", "set-row");
    const text = el("span", "set-text");
    const all = details(event);
    text.append(
      el("b", "", ACTIONS[event.action] || event.action),
      el(
        "small",
        "",
        [
          who,
          formatRelativeTime(event.timestamp),
          all.replaceAll("\n", ", ").slice(0, 90),
        ]
          .filter(Boolean)
          .join(" · "),
      ),
    );
    head.append(text);
    const more = [
      new Date(event.timestamp + "Z").toLocaleString(),
      event.action,
      event.resource_type &&
        event.resource_type + " " + (event.resource_id || ""),
      all,
    ];
    box.append(head, el("pre", "set-facts", more.filter(Boolean).join("\n")));
    return box;
  }

  async function loadActivity(root) {
    let events = [];
    const box = el("div");
    const show = latest(box, "Could not load the log");
    const draw = (more = false) =>
      show(async () => {
        const old = more ? events : [];
        const got = await ask(
          "/v1/api/admin/audit" +
            query({
              limit: String(PAGE),
              offset: String(old.length),
              action: what.value,
              user_id: who.value,
            }),
        );
        // While somebody reads, new ones push the old ones down.
        const known = new Set(old.map((e) => e.event_id));
        events = [...old, ...got.events.filter((e) => !known.has(e.event_id))];
        if (!events.length) return [note("Nothing is written down here")];
        const parts = [card(...events.map(eventRow))];
        if (got.events.length === PAGE && events.length < got.total)
          parts.push(
            note(`The latest ${number(events.length)} of ${number(got.total)}`),
            button("Show more", (b) => {
              b.disabled = true;
              draw(true);
            }),
          );
        return parts;
      });
    const what = select(
      "What",
      [
        ["", "Everything"],
        ...Object.entries(ACTIONS).sort((a, b) => a[1].localeCompare(b[1])),
      ],
      "",
      () => draw(),
    );
    const who = select("Who", [["", "Everybody"]], "", () => draw());
    const tools = el("div", "set-tools");
    tools.append(what, who);
    root.replaceChildren(tools, box);
    // Another right than this page's own; without it there is no choice.
    const people = ask("/v1/api/admin/users")
      .then(({ users }) => {
        for (const u of users) {
          const option = el(
            "option",
            "",
            u.display_name ? `${u.username} (${u.display_name})` : u.username,
          );
          option.value = u.user_id;
          who.append(option);
        }
      })
      .catch(() => (who.hidden = true));
    await Promise.all([draw(), people]);
  }

  // ----- memories -----
  const MEMORIES = "/v1/api/admin/memories";
  const KINDS = [
    ["", "Every kind"],
    ["user", "About a person"],
    ["general", "Facts"],
    ["feedback", "How to work"],
    ["reference", "Where to find things"],
  ];
  const PLACES = [
    ["", "Everywhere"],
    ["global", "For all chats"],
    ["user", "For one person"],
    ["project", "For one project"],
    ["workstream", "For one chat"],
    ["coordinator", "For somebody's coordinators"],
  ];
  const wordOf = (list, value) =>
    (list.find(([v]) => v && v === value) || [value, value])[1];
  const placeOf = (m) =>
    wordOf(PLACES, m.scope) +
    (m.scope_id ? ": " + (m.scope_label || m.scope_id) : "");

  async function loadMemories(root) {
    const box = el("div");
    const show = latest(box, "Could not load the memories");
    const draw = () =>
      show(async () => {
        const wanted = search.value.trim();
        const { memories, total } = await ask(
          MEMORIES +
            (wanted ? "/search" : "") +
            query({
              q: wanted,
              limit: wanted ? "50" : "200", // the server gives no more
              type: kind.value,
              scope: place.value,
            }),
        );
        if (!memories.length) return [note("There are no memories here")];
        const cut = wanted ? memories.length === 50 : memories.length < total;
        return [
          note(
            cut
              ? wanted
                ? "The latest 50 that fit"
                : `The latest ${memories.length} of ${number(total)}`
              : many(memories.length, "memory", "memories"),
          ),
          card(
            ...memories.map((m) =>
              link(
                m.name,
                [
                  placeOf(m),
                  wordOf(KINDS, m.type),
                  formatRelativeTime(m.updated),
                  m.description,
                ]
                  .filter(Boolean)
                  .join(" · "),
                () => settings().open("memory-" + m.memory_id),
              ),
            ),
          ),
        ];
      });
    const search = input("search", "", {
      placeholder: "Search",
      "aria-label": "Search memories",
    });
    let later;
    search.addEventListener("input", () => {
      clearTimeout(later);
      later = setTimeout(draw, 300);
    });
    const kind = select("Kind", KINDS, "", draw);
    const place = select("Where it counts", PLACES, "", draw);
    const tools = el("div", "set-tools");
    tools.append(search, place, kind);
    root.replaceChildren(tools, box);
    await draw();
  }

  async function renderMemory(root, page, id) {
    const at = MEMORIES + "/" + encodeURIComponent(id);
    let m;
    try {
      m = await ask(at);
    } catch (err) {
      root.replaceChildren(
        note(
          err.data?.error === "Memory not found"
            ? "This memory is not there any more"
            : "Could not load this memory",
        ),
      );
      return;
    }
    settings().describe(page, { label: m.name, lead: m.description });
    const text = el("div", "set-row");
    text.append(el("pre", "set-facts", m.content));
    root.replaceChildren(
      card(text),
      card(
        row(placeOf(m), wordOf(KINDS, m.type)),
        row(
          "Changed " + formatRelativeTime(m.updated),
          "Made " + formatRelativeTime(m.created),
        ),
        row("Used " + many(Number(m.access_count) || 0, "time"), ""),
        row("Delete this memory", "Agents then no longer know it.", [
          button(
            "Delete",
            (b) => {
              if (
                !window.confirm("Delete " + m.name + "? This cannot be undone.")
              )
                return;
              b.disabled = true;
              ask(at, "DELETE")
                .then(() => {
                  showToast("Deleted");
                  settings().open("memories");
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

  window.loadUsage = loadUsage;
  window.loadActivity = loadActivity;
  window.loadMemories = loadMemories;
  window.memoryPage = (page, id) => ({
    id: page,
    label: "Memory",
    lead: "",
    parent: "memories",
    menu: "activity",
    render: (root) => renderMemory(root, page, id),
  });
})();
