"use strict";
/* Settings, Tool rules and Prompt rules: two lists, and a page for each rule. */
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
  const settings = () => window.TS_SHELL.settings;
  const at = (rules, id) => rules.url + "/" + encodeURIComponent(id);

  const ACTIONS = [
    ["ask", "Ask as usual"],
    ["allow", "Allow it"],
    ["deny", "Forbid it"],
  ];
  const DOES = {
    ask: "Asks as usual before ",
    allow: "Allows ",
    deny: "Forbids ",
  };

  const strict = (r) => ({ deny: 0, allow: 2 })[r.action] ?? 1;

  /** Does `a` come before `b`?  As TOOL_POLICY_ORDER has it on the server; a new rule is the youngest. */
  function isBefore(a, b) {
    if (a.priority !== b.priority) return a.priority > b.priority;
    if (strict(a) !== strict(b)) return strict(a) < strict(b);
    if (!a.policy_id || !b.policy_id) return Boolean(a.policy_id);
    return a.created === b.created
      ? a.policy_id < b.policy_id
      : a.created < b.created;
  }

  /** Can both fit the same tool?  In doubt yes: then it only asks once more. */
  function mayMeet(a, b) {
    const [p, q] = [a, b].map((r) => r.tool_pattern.split(/[*?[]/)[0]);
    const exact = [p === a.tool_pattern, q === b.tool_pattern];
    if (exact[0] && exact[1]) return p === q;
    if (exact[0]) return p.startsWith(q);
    if (exact[1]) return q.startsWith(p);
    return p.startsWith(q) || q.startsWith(p);
  }

  /** What to ask before `now` takes the place of `was` (either may be missing); "" if it loosens nothing. */
  function loosens(was, now, others) {
    const before = was?.enabled ? was : null;
    const after = now?.enabled ? now : null;
    const same = before?.tool_pattern === after?.tool_pattern;
    const says = [];
    if (before && !strict(before)) {
      if (!after || strict(after) || !same)
        says.push("This rule then no longer forbids " + before.tool_pattern + ".");
      else if (after.priority < before.priority)
        says.push(
          "This rule then counts later, and another one may allow " +
            before.tool_pattern +
            ".",
        );
    }
    if (after?.action === "allow") {
      const everything = /^[*?]+$/.test(after.tool_pattern);
      if (was ? before?.action !== "allow" || !same : everything)
        says.push(
          (everything ? "Every tool" : after.tool_pattern) +
            " then runs without asking, for everybody.",
        );
    }
    for (const o of others.filter((one) => one.enabled)) {
      const wasFirst = before && same && isBefore(before, o);
      const isFirst = after && isBefore(after, o);
      // It comes before a stricter rule now.
      if (
        isFirst &&
        strict(after) > strict(o) &&
        mayMeet(after, o) &&
        !(wasFirst && strict(before) >= strict(after))
      )
        says.push(
          `It then counts before “${o.name}”, which ${strict(o) ? "asks as usual before" : "forbids"} ${o.tool_pattern}.`,
        );
      // It asked before a rule that allows, and does not any more.
      if (
        before &&
        strict(before) === 1 &&
        o.action === "allow" &&
        isBefore(before, o) &&
        mayMeet(before, o) &&
        !(isFirst && same)
      )
        says.push(`“${o.name}”, which allows ${o.tool_pattern}, then counts instead.`);
    }
    return says.join(" ");
  }

  const TOOLS = {
    tab: "policies",
    prefix: "tool-rule-",
    url: "/v1/api/admin/policies",
    about:
      "The first rule that fits a tool counts, from the top. A change counts within a minute, also in chats that are running.",
    says: (r) => (DOES[r.action] || r.action + " ") + r.tool_pattern,
    orderAbout:
      "The rule with the highest number comes first. With the same number: forbid, then ask, then allow.",
    empty: { name: "", tool_pattern: "", action: "ask", priority: 0 },
    loosens,
    fields(r, changed) {
      const pattern = input("text", r.tool_pattern, {
        autocomplete: "off",
        spellcheck: "false",
        maxlength: "256",
        placeholder: "bash*",
      });
      const action = select("What it does", ACTIONS, r.action, changed);
      return {
        rows: [
          line(
            "Which tools",
            "The name of a tool. * stands for anything: bash* means all that begin with bash. Forbidding write_file also covers overwrite_file and append_file; to allow those, name them too.",
            pattern,
          ),
          line(
            "What it does",
            "Ask as usual: the chat decides, and one that approves every step does not ask. Allow it: steps that must always ask still do.",
            action,
          ),
        ],
        inputs: [pattern],
        place: (number, others) =>
          place({ ...r, priority: number, action: action.value }, others),
        read() {
          const tool_pattern = pattern.value.trim();
          if (!tool_pattern) throw wrong(pattern, "Say for which tools");
          return { tool_pattern, action: action.value };
        },
      };
    },
  };

  const PROMPTS = {
    tab: "prompt-policies",
    prefix: "prompt-rule-",
    url: "/v1/api/admin/prompt-policies",
    about: "These hold whatever the persona of an agent is.",
    says: (r) =>
      r.tool_gate ? "Told to agents that have " + r.tool_gate : "Told to every agent",
    orderAbout:
      "The rule with the highest number comes last, closest to the conversation.",
    empty: { name: "", content: "", tool_gate: "", priority: 0 },
    unique: true,
    fields(r) {
      const content = input("area", r.content, {
        rows: "12",
        maxlength: "32768",
        spellcheck: "false",
      });
      const gate = input("text", r.tool_gate || "", {
        autocomplete: "off",
        spellcheck: "false",
        placeholder: "Every agent",
      });
      return {
        rows: [
          line("What agents are told", "Markdown is fine.", content),
          line(
            "Only with this tool",
            "The exact name, such as web_search. Empty means every agent.",
            gate,
          ),
        ],
        inputs: [content],
        read() {
          const text = content.value.trim();
          if (!text) throw wrong(content, "Say what agents are told");
          return { content: text, tool_gate: gate.value.trim() };
        },
      };
    },
  };

  // ----- the list -----
  const loader = (rules) => async (root) => {
    let all;
    try {
      ({ policies: all } = await ask(rules.url));
    } catch {
      root.replaceChildren(note("Could not load the rules"));
      return;
    }
    const tools = el("div", "set-tools");
    tools.append(
      button("Add a rule", () => settings().open(rules.prefix + "new"), {
        kind: "main",
      }),
    );
    const rows = all.map((r) =>
      link(r.name, (r.enabled ? "" : "Off · ") + rules.says(r), () =>
        settings().open(rules.prefix + r.policy_id),
      ),
    );
    root.replaceChildren(
      tools,
      rows.length ? card(...rows) : note("There is no rule yet"),
      note(rules.about),
    );
  };

  // ----- one rule -----
  /** Between which others the tool rule `r` comes. */
  function place(r, others) {
    const before = others.filter((o) => isBefore(o, r)).pop();
    const after = others.find((o) => isBefore(r, o));
    const named = (o) => o.name + " (" + o.priority + ")";
    if (!before && !after) return "";
    return (
      [before && "after " + named(before), after && "before " + named(after)]
        .filter(Boolean)
        .join(", ")
        .replace(/^./, (c) => c.toUpperCase()) + "."
    );
  }

  /** Asks before a change takes a protection away. */
  function agreed(rules, was, now, others) {
    const says = rules.loosens?.(was, now, others);
    return !says || window.confirm(says + " Save it?");
  }

  function form(rules, r, others) {
    const id = r.policy_id;
    const back = () => settings().open(rules.tab);
    const name = input("text", r.name, {
      autocomplete: "off",
      maxlength: rules.unique ? "64" : "256",
    });
    const own = rules.fields(r, () => sayPlace());
    const order = input("number", String(r.priority || 0), { step: "1" });
    const orderLine = line("Order", rules.orderAbout, order);
    const where = note("");
    where.setAttribute("role", "status");
    const sayPlace = () => {
      where.textContent = own.place?.(Number(order.value), others) || "";
    };
    order.addEventListener("input", sayPlace);
    sayPlace();

    const inputs = [name, ...own.inputs, order];
    const read = () => {
      const now = { name: name.value.trim() };
      if (!now.name) throw wrong(name, "It needs a name");
      if (rules.unique && others.some((o) => o.name === now.name))
        throw wrong(name, "There is a rule with this name already");
      Object.assign(now, own.read());
      now.priority = Number(order.value);
      if (!order.value.trim() || !Number.isInteger(now.priority))
        throw wrong(order, "The order is a whole number");
      return now;
    };
    const save = async () => {
      let now;
      try {
        now = read();
      } catch (problem) {
        pointOut(problem, inputs);
        throw problem;
      }
      pointOut(null, inputs);
      const was = id ? r : null;
      if (!agreed(rules, was, { ...r, enabled: true, ...was, ...now }, others))
        return;
      await ask(id ? at(rules, id) : rules.url, id ? "PUT" : "POST", now);
      showToast(id ? "Rule saved" : "Rule added");
      back();
    };
    return [
      card(line("Name", "", name), ...own.rows, orderLine),
      where,
      ...saving(id ? "Save" : "Add", save, back),
    ];
  }

  function onCard(rules, r, others) {
    const { row: on, input: box } = toggle(
      "Switched on",
      "Off, it stays here and does nothing.",
      Boolean(r.enabled),
    );
    box.addEventListener("change", () => {
      const enabled = box.checked;
      if (!agreed(rules, r, { ...r, enabled }, others)) {
        box.checked = !enabled;
        return;
      }
      box.disabled = true;
      ask(at(rules, r.policy_id), "PUT", { enabled })
        .then(() => {
          r.enabled = enabled;
          showToast(enabled ? "Rule is on" : "Rule is off");
        })
        .catch((err) => {
          box.checked = !enabled;
          showToast(err.message, "error");
        })
        .finally(() => (box.disabled = false));
    });
    return card(on);
  }

  function endCard(rules, r, others) {
    const remove = (b) => {
      const question = [
        "Delete the rule " + r.name + "?",
        rules.loosens?.(r, null, others),
        "This cannot be undone.",
      ];
      if (!window.confirm(question.filter(Boolean).join(" "))) return;
      b.disabled = true;
      ask(at(rules, r.policy_id), "DELETE")
        .then(() => {
          showToast("Rule deleted");
          settings().open(rules.tab);
        })
        .catch((err) => {
          b.disabled = false;
          showToast(err.message, "error");
        });
    };
    return card(
      row("Delete this rule", "", [button("Delete", remove, { kind: "bad" })]),
    );
  }

  const pageOf = (rules) => (page, id) => ({
    id: page,
    label: id === "new" ? "New rule" : "Rule",
    lead: "",
    parent: rules.tab,
    menu: "rules",
    render: async (root) => {
      let all;
      try {
        ({ policies: all } = await ask(rules.url));
      } catch {
        root.replaceChildren(note("Could not load this rule"));
        return;
      }
      if (id === "new") {
        root.replaceChildren(...form(rules, rules.empty, all));
        return;
      }
      const rule = all.find((r) => r.policy_id === id);
      if (!rule) {
        root.replaceChildren(note("This rule is not there any more"));
        return;
      }
      const others = all.filter((r) => r !== rule);
      settings().describe(page, { label: rule.name, lead: rules.says(rule) });
      root.replaceChildren(
        onCard(rules, rule, others),
        ...form(rules, rule, others),
        el("h3", "", "When it is no longer needed"),
        endCard(rules, rule, others),
      );
    },
  });

  window.loadToolRules = loader(TOOLS);
  window.loadPromptRules = loader(PROMPTS);
  window.toolRulePage = pageOf(TOOLS);
  window.promptRulePage = pageOf(PROMPTS);
})();
