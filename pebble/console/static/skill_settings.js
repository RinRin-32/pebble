"use strict";
/* Settings, Skills: the list, a page for each, and adding one by hand, from
   the public list or from GitHub. */
(function () {
  const {
    el,
    card,
    row,
    button,
    link,
    webLink,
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
  } = window.SettingsUI;
  const SKILLS = "/v1/api/admin/skills";
  const settings = () => window.TS_SHELL.settings;
  const at = (id) => SKILLS + "/" + encodeURIComponent(id);
  const back = () => settings().open("skills");
  const open = (id) => settings().open("skill-" + id);
  const fail = (err) => showToast(err.message, "error");

  const RISKS = {
    safe: "No risk found",
    low: "Low risk",
    medium: "Some risk",
    high: "High risk",
    critical: "Very high risk",
  };
  const CHECKED = {
    content: "What it tells the agent to do",
    supply_chain: "What it downloads",
    vulnerability: "Ways to misuse it",
    capability: "Tools it wants",
  };
  const KINDS = [
    ["general", "General"],
    ["engineering", "Engineering"],
    ["support", "Support"],
    ["custom", "Custom"],
  ];
  const USES = [
    ["named", "When somebody calls it by name"],
    ["search", "When an agent finds that it fits"],
    ["default", "In every new chat"],
  ];
  const LONGEST = 32768; // the server cuts what is longer
  const EFFORTS = [
    ["", "As for the model"],
    ["low", "Low"],
    ["medium", "Medium"],
    ["high", "High"],
    ["xhigh", "Very high"],
    ["max", "Highest"],
  ];

  /** Lists come as lists or as JSON in a string. */
  function listOf(value) {
    if (Array.isArray(value)) return value;
    try {
      const list = JSON.parse(value || "[]");
      return Array.isArray(list) ? list : [];
    } catch {
      return [];
    }
  }
  const split = (text, between) =>
    text
      .split(between)
      .map((p) => p.trim())
      .filter(Boolean);
  const slotsIn = (text) => [
    ...new Set([...text.matchAll(/\{\{(\w+)\}\}/g)].map((m) => m[1])),
  ];
  const riskOf = (s) =>
    s.risk_level ? RISKS[s.risk_level] || s.risk_level : "";

  // ----- the list -----
  function about(s) {
    const everywhere = s.is_default || s.activation === "default";
    const bad = ["medium", "high", "critical"].includes(s.risk_level);
    return [
      s.enabled === false && "Switched off",
      bad && riskOf(s),
      !s.risk_level && "Not checked",
      everywhere && "In every new chat",
      s.activation === "search" && "Found by agents",
      s.origin === "mcp" && "From the MCP server " + s.mcp_server,
      s.origin === "source" &&
        (s.readonly ? "Installed" : "Installed, now your own"),
      s.category && s.category !== "general" && s.category,
      s.resource_count &&
        s.resource_count + (s.resource_count === 1 ? " file" : " files"),
      s.description,
    ]
      .filter(Boolean)
      .join(" · ");
  }

  window.loadSkills = async (root) => {
    let skills;
    try {
      ({ skills } = await ask(SKILLS));
    } catch {
      root.replaceChildren(note("Could not load the skills"));
      return;
    }
    const tools = el("div", "set-tools");
    tools.append(
      button("Write a skill", () => settings().open("skill-new"), {
        kind: "main",
      }),
      button("Find one", () => settings().open("skill-find")),
    );
    const list = el("div");
    const draw = (text) => {
      const fit = skills.filter((s) =>
        (s.name + " " + (s.description || "")).toLowerCase().includes(text),
      );
      list.replaceChildren(
        fit.length
          ? card(
              ...fit.map((s) =>
                link(s.name, about(s), () => open(s.template_id)),
              ),
            )
          : note(skills.length ? "Nothing found" : "There is no skill yet"),
      );
    };
    if (skills.length > 8) {
      const search = input("search", "", {
        placeholder: "Search",
        "aria-label": "Search skills",
      });
      search.addEventListener("input", () =>
        draw(search.value.trim().toLowerCase()),
      );
      tools.append(search);
    }
    draw("");
    root.replaceChildren(tools, list);
  };

  // ----- one skill -----
  async function renderSkill(root, page, id) {
    let s;
    let models;
    try {
      [s, models] = await Promise.all([ask(at(id)), modelList()]);
    } catch {
      root.replaceChildren(note("Could not load this skill"));
      return;
    }
    const again = () => renderSkill(root, page, id);
    settings().describe(page, {
      label: s.name,
      lead: s.readonly
        ? "Its text belongs to where it comes from. How it runs is up to you."
        : "",
    });
    const files = el("div");
    showFiles(files, s);
    const { parts, touched } = form(s, models);
    root.replaceChildren(
      ...originCard(s, again, touched),
      ...parts,
      el("h3", "", "Files"),
      files,
      el("h3", "", "Safety check"),
      checkCard(s),
      el("h3", "", "Delete"),
      card(
        row("Delete this skill", "Agents can no longer use it.", [
          button(
            "Delete",
            (b) => {
              if (!window.confirm("Delete the skill " + s.name + "?")) return;
              b.disabled = true;
              ask(at(id), "DELETE")
                .then(() => {
                  showToast("Skill deleted");
                  back();
                })
                .catch((err) => {
                  b.disabled = false;
                  fail(err);
                });
            },
            { kind: "bad" },
          ),
        ]),
      ),
    );
  }

  /** The models with their levels of thinking; the form works without them. */
  const modelList = () =>
    ask("/v1/api/models?all=true").then(
      (d) => d.models || [],
      () => [],
    );

  /** Where it comes from, and making it one's own. */
  function originCard(s, again, touched) {
    const from =
      s.origin === "mcp" ? "The MCP server " + s.mcp_server : s.source_url;
    if (!s.readonly && s.origin !== "source") return [];
    const rows = [
      row(
        s.readonly ? "Comes from" : "Came from",
        from || "Somewhere else",
        webLink("Open", s.source_url),
      ),
    ];
    if (s.readonly)
      rows.push(
        row("Make it your own", "To change its text and files.", [
          button("Change it", (b) => {
            // The page is drawn anew after it.
            if (touched()) {
              showToast("Save what you changed below first", "error");
              return;
            }
            const question =
              "Make " +
              s.name +
              " your own? You can change everything then, and it no longer gets updates from where it comes from.";
            if (!window.confirm(question)) return;
            b.disabled = true;
            ask(at(s.template_id) + "/unlock", "POST")
              .then(() => showToast("It is your own now"))
              .catch(fail)
              .finally(again);
          }),
        ]),
      );
    return [card(...rows)];
  }

  /** Only this card is drawn again, so that what somebody typed stays. */
  function checkCard(s) {
    const box = el("div");
    const draw = (now) =>
      box.replaceChildren(checkOf(now, (found) => draw({ ...now, ...found })));
    draw(s);
    return box;
  }

  function checkOf(s, checked) {
    let report = {};
    try {
      report = JSON.parse(s.scan_report || "{}") || {};
    } catch {
      // Without the details there is still the result.
    }
    const parts = Object.entries(CHECKED)
      .map(([key, label]) => [label, (report.details || {})[key] || {}])
      .filter(([, d]) => d.score || (d.flags || []).length)
      .map(([label, d]) =>
        row(
          label,
          [
            (d.score || 0).toFixed(1) + " of 4",
            ...(d.flags || []).map((f) =>
              // Not in the name of a tool that follows in brackets.
              f.replace(/^\w+/, (what) => what.replaceAll("_", " ")),
            ),
          ].join(", "),
        ),
      );
    return card(
      row(
        riskOf(s) || "Not checked yet",
        s.risk_level
          ? "The saved text was checked for risky commands and hidden instructions. It does not replace reading it."
          : "",
        [
          button("Check again", (b) => {
            b.disabled = true;
            ask(at(s.template_id) + "/rescan", "POST")
              .then((d) => {
                showToast(riskOf(d) || "Checked");
                checked(d);
              })
              .catch((err) => {
                b.disabled = false;
                fail(err);
              });
          }),
        ],
      ),
      ...parts,
    );
  }

  // ----- its files -----
  async function showFiles(box, s) {
    const url = at(s.template_id) + "/resources";
    const again = () => showFiles(box, s);
    let resources;
    try {
      ({ resources } = await ask(url));
    } catch {
      box.replaceChildren(note("Could not load the files"));
      return;
    }
    const rows = resources.map((f) => {
      const remove = button(
        "Delete",
        (b) => {
          if (!window.confirm("Delete the file " + f.path + "?")) return;
          b.disabled = true;
          const path = f.path.split("/").map(encodeURIComponent).join("/");
          ask(url + "/" + path, "DELETE")
            .then(() => showToast("File deleted"))
            .catch(fail)
            .finally(again);
        },
        { kind: "bad", name: f.path },
      );
      const size =
        f.size > 1024 ? (f.size / 1024).toFixed(1) + " KB" : f.size + " B";
      return row(f.path, size, s.readonly ? [] : [remove]);
    });
    if (!rows.length) rows.push(row("No files", ""));
    if (!s.readonly) rows.push(addFile(url, again));
    box.replaceChildren(card(...rows));
  }

  function addFile(url, again) {
    const path = input("text", "", {
      autocomplete: "off",
      autocapitalize: "none",
      spellcheck: "false",
      placeholder: "scripts/setup.sh",
    });
    const type = input("text", "text/plain", {
      autocapitalize: "none",
      spellcheck: "false",
    });
    const content = input("area", "", { rows: "5", spellcheck: "false" });
    const { box } = fold(
      "Add a file",
      "",
      line("Path", "Begins with scripts/, references/ or assets/.", path),
      line("Kind of content", "", type),
      line("Content", "", content),
      ...saving(
        "Add the file",
        async () => {
          const where = path.value.trim();
          const problem = !/^(scripts|references|assets)\/./.test(where)
            ? wrong(
                path,
                "The path begins with scripts/, references/ or assets/",
              )
            : !content.value
              ? wrong(content, "The file is empty")
              : null;
          pointOut(problem, [path, content]);
          if (problem) throw problem;
          await ask(url, "POST", {
            path: where,
            content: content.value,
            content_type: type.value.trim() || "text/plain",
          });
          showToast("File added");
          again();
        },
        () => (box.open = false),
      ),
    );
    return box;
  }

  // ----- the form -----
  /** Its parts, and whether somebody changed how the skill runs. */
  function form(s, models) {
    const id = s.template_id || "";
    const fixed = Boolean(s.readonly);
    const text = (value, more = {}) =>
      input("text", value || "", {
        autocomplete: "off",
        autocapitalize: "none",
        spellcheck: "false",
        ...more,
      });
    /** `entry` is what a save sends of a list: nothing while it is untouched. */
    const list = (key, more) => {
      const lines = more.rows;
      const stored = listOf(s[key]).join(lines ? "\n" : ", ");
      const i = lines
        ? input("area", stored, { spellcheck: "false", ...more })
        : text(stored, more);
      const before = i.value;
      const entry = () =>
        id && i.value === before
          ? {}
          : { [key]: JSON.stringify(split(i.value, lines ? "\n" : ",")) };
      return [i, entry];
    };
    const number = (value, more) =>
      input("number", value ?? "", { inputmode: "decimal", ...more });

    // What it is: only of one's own skills.
    const name = text(s.name, { placeholder: "code-review", maxlength: "256" });
    const description = input("area", s.description || "", { rows: "2" });
    const content = input("area", s.content || "", {
      rows: "14",
      spellcheck: "false",
    });
    const slots = el("small", "set-note");
    const showSlots = () => {
      const found = slotsIn(content.value);
      slots.textContent = found.length
        ? "Filled in when used: " + found.join(", ")
        : "";
    };
    content.addEventListener("input", showSlots);
    showSlots();
    const category = s.category || "general";
    const kind = select(
      "Kind",
      KINDS.some(([v]) => v === category)
        ? KINDS
        : [...KINDS, [category, category]],
      category,
    );
    const everyChat = toggle(
      "In every new chat too",
      "",
      Boolean(s.is_default) && s.activation !== "default",
    );
    const use = select(
      "When it is used",
      USES,
      s.activation || "named",
      drawUse,
    );
    function drawUse() {
      everyChat.row.hidden = use.value === "default";
    }
    drawUse();
    const [words, wordsEntry] = list("arguments", {
      placeholder: "issue, branch",
    });
    const hint = text(s.argument_hint, {
      placeholder: "[issue]",
      maxlength: "128",
    });
    // One per line: a pattern or a tool may have a comma in it.
    const [paths, pathsEntry] = list("paths", {
      rows: "2",
      placeholder: "**/*.{ts,tsx}",
    });
    const [tags, tagsEntry] = list("tags", {});
    const author = text(s.author);
    const version = text(s.version, { placeholder: "1.0.0" });
    const license = text(s.license, { placeholder: "MIT" });
    const needs = text(s.compatibility, {
      placeholder: "git, docker",
      maxlength: "500",
    });

    // How it runs: of installed ones as well.
    const enabled = toggle("Switched on", "", s.enabled !== false);
    const hidden = toggle(
      "Not in the list of skills",
      "Agents can still use it.",
      Boolean(s.hidden_from_menu),
    );
    const model = select(
      "Model",
      [["", "As usual"], ...models.map((m) => [m.alias, m.alias])],
      s.model || "",
      levels,
    );
    const effort = select("Thinking", EFFORTS, s.reasoning_effort || "");
    /** Says at each level what this model makes of it. */
    function levels() {
      const chosen = models.find((m) => m.alias === model.value);
      window._annotateEffortSelect?.(
        effort,
        chosen ? chosen.effort_ladder : null,
      );
    }
    levels();
    const temperature = number(s.temperature, {
      step: "0.1",
      min: "0",
      max: "2",
    });
    const longest = number(s.max_tokens, { min: "1" });
    const budget = number(s.token_budget || "", { min: "0" });
    const turns = number(s.agent_max_turns, { min: "1" });
    const never = toggle(
      "Run all tools without asking",
      "In every chat that starts with this skill, whoever starts it.",
      Boolean(s.auto_approve),
      drawTools,
    );
    const [free, freeEntry] = list("allowed_tools", {
      rows: "3",
      placeholder: "read_file\nsearch",
    });
    const freeRow = line(
      "Tools that may run without asking",
      "Names, one per line.",
      free,
    );
    function drawTools() {
      freeRow.hidden = never.input.checked;
    }
    drawTools();
    const told = input(
      "area",
      listOf(s.notify_on_complete).length ? s.notify_on_complete : "",
      {
        rows: "2",
        spellcheck: "false",
        placeholder: '[{"channel_type": "discord", "channel_id": "123"}]',
      },
    );

    const inputs = [name, description, content, told];
    function running() {
      let notify = [];
      if (told.value.trim()) {
        try {
          notify = JSON.parse(told.value);
        } catch {
          notify = null;
        }
        if (!Array.isArray(notify))
          throw wrong(
            told,
            "Whom to tell is not a JSON list, like the example",
          );
      }
      const amount = (i) => (i.value === "" ? null : Number(i.value));
      return {
        enabled: enabled.input.checked,
        hidden_from_menu: hidden.input.checked,
        model: model.value,
        reasoning_effort: effort.value,
        temperature: amount(temperature),
        max_tokens: amount(longest),
        token_budget: amount(budget) || 0,
        agent_max_turns: amount(turns),
        auto_approve: never.input.checked,
        ...freeEntry(),
        notify_on_complete: JSON.stringify(notify),
      };
    }
    function being() {
      if (!name.value.trim()) throw wrong(name, "A name is needed");
      if (!description.value.trim())
        throw wrong(description, "Say in a sentence what it is for");
      if (!content.value.trim())
        throw wrong(content, "The skill has no text yet");
      const length = [...content.value.trim()].length;
      if (length > LONGEST)
        throw wrong(
          content,
          "The text is too long: " +
            length.toLocaleString() +
            " letters, at most " +
            LONGEST.toLocaleString(),
        );
      return {
        name: name.value.trim(),
        description: description.value.trim(),
        content: content.value,
        variables: JSON.stringify(slotsIn(content.value)),
        category: kind.value,
        activation: use.value,
        is_default: use.value === "default" || everyChat.input.checked,
        ...wordsEntry(),
        argument_hint: hint.value.trim(),
        ...pathsEntry(),
        ...tagsEntry(),
        author: author.value.trim(),
        license: license.value.trim(),
        compatibility: needs.value.trim(),
        ...(version.value.trim() && { version: version.value.trim() }),
      };
    }

    async function save() {
      let body;
      try {
        body = { ...(fixed ? {} : being()), ...running() };
        pointOut(null, inputs);
      } catch (err) {
        pointOut(err, inputs);
        throw err;
      }
      const saved = await ask(id ? at(id) : SKILLS, id ? "PUT" : "POST", body);
      showToast(id ? "Skill saved" : "Skill added");
      // Files can only be added to a skill that is there.
      if (id) back();
      else open(saved.template_id);
    }

    const contentRow = line(
      "Text",
      "What the agent reads. {{model}}, {{ws_id}} and {{node_id}} are filled in.",
      content,
    );
    contentRow.append(slots);
    content.readOnly = fixed;
    const whatItIs = fixed
      ? [
          el("h3", "", "What it is"),
          card(
            row("For", s.description || ""),
            ...[
              [
                "When it is used",
                (USES.find(([v]) => v === s.activation) || [])[1],
              ],
              ["Words after its name", listOf(s.arguments).join(", ")],
              ["Only for these files", listOf(s.paths).join(", ")],
              ["Tags", listOf(s.tags).join(", ")],
              ["Author", s.author],
              ["Version", s.version],
              ["License", s.license],
              ["Needs", s.compatibility],
            ]
              .filter(([, value]) => value)
              .map(([label, value]) => row(label, value)),
            contentRow,
          ),
        ]
      : [
          el("h3", "", "What it is"),
          card(
            line("Name", "", name),
            line("What it is for", "Agents choose by this.", description),
            contentRow,
            line("When it is used", "", use),
            everyChat.row,
          ),
          fold(
            "More about it",
            "Words after its name, files, author, license",
            line("Kind", "", kind),
            line(
              "Words after its name",
              "Names separated by commas. $issue in the text becomes the first word, and so on.",
              words,
            ),
            line("Shown behind its name", "A hint while typing.", hint),
            line(
              "Only for these files",
              "Patterns, one per line. They are kept with the skill; pebble does not use them yet.",
              paths,
            ),
            line("Tags", "Separated by commas.", tags),
            line("Author", "", author),
            line("Version", "", version),
            line("License", "", license),
            line("Needs", "Programs and services it cannot do without.", needs),
          ).box,
        ];
    if (!id) content.addEventListener("paste", pasted);

    // ----- a whole SKILL.md pasted into the text -----
    let reading = 0;
    async function pasted(event) {
      const raw = event.clipboardData?.getData("text/plain") || "";
      if (!/^---\s*\r?\n/.test(raw)) return;
      event.preventDefault();
      const mine = ++reading;
      content.value = raw;
      content.readOnly = true;
      slots.textContent = "Reading the SKILL.md…";
      try {
        const read = await ask(SKILLS + "/parse", "POST", { raw });
        if (mine !== reading) return;
        content.value = read.content || "";
        // What somebody has written already stays.
        for (const [i, value] of [
          [name, read.name],
          [description, read.description],
          [tags, listOf(read.tags).join(", ")],
          [author, read.author],
          [version, read.version],
          [license, read.license],
          [needs, read.compatibility],
          [free, listOf(read.allowed_tools).join("\n")],
          [paths, listOf(read.paths).join("\n")],
          [words, listOf(read.arguments).join(", ")],
          [hint, read.argument_hint],
        ])
          if (value && !i.value.trim()) i.value = value;
        if (read.user_invocable === false) hidden.input.checked = true;
        showToast("Filled in from the SKILL.md");
      } catch (err) {
        if (mine === reading)
          showToast("Could not read the SKILL.md: " + err.message, "error");
      }
      if (mine !== reading) return;
      content.readOnly = false;
      showSlots();
    }

    const state = () => {
      try {
        return JSON.stringify(running());
      } catch {
        return ""; // something in it is not finished
      }
    };
    const before = state();
    const touched = () => state() !== before;

    const parts = [
      ...(id
        ? []
        : [note("A whole SKILL.md pasted into the text fills in the rest.")]),
      ...whatItIs,
      el("h3", "", "How it runs"),
      card(enabled.row, hidden.row, never.row, freeRow),
      fold(
        "More about how it runs",
        "Model, limits, whom to tell",
        line("Model", "", model),
        line("Thinking", "", effort),
        line(
          "Temperature",
          "0 is strict, 2 is wild. Empty: as usual.",
          temperature,
        ),
        line("Longest answer", "In tokens. Empty: as usual.", longest),
        line("Tokens for a whole chat", "Empty: no limit.", budget),
        line("Steps of a sub-agent", "At most. Empty: as usual.", turns),
        line(
          "Whom to tell when it is done",
          "A JSON list with channel_type and channel_id or user_id.",
          told,
        ),
      ).box,
      ...saving(id ? "Save" : "Add", save, back),
    ];
    return { parts, touched };
  }

  // ----- finding one -----
  function renderFind(root) {
    const search = input("search", "", {
      placeholder: "Search",
      "aria-label": "Search the public list",
    });
    const results = el("div");
    const state = note("");
    state.setAttribute("role", "status");
    let turn = 0;
    const bar = el("form", "set-tools");
    async function load() {
      const words = search.value.trim();
      if (!words) return search.focus();
      const mine = ++turn;
      state.textContent = "Searching…";
      try {
        const { skills } = await ask(
          SKILLS +
            "/discover?" +
            new URLSearchParams({ limit: "20", q: words }),
        );
        if (mine !== turn) return;
        results.replaceChildren(
          ...(skills.length ? [card(...skills.map(offer))] : []),
        );
        state.textContent = skills.length ? "" : "Nothing found";
      } catch (err) {
        if (mine === turn) state.textContent = err.message;
      }
    }
    bar.addEventListener("submit", (e) => {
      e.preventDefault();
      load();
    });
    bar.append(search, button("Search", load));

    const address = input("url", "", {
      autocapitalize: "none",
      spellcheck: "false",
      placeholder: "https://github.com/owner/repo",
    });
    const github = async () => {
      const url = address.value.trim();
      const problem = /^https?:\/\/github\.com\/./i.test(url)
        ? null
        : wrong(address, "This is no address on GitHub");
      pointOut(problem, [address]);
      if (problem) throw problem;
      installed(await install({ source: "github", url }));
    };
    root.replaceChildren(
      note(
        "Anybody can put a skill on this list or on GitHub, and nobody of pebble has checked them. Read a skill before you use it.",
      ),
      bar,
      results,
      state,
      el("h3", "", "From GitHub"),
      card(line("Address", "Of a repository or a SKILL.md.", address)),
      ...saving("Add", github, back),
    );
  }

  const install = (body) => ask(SKILLS + "/install", "POST", body);

  /** Says what was added; a single one is opened. */
  function installed({ installed: added, skipped = [] }) {
    const already = skipped.length
      ? skipped.map((s) => s.name).join(", ") + " left out, there already"
      : "";
    if (!added.length)
      return showToast(already || "No skill found there", "error");
    showToast(
      [
        added.length === 1
          ? added[0].name +
            " is added" +
            (riskOf(added[0]) ? ": " + riskOf(added[0]) : "")
          : added.length + " skills are added",
        added.some((s) => s.failed_resources) && "Some files are missing",
        already,
      ]
        .filter(Boolean)
        .join(". "),
    );
    if (added.length === 1) open(added[0].template_id);
    else back();
  }

  function offer(s) {
    const controls = webLink("Source", s.source_url, s.name);
    if (s.installed)
      controls.push(
        button("Open", () => open(s.template_id), { name: s.name }),
      );
    else
      controls.push(
        button(
          "Add",
          (b) => {
            b.disabled = true;
            install(
              s.source === "github"
                ? { source: "github", url: s.source_url }
                : { source: "skills.sh", skill_id: s.id },
            )
              .then(installed)
              .catch(fail)
              .finally(() => (b.disabled = false));
          },
          { name: s.name },
        ),
      );
    return row(
      s.name,
      [
        s.description,
        s.author && "by " + s.author,
        s.install_count > 0 &&
          s.install_count.toLocaleString() + " times installed",
        listOf(s.tags).slice(0, 4).join(", "),
        s.installed && riskOf(s),
      ]
        .filter(Boolean)
        .join(" · "),
      controls,
      true,
    );
  }

  // ----- the pages -----
  const OWN = {
    new: [
      "New skill",
      "",
      async (root) =>
        root.replaceChildren(...form({}, await modelList()).parts),
    ],
    find: ["Find a skill", "In the public list or on GitHub.", renderFind],
  };

  window.skillPage = (page, id) => {
    const [label, lead, render] = OWN[id] || [
      "Skill",
      "",
      (root) => renderSkill(root, page, id),
    ];
    return { id: page, label, lead, parent: "skills", menu: "tools", render };
  };
})();
