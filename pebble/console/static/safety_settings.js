"use strict";
/* Settings, Safety check: how a step is judged before it runs, what is looked
   for in its result, and the rules and patterns for both. */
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
    drawSetting,
  } = window.SettingsUI;
  const JUDGE = "/v1/api/admin/judge/";
  const settings = () => window.TS_SHELL.settings;
  const fail = (err) => showToast(err.message, "error");

  // ----- the settings -----
  const OFF = false;
  const ON = true;
  const belowUsual = (value, usual) =>
    String(value).trim() !== "" && Number(value) < usual;
  /** key: name, what it does, and for some the value that takes a protection
      away (or a test for it) with what that means. */
  const WORDS = {
    "judge.enabled": [
      "Judge steps before they run",
      "Each question whether a step may run then shows how risky it is.",
      OFF,
      "When this is off, nobody is told how risky a step is.",
    ],
    "judge.smart_approvals": [
      "Let harmless steps run without asking",
      "Only when a model finds the step harmless and is sure enough.",
      ON,
      "When this is on, steps run in every chat without a person seeing them first, if the model finds them harmless.",
    ],
    "judge.confidence_threshold": [
      "How sure the model must be",
      "From 0 to 1. Only for steps that run without asking.",
      belowUsual,
      "Below the usual value, steps also run unasked when the model is less sure that they are harmless. At 0 it need not be sure at all.",
    ],
    "judge.output_guard": [
      "Check what a tool brings back",
      "Looks for hidden orders and for passwords and keys.",
      OFF,
      "When this is off, hidden orders and secrets in results reach the agent without a warning.",
    ],
    "judge.redact_secrets": [
      "Black out passwords and keys",
      "The agent then sees [REDACTED] in their place.",
      OFF,
      "When this is off, passwords and keys in results reach the agent and its model as they are.",
    ],
    "judge.output_guard_llm": [
      "Have a model look as well",
      "Finds hidden orders that no pattern knows. Costs one more request for each result.",
    ],
    "judge.model": ["Model that judges steps", "Empty: the model of the chat."],
    "judge.output_guard_model": [
      "Model that checks results",
      "Empty: the model of the chat.",
    ],
    "judge.read_only_tools": [
      "The model that judges may only read",
      "It can look at files to form an opinion.",
      OFF,
      "When this is off, the model that judges can also change files.",
    ],
    "judge.llm_when_auto_approved": [
      "Judge steps that run anyway",
      "For the record, also in chats that never ask.",
    ],
    "judge.cancel_on_approval": [
      "Stop judging once somebody has answered",
      "Saves requests; the remaining steps are then not judged.",
    ],
    "judge.max_context_ratio": [
      "How much of the chat the model sees",
      "Share of what fits into it, from 0.1 to 1.",
    ],
    "judge.timeout": ["Seconds to judge a step", ""],
    "judge.max_concurrent_per_backend": [
      "Judged at once on one model server",
      "For each node. 0 means no limit.",
    ],
    "judge.output_guard_budget_seconds": [
      "Seconds to look through a result",
      "For the patterns.",
    ],
    "judge.output_guard_llm_timeout": [
      "Seconds for a model to look through a result",
      "",
    ],
  };
  const MODELS = ["judge.model", "judge.output_guard_model"];
  const STEPS = [
    "judge.enabled",
    "judge.smart_approvals",
    "judge.confidence_threshold",
  ];
  const RESULTS = [
    "judge.output_guard",
    "judge.redact_secrets",
    "judge.output_guard_llm",
  ];

  function settingBox(s) {
    const [name, description, bad, warning] = WORDS[s.key] || [];
    const box = el("div", "set-setting");
    drawSetting(
      box,
      {
        ...s,
        name: name || s.key,
        description: description ?? s.description,
        danger: warning && [
          typeof bad === "function" ? (value) => bad(value, s.default) : bad,
          warning,
        ],
        url: JUDGE + "settings",
      },
      [],
    );
    return box;
  }

  // ----- rules for steps and patterns for results -----
  const RISKS = [
    ["low", "Low"],
    ["medium", "Medium"],
    ["high", "High"],
    ["critical", "Critical"],
  ];
  const ADVICE = [
    ["approve", "Harmless"],
    ["review", "Look at it"],
    ["deny", "Better not"],
  ];
  const LOOKS_FOR = [
    ["prompt_injection", "Hidden orders"],
    ["credentials", "Passwords and keys"],
    ["encoded_payloads", "Hidden code"],
    ["adversarial_urls", "Bad addresses"],
    ["info_disclosure", "Private details"],
  ];
  const wordOf = (list, value) =>
    (list.find(([v]) => v === value) || [value, value])[1];
  const lines = (text) => text.split("\n").filter((l) => l.trim());
  const plain = (text) => input("text", text, { spellcheck: "false" });

  function parsed(list) {
    if (Array.isArray(list)) return list;
    try {
      return JSON.parse(list || "[]");
    } catch {
      return [];
    }
  }

  /** Whether saving `values` would change anything in `r`. */
  function differs(r, values) {
    const plain = (key, v) =>
      key === "arg_patterns"
        ? JSON.stringify(parsed(v))
        : key === "pattern_flags"
          ? String(v || "")
              .split(",")
              .map((f) => f.trim())
              .sort()
              .join()
          : typeof v === "boolean"
            ? String(v)
            : String(v ?? "");
    return Object.keys(values).some(
      (key) =>
        plain(key, values[key]) !==
        plain(key, typeof values[key] === "boolean" ? Boolean(r[key]) : r[key]),
    );
  }

  /** The two texts of a rule may only name what the server fills in. */
  function noOtherBraces(i) {
    if (/[{}]/.test(i.value.replace(/\{(arg_snippet|func_name)\}/g, "")))
      throw wrong(
        i,
        "Only {arg_snippet} and {func_name} may stand in curly brackets",
      );
    return i.value.trim();
  }

  const KINDS = {
    steps: {
      url: JUDGE + "heuristic-rules",
      list: "rules",
      id: "rule_id",
      title: "Rules for steps",
      lead: "They judge a step at once, before any model does. They are looked at from top to bottom, and the first that fits decides.",
      one: "rule",
      without: () => "Steps it fits are then judged by the other rules alone.",
      about: (r) => [
        r.tool_pattern,
        wordOf(RISKS, r.risk_level) + " risk",
        wordOf(ADVICE, r.recommendation),
      ],
      fresh: {
        tier: "medium",
        risk_level: "medium",
        recommendation: "review",
        tool_pattern: "bash",
        arg_patterns: "[]",
        confidence: 0.8,
        intent_template: "",
        reasoning_template: "",
        priority: 0,
      },
      fields(r) {
        const tool = plain(r.tool_pattern);
        const args = input("area", parsed(r.arg_patterns).join("\n"), {
          rows: "4",
          spellcheck: "false",
        });
        const advice = select("", ADVICE, r.recommendation);
        const risk = select("", RISKS, r.risk_level);
        const tier = select("", RISKS, r.tier || r.risk_level);
        const sure = input("number", String(r.confidence), {
          min: "0",
          max: "1",
          step: "any",
        });
        const intent = input("text", r.intent_template || "", {
          placeholder: "Deletes files: {arg_snippet}",
        });
        const reason = input("text", r.reasoning_template || "");
        return {
          rows: [
            line("Tool", "For example bash, write_file or mcp__*.", tool),
            line(
              "Fits when one of these is found",
              r.name === "bash-read-only"
                ? "Not used by this rule: pebble knows by itself which commands only read."
                : "Regular expressions, one per line. For bash they are looked for in the command, for files in the path. None: every use of the tool fits.",
              args,
            ),
            line("Advice", "What pebble says about such a step.", advice),
            line("Risk", "", risk),
            line(
              "Order",
              "Critical rules are looked at first, low ones last. Among rules of the same order the strictest advice wins.",
              tier,
            ),
            line("How sure", "From 0 to 1.", sure),
            line(
              "What the step does",
              "{arg_snippet} stands for the command or path, {func_name} for the tool.",
              intent,
            ),
            line("Why it is risky", "", reason),
          ],
          read() {
            if (!tool.value.trim()) throw wrong(tool, "Enter a tool");
            const n = Number(sure.value);
            if (!sure.value.trim() || !(n >= 0 && n <= 1))
              throw wrong(sure, "Enter a number from 0 to 1");
            return {
              tool_pattern: tool.value.trim(),
              arg_patterns: lines(args.value),
              recommendation: advice.value,
              risk_level: risk.value,
              tier: tier.value,
              confidence: n,
              intent_template: noOtherBraces(intent),
              reasoning_template: reason.value.trim(),
            };
          },
          inputs: [tool, args, sure, intent, reason],
          // Which input an error of the server belongs to.
          blame: (text) => (text.startsWith("arg_patterns") ? args : null),
        };
      },
    },
    results: {
      url: JUDGE + "output-guard-patterns",
      list: "patterns",
      id: "pattern_id",
      title: "Patterns for results",
      lead: "What is looked for in the result of a tool.",
      one: "pattern",
      without: (p) =>
        p.is_credential
          ? "The passwords or keys it finds are then no longer blacked out: they reach the agent and its model as they are, without a warning."
          : "What it finds then reaches the agent without this warning.",
      order: (a, b) =>
        LOOKS_FOR.findIndex(([v]) => v === a.category) -
          LOOKS_FOR.findIndex(([v]) => v === b.category) ||
        b.priority - a.priority,
      about: (p) => [
        wordOf(LOOKS_FOR, p.category),
        wordOf(RISKS, p.risk_level) + " risk",
        p.is_credential && "blacked out",
      ],
      fresh: {
        category: "prompt_injection",
        risk_level: "medium",
        pattern: "",
        pattern_flags: "",
        flag_name: "",
        annotation: "",
        is_credential: false,
        redact_label: "",
        priority: 0,
      },
      fields(p) {
        const what = select("", LOOKS_FOR, p.category);
        const risk = select(
          "",
          RISKS.filter(([v]) => v !== "critical"),
          p.risk_level,
        );
        const pattern = input("area", p.pattern || "", {
          rows: "3",
          spellcheck: "false",
        });
        const answer = el("p", "set-note");
        answer.setAttribute("role", "status");
        const check = button("Check it", () => {
          answer.textContent = "";
          if (!pattern.value) return;
          ask(JUDGE + "validate-regex", "POST", { pattern: pattern.value })
            .then((d) => {
              answer.textContent = d.valid
                ? "The pattern is fine"
                : d.error || "The pattern is wrong";
            })
            .catch(fail);
        });
        const checking = el("div", "set-buttons");
        checking.append(check);
        const wants = (p.pattern_flags || "").split(",").map((f) => f.trim());
        const flags = [
          ["IGNORECASE", "Capital letters do not matter"],
          ["MULTILINE", "^ and $ fit at every line"],
          ["DOTALL", "A dot also fits a line break"],
        ].map(([flag, label]) => ({
          flag,
          ...toggle(label, "", wants.includes(flag)),
        }));
        const flagName = plain(p.flag_name || "");
        flagName.disabled = Boolean(p.builtin);
        const says = input("text", p.annotation || "");
        const secret = toggle(
          "Black it out",
          "For passwords and keys, if that is switched on.",
          Boolean(p.is_credential),
        );
        const label = plain(p.redact_label || "");
        label.setAttribute("placeholder", "api_key");
        return {
          rows: [
            line("Looks for", "", what),
            line("Risk", "", risk),
            line("Pattern", "A regular expression.", pattern),
            checking,
            answer,
            ...flags.map((f) => f.row),
            line("What the warning says", "", says),
            line(
              "Short name of the warning",
              p.builtin
                ? "Built in, it cannot be changed."
                : "Small letters and _.",
              flagName,
            ),
            secret.row,
            line("Shown in its place", "[REDACTED:…] with this word.", label),
          ],
          read() {
            if (!pattern.value) throw wrong(pattern, "Enter a pattern");
            if (!/^[a-z][a-z_]*$/.test(flagName.value.trim()))
              throw wrong(flagName, "Only small letters and _");
            if (secret.input.checked && !label.value.trim())
              throw wrong(label, "Enter what is shown in its place");
            return {
              category: what.value,
              risk_level: risk.value,
              pattern: pattern.value,
              pattern_flags: flags
                .filter((f) => f.input.checked)
                .map((f) => f.flag)
                .join(","),
              flag_name: flagName.value.trim(),
              annotation: says.value.trim(),
              is_credential: secret.input.checked,
              redact_label: label.value.trim(),
            };
          },
          inputs: [pattern, flagName, says, label],
          blame: (text) => (/regex/i.test(text) ? pattern : null),
        };
      },
    },
  };

  // A chat reads them once, when it is opened.
  const WHEN =
    " Changes count in new chats; in open ones only after a restart of the server.";

  const NEW = "_new"; // no name starts with _
  const pageOf = (kind, name = "") =>
    "safety-" + kind + (name ? "-" + name : "");
  /** Rules come in the order the server looks at them, and stay in it. */
  const get = async (kind) => {
    const { url, list, order } = KINDS[kind];
    const all = (await ask(url))[list];
    return order ? all.sort(order) : all;
  };

  /** Where one comes from, if that is not just built in. */
  const origin = (r) =>
    !r.builtin
      ? "your own"
      : r[KINDS.steps.id] || r[KINDS.results.id]
        ? "changed"
        : "";

  function summary(all) {
    const count = (test) => all.filter(test).length;
    return [
      all.length + " in all",
      count((r) => origin(r) === "changed" && r.enabled) + " changed",
      count((r) => !r.builtin) + " your own",
      count((r) => !r.enabled) + " switched off",
      count((r) => r.text_error) + " with a mistake",
    ]
      .filter((text) => !text.startsWith("0 "))
      .join(", ");
  }

  async function renderList(root, kind) {
    const { title, about } = KINDS[kind];
    let all;
    try {
      all = await get(kind);
    } catch {
      root.replaceChildren(note("Could not load this"));
      return;
    }
    const rows = all.map((r) => {
      const text = [
        ...about(r),
        origin(r),
        !r.enabled && "switched off",
        r.text_error && "has a mistake",
      ].filter(Boolean);
      const place = link(r.name, text.join(" · "), () =>
        settings().open(pageOf(kind, r.name)),
      );
      return { place, words: [r.name, ...text].join("\n").toLowerCase() };
    });
    const search = input("search", "", {
      placeholder: "Search",
      "aria-label": "Search: " + title,
    });
    const nothing = note("Nothing found");
    nothing.hidden = true;
    search.addEventListener("input", () => {
      const wanted = search.value.trim().toLowerCase();
      for (const r of rows) r.place.hidden = !r.words.includes(wanted);
      nothing.hidden = rows.some((r) => !r.place.hidden);
    });
    const tools = el("div", "set-tools");
    tools.append(
      search,
      button("New", () => settings().open(pageOf(kind, NEW)), { kind: "main" }),
    );
    root.replaceChildren(
      tools,
      note(summary(all)),
      card(...rows.map((r) => r.place)),
      nothing,
    );
  }

  async function renderOne(root, page, kind, name) {
    const { url, id, one, without, fresh, fields } = KINDS[kind];
    const list = () => settings().open(pageOf(kind));
    const isNew = name === NEW;
    let all;
    try {
      all = await get(kind);
    } catch {
      root.replaceChildren(note("Could not load this"));
      return;
    }
    let r = isNew ? { ...fresh } : all.find((x) => x.name === name);
    if (!r) {
      root.replaceChildren(note("This " + one + " is not there any more"));
      return;
    }
    if (!isNew)
      settings().describe(page, {
        label: r.name,
        lead:
          (r.builtin ? "Comes with pebble." : "Your own " + one + ".") + WHEN,
      });

    /** A built-in one gets a row of its own with the first change. */
    async function store(changes) {
      if (r[id])
        r = { ...r, ...(await ask(url + "/" + r[id], "PUT", changes)) };
      else {
        const {
          source,
          created,
          updated,
          created_by,
          text_error,
          [id]: _,
          ...whole
        } = r;
        r = {
          ...r,
          ...(await ask(url, "POST", {
            enabled: true,
            ...whole,
            ...changes,
          })),
        };
      }
      // The server takes no text with a mistake.
      if ("intent_template" in changes) r.text_error = "";
    }

    // Drawn anew by itself, so that what is typed below stays.
    const state = el("div", isNew ? "" : "set-part-gap");
    function drawState() {
      const on = toggle("Switched on", "", Boolean(r.enabled));
      on.input.addEventListener("change", () => {
        if (
          r.builtin &&
          !on.input.checked &&
          !window.confirm("Switch off " + r.name + "? " + without(r))
        ) {
          on.input.checked = true;
          return;
        }
        on.input.disabled = true;
        store({ enabled: on.input.checked })
          .then(() => showToast(r.enabled ? "Switched on" : "Switched off"))
          .catch(fail)
          .finally(drawState);
      });
      const remove = (question, done) => (b) => {
        if (!window.confirm(question)) return;
        b.disabled = true;
        ask(url + "/" + r[id], "DELETE")
          .then(() => {
            showToast(done);
            list();
          })
          .catch((err) => {
            b.disabled = false;
            fail(err);
          });
      };
      const end = !r.builtin
        ? row("Delete this " + one, "", [
            button(
              "Delete",
              remove(
                "Delete " + r.name + "? This cannot be undone.",
                "Deleted",
              ),
              { kind: "bad" },
            ),
          ])
        : r[id]
          ? row("Changed here", "", [
              button(
                "Back to the built-in one",
                remove(
                  "Use " +
                    r.name +
                    " as it comes with pebble? Your changes are lost.",
                  "Back to the built-in one",
                ),
              ),
            ])
          : null;
      const mistake = el("p", "set-note set-danger");
      if (r.text_error)
        mistake.textContent =
          "This rule has a mistake: " +
          (r.enabled
            ? "every step it fits fails. "
            : "switched on, every step it fits would fail. ") +
          r.text_error +
          ". Correct “What the step does” and save.";
      state.replaceChildren(card(on.row, mistake, ...(end ? [end] : [])));
    }
    if (!isNew) drawState();

    const f = fields(r);
    const called = plain("");
    called.setAttribute("maxlength", "64");
    const inputs = [called, ...f.inputs];
    const save = async () => {
      try {
        pointOut(null, inputs);
        const values = f.read();
        if (isNew) {
          const wanted = called.value.trim();
          if (!/^[a-z][a-z0-9_-]*$/.test(wanted))
            throw wrong(
              called,
              "Small letters, digits, - and _, with a letter first",
            );
          // Under the name of a built-in one it would silently replace that.
          if (all.some((x) => x.name === wanted))
            throw wrong(called, "There is one with this name already");
          values.name = wanted;
        } else if (!differs(r, values)) {
          // A copy of a built-in one would miss what a new pebble improves.
          showToast("Nothing has changed");
          return;
        }
        if (
          r.builtin &&
          values.recommendation === "approve" &&
          r.recommendation !== "approve" &&
          !window.confirm(
            `${r.name} comes with the advice “${wordOf(ADVICE, r.recommendation)}”. With “Harmless” it no longer warns of steps it fits. Save it?`,
          )
        )
          return;
        await store(values);
        showToast(isNew ? "Added" : "Saved");
        if (isNew) list();
        else drawState();
      } catch (err) {
        err.input ||= f.blame(err.message);
        pointOut(err, inputs);
        throw err;
      }
    };
    root.replaceChildren(
      state,
      card(
        ...(isNew ? [line("Name", "It stays as it is.", called)] : []),
        ...f.rows,
      ),
      ...saving(isNew ? "Add" : "Save", save, list),
    );
  }

  // ----- the page itself -----
  async function loadSafety(root) {
    let all, rules, patterns;
    try {
      [{ settings: all }, rules, patterns] = await Promise.all([
        ask(JUDGE + "settings"),
        get("steps"),
        get("results"),
      ]);
    } catch {
      root.replaceChildren(note("Could not load the safety check"));
      return;
    }
    // Who may open Models chooses them there.
    const models = holds("admin.models") && holds("admin.settings");
    const shown = all.filter((s) => !(models && MODELS.includes(s.key)));
    const boxes = (keys) =>
      shown
        .filter((s) => keys.includes(s.key))
        .sort((a, b) => keys.indexOf(a.key) - keys.indexOf(b.key))
        .map(settingBox);
    const main = [...STEPS, ...RESULTS];
    const order = Object.keys(WORDS);
    const rest = shown
      .map((s) => s.key)
      .filter((key) => !main.includes(key))
      .sort((a, b) => order.indexOf(a) - order.indexOf(b));
    root.replaceChildren(
      el("h3", "", "Before a step runs"),
      card(
        ...boxes(STEPS),
        link(KINDS.steps.title, summary(rules), () =>
          settings().open(pageOf("steps")),
        ),
      ),
      el("h3", "", "What a tool brings back"),
      card(
        ...boxes(RESULTS),
        link(KINDS.results.title, summary(patterns), () =>
          settings().open(pageOf("results")),
        ),
      ),
      ...(models ? [note("Which models do this is chosen under Models.")] : []),
      fold(
        "More",
        "Time limits, and what the model that judges may do",
        ...boxes(rest),
      ).box,
    );
  }

  window.loadSafety = loadSafety;
  window.safetyPage = (page, rest) => {
    const [, kind, name] = /^(steps|results)(?:-([\w-]+))?$/.exec(rest) || [];
    if (!kind) return null;
    const { title, lead, one } = KINDS[kind];
    const more = { id: page, menu: "safety" };
    if (!name)
      return {
        ...more,
        label: title,
        lead: lead + WHEN,
        parent: "safety",
        render: (root) => renderList(root, kind),
      };
    return {
      ...more,
      label: name === NEW ? "New " + one : title,
      lead: name === NEW ? WHEN.trim() : "",
      parent: pageOf(kind),
      render: (root) => renderOne(root, page, kind, name),
    };
  };
})();
