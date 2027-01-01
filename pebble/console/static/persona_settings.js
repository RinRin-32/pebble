"use strict";
/* Settings, Personas: the list, and a page for each with its text and what it
   may use. */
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
    fold,
    wrong,
    pointOut,
    ask,
    holds,
  } = window.SettingsUI;
  const PERSONAS = "/v1/api/admin/personas";
  const settings = () => window.TS_SHELL.settings;
  const at = (id) => PERSONAS + "/" + encodeURIComponent(id);
  const back = () => settings().open("personas");
  const fail = (err) => showToast(err.message, "error");
  const split = (text) =>
    text
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);

  const LONGEST = 32768; // the server cuts what is longer
  const KINDS = [
    ["interactive", "Chats and sub-agents"],
    ["coordinator", "Coordinators"],
  ];
  const BOTH = ["interactive,coordinator", "Both"];
  const kindOf = (p) => (p.applies_to_kinds || ["interactive"]).join(",");

  /** The choosers show it too. */
  function changed(text) {
    showToast(text);
    window.TurnstonePersonas?.refreshPersonas();
  }

  // ----- the list -----
  function about(p) {
    const tools = p.tool_allowlist;
    return [
      !p.enabled && "Archived",
      p.is_default && "Used when nobody chose one",
      ([...KINDS, BOTH].find(([v]) => v === kindOf(p)) || [0, kindOf(p)])[1],
      p.base_prompt_file &&
        (p.base_prompt ? "built in, with your text" : "built in"),
      tools &&
        (tools.length
          ? tools.length +
            (tools.length === 1 ? " tool" : " tools") +
            (tools.includes("tool_search") ? ", and can find more" : "")
          : "no tools"),
      !p.mcp_enabled && "no MCP servers",
      !p.memory_enabled && "no memory",
      p.description,
    ]
      .filter(Boolean)
      .join(" · ");
  }

  async function loadPersonas(root) {
    let personas;
    try {
      ({ personas } = await ask(PERSONAS));
    } catch {
      root.replaceChildren(note("Could not load the personas"));
      return;
    }
    const tools = el("div", "set-tools");
    if (holds("persona.create"))
      tools.append(
        button("Add a persona", () => settings().open("persona-new"), {
          kind: "main",
        }),
      );
    root.replaceChildren(
      tools,
      personas.length
        ? card(
            ...personas.map((p) =>
              link(p.display_name || p.name, about(p), () =>
                settings().open("persona-" + p.persona_id),
              ),
            ),
          )
        : note("There is no persona yet"),
    );
  }

  // ----- which tools it sees -----
  /** Null: all of them; an empty list: none. */
  function toolChooser(stored, inventory, kindNow, fixed) {
    let chosen = stored || [];
    let switches = [];
    const box = el("div");
    const extra = input("text", "", {
      autocomplete: "off",
      autocapitalize: "none",
      spellcheck: "false",
    });
    extra.disabled = fixed;
    const mode = select(
      "Tools",
      [
        ["all", "All"],
        ["none", "None"],
        ["list", "Only some"],
      ],
      stored ? (stored.length ? "list" : "none") : "all",
      show,
    );
    mode.disabled = fixed;

    const named = () => [
      ...new Set([
        ...switches.filter((s) => s.input.checked).map((s) => s.name),
        ...split(extra.value),
      ]),
    ];

    /** Draws the tools of this kind; other names stay in the field below. */
    function draw() {
      const known = [
        ...new Set(kindNow().flatMap((k) => (inventory || {})[k] || [])),
      ].sort();
      switches = known.map((name) => {
        const t = toggle(name, "", chosen.includes(name));
        t.input.disabled = fixed;
        return { ...t, name };
      });
      extra.value = chosen.filter((n) => !known.includes(n)).join(", ");
      const { box: list } = fold(
        "Which tools",
        "",
        ...switches.map((s) => s.row),
        line(
          "Other tools",
          "Names, separated by commas, such as those of MCP servers. With tool_search an agent can find more by itself.",
          extra,
        ),
      );
      list.open = true;
      box.replaceChildren(list);
      show();
    }
    function show() {
      box.hidden = mode.value !== "list";
    }
    draw();
    return {
      mode,
      box,
      value: () =>
        mode.value === "all" ? null : mode.value === "none" ? [] : named(),
      otherKind() {
        chosen = named();
        draw();
      },
    };
  }

  // ----- one persona -----
  const same = (a, b) => {
    const plain = (v) => JSON.stringify(Array.isArray(v) ? [...v].sort() : v);
    return plain(a) === plain(b);
  };

  function form(p, inventory) {
    const id = p.persona_id;
    const fixed = id ? !holds("persona.write") : false;
    const builtIn = Boolean(p.base_prompt_file);
    const plain = { autocomplete: "off" };
    const name = input("text", p.name || "", {
      ...plain,
      autocapitalize: "none",
      spellcheck: "false",
      placeholder: "code-reviewer",
      maxlength: "64",
    });
    // The server cuts what is longer.
    const label = input("text", p.display_name || "", {
      ...plain,
      maxlength: "128",
    });
    const purpose = input("text", p.description || "", {
      ...plain,
      maxlength: "1024",
    });
    const text = input("area", p.base_prompt || "", { rows: "10" });
    if (builtIn) text.placeholder = "Empty: the text pebble brings along";
    const kind = select(
      "For",
      kindOf(p).includes(",") ? [...KINDS, BOTH] : KINDS,
      kindOf(p),
      () => tools.otherKind(),
    );
    const tools = toolChooser(
      p.tool_allowlist,
      inventory,
      () => kind.value.split(","),
      fixed,
    );
    const mcp = toggle(
      "MCP servers",
      "For its sub-agents too.",
      p.mcp_enabled !== false,
    );
    const memory = toggle(
      "Memory",
      "It remembers things, and is reminded of them.",
      p.memory_enabled !== false,
    );
    name.disabled = Boolean(id);
    kind.disabled = fixed || Boolean(p.is_default);
    for (const c of [label, purpose, text, mcp.input, memory.input])
      c.disabled = fixed;

    const rows = [
      card(
        line(
          "Name",
          id
            ? "Agents and the command line call it by this. It stays."
            : "Agents and the command line call it by this. Small letters, digits, - and _. It cannot be changed later.",
          name,
        ),
        line("Shown as", "In lists. Empty: its name.", label),
        line("What it is for", "Agents choose by this.", purpose),
        line(
          "For",
          p.is_default ? "Fixed while it is used when nobody chose one." : "",
          kind,
        ),
        line(
          "Text",
          "What it is told first, before anything in the chat.",
          text,
        ),
      ),
      el("h3", "", "What it sees"),
      note(
        "This guides the agent and is no lock. To forbid a tool, use Tool and prompt rules.",
      ),
      card(
        line("Tools", "Which ones it sees.", tools.mode),
        mcp.row,
        memory.row,
      ),
      tools.box,
    ];
    if (fixed) return rows;

    const save = async () => {
      const problem =
        (!id &&
          !/^[a-z][a-z0-9_-]*$/.test(name.value.trim()) &&
          wrong(
            name,
            "The name begins with a small letter; then also digits, - and _",
          )) ||
        (!builtIn && !text.value.trim() && wrong(text, "It needs a text")) ||
        ([...text.value].length > LONGEST &&
          wrong(
            text,
            "The text is too long, at most " +
              LONGEST.toLocaleString() +
              " letters",
          )) ||
        (tools.mode.value === "list" &&
          !tools.value().length &&
          wrong(tools.mode, "Choose at least one tool, or None"));
      pointOut(problem, [name, text, tools.mode]);
      if (problem) throw problem;
      const now = {
        display_name: label.value.trim(),
        description: purpose.value.trim(),
        base_prompt: text.value.trim() ? text.value : null,
        tool_allowlist: tools.value(),
        mcp_enabled: mcp.input.checked,
        memory_enabled: memory.input.checked,
        applies_to_kinds: kind.value.split(","),
      };
      if (id) {
        const before = {
          ...p,
          display_name: p.display_name || "",
          description: p.description || "",
          base_prompt: p.base_prompt || null,
          tool_allowlist: p.tool_allowlist ?? null,
        };
        for (const key of Object.keys(now))
          if (same(now[key], before[key])) delete now[key];
        if (!Object.keys(now).length) return back();
      } else now.name = name.value.trim();
      await ask(id ? at(id) : PERSONAS, id ? "PATCH" : "POST", now);
      changed(id ? "Persona saved" : "Persona added");
      back();
    };
    return [...rows, ...saving(id ? "Save" : "Add", save, back)];
  }

  /** What the server refuses for a built-in or the default one is not offered. */
  function useCard(p) {
    const act = (body, done) => (b) => {
      b.disabled = true;
      ask(at(p.persona_id), "PATCH", body)
        .then(() => {
          changed(done);
          back();
        })
        .catch((err) => {
          b.disabled = false;
          fail(err);
        });
    };
    if (p.is_default)
      return card(
        row(
          "Used when nobody chose one",
          "To change that, open another persona and choose it there.",
        ),
      );
    const rows = [];
    if (p.enabled && !kindOf(p).includes(","))
      rows.push(
        row("Use it when nobody chose one", "Instead of the one until now.", [
          button("Use it", act({ is_default: true }, "It is used from now on")),
        ]),
      );
    if (!p.enabled)
      rows.push(
        row("Archived", "New chats cannot choose it.", [
          button("Bring it back", act({ enabled: true }, "Persona is back")),
        ]),
      );
    else if (!p.base_prompt_file)
      rows.push(
        row(
          "Archive",
          "New chats can no longer choose it. You can bring it back.",
          [button("Archive", act({ enabled: false }, "Persona archived"))],
        ),
      );
    return rows.length ? card(...rows) : el("div");
  }

  async function renderPersona(root, page, id) {
    let answer;
    try {
      answer = await ask(PERSONAS); // the tools there are come with the list
    } catch {
      root.replaceChildren(note("Could not load this persona"));
      return;
    }
    const inventory = answer.tool_inventory;
    if (id === "new") {
      root.replaceChildren(...form({}, inventory));
      return;
    }
    const p = answer.personas.find((x) => x.persona_id === id);
    if (!p) {
      root.replaceChildren(note("This persona does not exist"));
      return;
    }
    settings().describe(page, {
      label: p.display_name || p.name,
      lead: "Chats that exist already keep what they started with.",
    });
    root.replaceChildren(
      ...form(p, inventory),
      ...(holds("persona.write") ? [el("h3", "", "Use"), useCard(p)] : []),
    );
  }

  window.loadPersonas = loadPersonas;
  window.personaPage = (page, id) => ({
    id: page,
    label: id === "new" ? "New persona" : "Persona",
    lead: "",
    parent: "personas",
    menu: "agents",
    render: (root) => renderPersona(root, page, id),
  });
})();
