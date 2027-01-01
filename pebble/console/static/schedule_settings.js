"use strict";
/* Settings, Schedules and watches: what runs by itself. */
(function () {
  const { el, card, row, button, link, toggle, field, saving, note, ask, holds } =
    window.SettingsUI;
  const { panel, removing, time } = window.SettingsUI;
  const SCHEDULES = "/v1/api/admin/schedules";
  const WATCHES = "/v1/api/admin/watches";
  const settings = () => window.TS_SHELL.settings;
  const urlOf = (id) => SCHEDULES + "/" + encodeURIComponent(id);

  const two = (n) => String(n).padStart(2, "0");
  const local = (text) =>
    text ? time(text).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "";

  // ----- When it runs -----
  const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  const HOWS = [
    ["daily", "Every day"],
    ["weekly", "On certain days of the week"],
    ["monthly", "Once a month"],
    ["interval", "Again and again"],
    ["once", "One time"],
    ["cron", "Own pattern (cron)"],
  ];

  // A pattern starts anew each hour and each day: "every 90 minutes" would run
  // every hour, "every 5 hours" also at midnight.
  const EVEN = { minutes: 60, hours: 24 };
  const isEven = (n, unit) =>
    n > 0 && EVEN[unit] % n === 0 && !(unit === "minutes" && n === 60);

  /** The way to say it that fits a stored pattern; what fits none is "cron". */
  function readPattern(pattern) {
    let m = /^(\d{1,2}) (\d{1,2}) \* \* \*$/.exec(pattern);
    if (m) return { how: "daily", at: two(m[2]) + ":" + two(m[1]) };
    m = /^(\d{1,2}) (\d{1,2}) \* \* ([0-7](?:,[0-7])*)$/.exec(pattern);
    if (m)
      return {
        how: "weekly",
        at: two(m[2]) + ":" + two(m[1]),
        days: m[3].split(",").map((d) => d % 7), // 7 is Sunday too
      };
    m = /^(\d{1,2}) (\d{1,2}) (\d{1,2}) \* \*$/.exec(pattern);
    if (m) return { how: "monthly", at: two(m[2]) + ":" + two(m[1]), day: m[3] };
    m = /^0 \*\/(\d+) \* \* \*$/.exec(pattern);
    if (m && isEven(+m[1], "hours"))
      return { how: "interval", every: m[1], unit: "hours" };
    m = /^\*\/(\d+) \* \* \* \*$/.exec(pattern);
    if (m && isEven(+m[1], "minutes"))
      return { how: "interval", every: m[1], unit: "minutes" };
    return { how: "cron", pattern };
  }

  function whenInWords(s) {
    if (s.schedule_type === "at") return "Once, " + local(s.at_time);
    const p = readPattern(s.cron_expr);
    if (p.how === "daily") return "Every day at " + p.at + " UTC";
    if (p.how === "weekly")
      return p.days.map((d) => DAYS[d]).join(", ") + " at " + p.at + " UTC";
    if (p.how === "monthly")
      return "Every month on day " + p.day + " at " + p.at + " UTC";
    if (p.how === "interval")
      return "Every " + (p.every === "1" ? p.unit.slice(0, -1) : p.every + " " + p.unit);
    return "Pattern " + s.cron_expr;
  }

  /** It ran at its one time; not one that somebody switched off before that. */
  const isDone = (s) =>
    !s.enabled &&
    s.schedule_type === "at" &&
    Boolean(s.last_run) &&
    time(s.last_run) >= time(s.at_time);

  const stateOf = (s) => {
    if (s.enabled) return s.next_run ? "next " + local(s.next_run) : "on";
    return isDone(s) ? "done" : "off";
  };

  // ----- Parts of the form -----
  function select(label, options, value) {
    const box = el("label", "set-field");
    const input = el("select");
    for (const [key, words] of options) {
      const option = el("option", "", words);
      option.value = key;
      input.append(option);
    }
    input.value = value;
    box.append(el("span", "", label), input);
    return { box, input };
  }

  /** A choice from the server's list.  A stored value that is not in it, or
      whose list this person may not see, stays as it is. */
  function choiceFrom(label, none, chosen, list) {
    const options = [["", none], ...list];
    if (chosen && !list.some(([key]) => key === chosen))
      options.push([chosen, chosen + " (as now)"]);
    return select(label, options, chosen);
  }

  function timing(s, changed) {
    const known =
      s.schedule_type === "at"
        ? { how: "once" }
        : s.cron_expr
          ? readPattern(s.cron_expr)
          : { how: "daily" };
    const how = select("It runs", HOWS, known.how);
    const at = field("At, in UTC", "time");
    at.input.value = known.at || "06:00";
    const days = new Set(known.days);
    const dayBox = el("div", "set-field");
    const dayRow = el("div", "set-seg set-days");
    dayRow.setAttribute("role", "group");
    dayRow.setAttribute("aria-label", "On");
    for (const d of [1, 2, 3, 4, 5, 6, 0]) {
      const one = el("label");
      const input = el("input");
      input.type = "checkbox";
      input.checked = days.has(d);
      input.addEventListener("change", () => {
        if (input.checked) days.add(d);
        else days.delete(d);
        changed();
      });
      one.append(input, DAYS[d]);
      dayRow.append(one);
    }
    dayBox.append(el("span", "", "On"), dayRow);
    const day = field("On day", "number", { min: 1, max: 31 });
    day.input.value = known.day || "1";
    const every = field("Every", "number", { min: 1 });
    every.input.value = known.every || "4";
    const unit = select(
      "Of these",
      [
        ["hours", "Hours"],
        ["minutes", "Minutes"],
      ],
      known.unit || "hours",
    );
    const once = field("On, in your own time", "datetime-local");
    if (s.at_time) {
      const d = time(s.at_time);
      once.input.value =
        [d.getFullYear(), two(d.getMonth() + 1), two(d.getDate())].join("-") +
        "T" +
        two(d.getHours()) +
        ":" +
        two(d.getMinutes());
    }
    const pattern = field("Minute, hour, day, month, day of the week, in UTC", "text", {
      placeholder: "0 9 * * MON-FRI",
      autocomplete: "off",
      spellcheck: "false",
    });
    pattern.input.value = known.pattern || "";

    const uses = {
      daily: [at],
      weekly: [{ box: dayBox }, at],
      monthly: [day, at],
      interval: [every, unit],
      once: [once],
      cron: [pattern],
    };
    const parts = [{ box: dayBox }, day, at, every, unit, once, pattern];
    const fit = () => {
      const used = uses[how.input.value].map((p) => p.box);
      for (const p of parts) p.box.hidden = !used.includes(p.box);
    };
    how.input.addEventListener("change", () => {
      fit();
      changed();
    });
    for (const p of [at, day, every, unit, once, pattern])
      p.input.addEventListener("input", changed);
    fit();

    const cron = (cron_expr) => ({ schedule_type: "cron", cron_expr, at_time: "" });
    /** What the server is sent; an error says what is missing. */
    function value() {
      const mode = how.input.value;
      if (mode === "once") {
        const d = new Date(once.input.value);
        if (isNaN(d)) throw new Error("Choose a day and a time");
        const at_time = d.toISOString().replace(/\.\d{3}Z$/, "+00:00");
        return { schedule_type: "at", cron_expr: "", at_time };
      }
      if (mode === "cron") {
        const text = pattern.input.value.trim();
        if (!text) throw new Error("The pattern is missing");
        return cron(text);
      }
      if (mode === "interval") {
        const n = Number(every.input.value);
        if (!(Number.isInteger(n) && n > 0)) throw new Error("Every how many?");
        const of = unit.input.value;
        if (!isEven(n, of))
          throw new Error(
            of === "hours"
              ? "Hours can be 1, 2, 3, 4, 6, 8, 12 or 24, so that they fit into a day"
              : "Minutes can be 1, 2, 3, 4, 5, 6, 10, 12, 15, 20 or 30, so that they fit into an hour",
          );
        return cron(
          of === "hours" ? `0 */${n} * * *` : `*/${n} * * * *`,
        );
      }
      if (!/^\d\d:\d\d/.test(at.input.value)) throw new Error("Choose a time");
      const [h, min] = at.input.value.split(":").map(Number);
      if (mode === "daily") return cron(`${min} ${h} * * *`);
      if (mode === "weekly") {
        if (!days.size) throw new Error("Choose at least one day");
        return cron(`${min} ${h} * * ${[...days].sort().join()}`);
      }
      const n = Number(day.input.value);
      if (!(Number.isInteger(n) && n > 0 && n < 32))
        throw new Error("The day is a number from 1 to 31");
      return cron(`${min} ${h} ${n} * *`);
    }
    return { boxes: [how.box, ...parts.map((p) => p.box)], value };
  }

  /** The next times, asked from the server while somebody chooses. */
  function preview() {
    const box = note("");
    box.setAttribute("role", "status");
    let asked = 0;
    let timer = null;
    const show = (value) => {
      const mine = ++asked;
      clearTimeout(timer);
      let when;
      try {
        when = value();
      } catch (err) {
        box.textContent = err.message;
        return;
      }
      timer = setTimeout(async () => {
        let words;
        try {
          const { valid, next, error } = await ask(SCHEDULES + "/preview", "POST", when);
          words = valid ? "Next, in your time: " + next.map(local).join("; ") : error;
        } catch {
          words = "Could not ask when it would run";
        }
        if (mine === asked) box.textContent = words;
      }, 250);
    };
    return { box, show };
  }

  const PLACES = [
    ["discord channel_id", "Discord channel"],
    ["discord user_id", "Discord person"],
    ["slack channel_id", "Slack channel"],
    ["slack user_id", "Slack person"],
  ];

  function tells(targets) {
    const box = el("div", "set-field");
    const rows = [];
    const add = (target = {}) => {
      const kind = "user_id" in target ? "user_id" : "channel_id";
      const line = el("div", "set-tell");
      const where = el("select");
      where.setAttribute("aria-label", "Where to");
      for (const [key, words] of PLACES) {
        const option = el("option", "", words);
        option.value = key;
        where.append(option);
      }
      where.value = (target.channel_type || "discord") + " " + kind;
      const id = el("input", "set-input");
      id.type = "text";
      id.placeholder = "ID in that app";
      id.spellcheck = false;
      id.setAttribute("aria-label", "ID in that app");
      id.value = target[kind] || "";
      const mine = { where, id };
      rows.push(mine);
      const away = button(
        "Remove",
        () => {
          rows.splice(rows.indexOf(mine), 1);
          line.remove();
        },
        { name: "this place" },
      );
      line.append(where, id, away);
      box.insertBefore(line, more);
      return id;
    };
    const more = button("Add a place", () => add().focus());
    box.append(el("span", "", "Tell somebody when it is done"), more);
    targets.forEach(add);
    const value = () =>
      rows
        .filter(({ id }) => id.value.trim())
        .map(({ where, id }) => {
          const [channel_type, kind] = where.value.split(" ");
          return { channel_type, [kind]: id.value.trim() };
        });
    return { box, value };
  }

  // ----- The form -----
  const SPREAD = [
    ["auto", "Wherever there is room"],
    ["pool", "Any node"],
    ["all", "On every node"],
    ["node", "On one certain node"],
  ];
  const isNode = (target) => !["auto", "pool", "all"].includes(target);

  async function lists() {
    const get = (url, key, make) =>
      ask(url).then(
        (data) => (data[key] || []).map(make),
        () => [],
      );
    let standard = "";
    const [models, skills, personas, projects] = await Promise.all([
      ask("/v1/api/models").then(
        (data) => {
          standard = data.default_alias || "";
          return (data.models || []).map((m) => [
            m.alias,
            m.alias === m.model ? m.alias : `${m.alias} (${m.model})`,
          ]);
        },
        () => [],
      ),
      get("/v1/api/admin/skills", "skills", (s) => [s.name, s.name]),
      // A schedule starts an ordinary session, never a coordinator.
      ask("/v1/api/personas").then(
        (data) =>
          (data.personas || [])
            .filter((p) => (p.applies_to_kinds || []).includes("interactive"))
            .map((p) => [p.name, p.display_name || p.name]),
        () => [],
      ),
      get("/v1/api/projects", "projects", (p) => [p.project_id, p.name]),
    ]);
    return { models, skills, personas, projects, standard };
  }

  /** `s` is the stored schedule, or null for a new one. */
  async function form(s, done, cancel) {
    const from = await lists();
    const old = s || {};
    const text = (label, value) => {
      const f = field(label, "text", { autocomplete: "off" });
      f.input.value = value || "";
      return f;
    };
    const name = text("Name", old.name);
    const about = text("Description, if you like", old.description);
    const message = el("label", "set-field");
    const words = el("textarea", "set-input");
    words.rows = 4;
    words.value = old.initial_message || "";
    message.append(el("span", "", "What the agent is asked to do"), words);

    const next = preview();
    const when = timing(old, () => next.show(when.value));

    const target = old.target_mode || "auto";
    const where = select("Where", SPREAD, isNode(target) ? "node" : target);
    const node = text("Name of the node", isNode(target) ? target : "");
    const fit = () => (node.box.hidden = where.input.value !== "node");
    where.input.addEventListener("change", fit);
    fit();

    const model = choiceFrom(
      "Model",
      from.standard ? `Standard (${from.standard})` : "Standard",
      old.model || "",
      from.models,
    );
    const persona = choiceFrom("Persona", "Standard", old.persona || "", from.personas);
    const skill = choiceFrom("Skill", "None", old.skill || "", from.skills);
    const project = choiceFrom("Project", "None", old.project_id || "", from.projects);
    const never = toggle(
      "Never ask",
      "Every step runs without asking. Needs the extra right “Turn on full access”. Otherwise a step that has to be approved waits until somebody does.",
      Boolean(old.auto_approve),
    );
    const tell = tells(old.notify_targets || []);

    const save = async () => {
      const body = {
        name: name.input.value.trim(),
        description: about.input.value.trim(),
        initial_message: words.value.trim(),
        target_mode:
          where.input.value === "node" ? node.input.value.trim() : where.input.value,
        model: model.input.value,
        persona: persona.input.value,
        skill: skill.input.value,
        project_id: project.input.value,
        auto_approve: never.input.checked,
        notify_targets: tell.value(),
      };
      if (!body.name) throw new Error("The name is missing");
      if (!body.initial_message) throw new Error("Say what the agent should do");
      Object.assign(body, when.value());
      if (!body.target_mode) throw new Error("The name of the node is missing");
      // It switched itself off after its run; a new time is there to be used.
      const again = s && isDone(s);
      if (again) body.enabled = true;
      const saved = await (s
        ? ask(urlOf(s.task_id), "PUT", body)
        : ask(SCHEDULES, "POST", body));
      showToast(again ? "Saved and switched on" : s ? "Saved" : "Schedule made");
      done(saved);
    };
    next.show(when.value);
    return [
      panel(name.box, about.box, message),
      el("h3", "", "When"),
      panel(...when.boxes, next.box),
      el("h3", "", "How"),
      panel(model.box, persona.box, skill.box, project.box, where.box, node.box, tell.box),
      card(never.row),
      ...saving(s ? "Save" : "Make it", save, cancel),
    ];
  }

  // ----- The list -----
  function scheduleRow(s) {
    const about = s.problem
      ? "Does not run now. " + s.problem
      : whenInWords(s) + ", " + stateOf(s);
    return link(s.name || s.task_id, about, () =>
      settings().open("schedule-" + s.task_id),
    );
  }

  async function renderSchedules(box, root, whole) {
    try {
      const { schedules } = await ask(SCHEDULES);
      const tools = el("div", "set-tools");
      const create = async (b) => {
        b.disabled = true;
        const parts = await form(
          null,
          (made) =>
            made.task_id ? settings().open("schedule-" + made.task_id) : whole(),
          whole,
        );
        root.replaceChildren(...parts);
      };
      tools.append(button("New schedule", create, { kind: "main" }));
      box.replaceChildren(
        tools,
        schedules.length ? card(...schedules.map(scheduleRow)) : note("No schedules yet"),
      );
    } catch {
      box.replaceChildren(note("Could not load the schedules"));
    }
  }

  // ----- One schedule -----
  const nameIn = (list, key) => (list.find(([k]) => k === key) || [, key])[1];

  function runRow(run) {
    const ok = run.status === "dispatched";
    const words = ok ? "Started" : run.status === "failed" ? "Failed" : run.status;
    const tag = el("span", "set-tag" + (ok ? "" : " set-tag--bad"), words);
    const about = [run.node_id && "on " + run.node_id, run.error].filter(Boolean);
    return row(local(run.started), about.join(": "), [tag]);
  }

  const FIRST = 10;
  function runsCard(runs) {
    const box = el("div");
    const show = (count) => {
      box.replaceChildren(card(...runs.slice(0, count).map(runRow)));
      if (runs.length > count) {
        const all = el("div", "set-buttons set-after");
        all.append(button(`Show all ${runs.length}`, () => show(runs.length)));
        box.append(all);
      }
    };
    show(FIRST);
    return box;
  }

  const RIGHTS = ". It runs with their rights.";
  /** Who made it; without the right for users there is only an id. */
  async function makerOf(s) {
    if (!s.created_by) return "Nobody who is still here";
    if (s.created_by === sessionStorage.getItem("ts.user_id"))
      return "You. It runs with your rights.";
    if (!holds("admin.users")) return s.created_by + RIGHTS;
    try {
      const { users } = await ask("/v1/api/admin/users");
      const user = users.find((u) => u.user_id === s.created_by);
      return user
        ? (user.display_name || user.username) + RIGHTS
        : "Somebody who was removed";
    } catch {
      return s.created_by + RIGHTS;
    }
  }

  async function renderSchedule(page, id, root) {
    const again = () => renderSchedule(page, id, root);
    let s, runs, maker;
    try {
      const all = await ask(SCHEDULES); // only the list says what is wrong
      s = all.schedules.find((one) => one.task_id === id);
      if (!s) {
        root.replaceChildren(note("This schedule is not there any more"));
        return;
      }
      [runs, maker] = await Promise.all([
        ask(urlOf(id) + "/runs?limit=50").then(
          (data) => data.runs,
          () => null,
        ),
        makerOf(s),
      ]);
    } catch {
      root.replaceChildren(note("Could not load this schedule"));
      return;
    }
    settings().describe(page, {
      label: s.name || s.task_id,
      lead: s.description || whenInWords(s),
    });

    const on = toggle("Switched on", stateOf(s), s.enabled);
    on.input.addEventListener("change", () => {
      on.input.disabled = true;
      ask(urlOf(id), "PUT", { enabled: on.input.checked })
        .then(() => showToast(on.input.checked ? "Switched on" : "Switched off"))
        .catch((err) => showToast(err.message, "error"))
        .finally(again);
    });
    const change = async (b) => {
      b.disabled = true;
      root.replaceChildren(...(await form(s, again, again)));
    };
    const target = s.target_mode || "auto";
    const unasked = s.auto_approve_tools || [];
    const how = [
      isNode(target) ? "On " + target : nameIn(SPREAD, target),
      s.model && "model " + s.model,
      s.persona && "persona " + s.persona,
      s.skill && "skill " + s.skill,
      s.auto_approve
        ? "never asks"
        : "asks before a step that needs approval" +
          (unasked.length ? ", except for " + unasked.join(", ") : ""),
    ];
    const places = s.notify_targets.map((t) => {
      const kind = "user_id" in t ? "user_id" : "channel_id";
      return nameIn(PLACES, (t.channel_type || "discord") + " " + kind) + " " + t[kind];
    });
    const parts = [];
    if (s.problem) {
      const problem = row("It does not run now", s.problem);
      problem.classList.add("set-row--bad");
      parts.push(card(problem));
    }
    const facts = [
      on.row,
      row("When", whenInWords(s)),
      row("What the agent is asked to do", s.initial_message),
      row("How", how.filter(Boolean).join(", ")),
      row("Made by", maker),
    ];
    if (places.length) facts.push(row("Tells when it is done", places.join(", ")));
    facts.push(
      row("Change this schedule", "", [button("Change", change, { kind: "main" })]),
      row("Delete it", "Its list of runs goes too.", [
        removing(
          "Delete",
          s.name,
          "Delete the schedule " + s.name + "? This cannot be undone.",
          urlOf(id),
          "Schedule deleted",
          again,
        ),
      ]),
    );
    parts.push(card(...facts), el("h3", "", "Runs"));
    if (!runs) parts.push(note("Could not load the runs"));
    else parts.push(runs.length ? runsCard(runs) : note("It has not run yet"));
    root.replaceChildren(...parts);
  }

  window.schedulePage = (page, id) => ({
    id: page,
    label: "Schedule",
    lead: "",
    parent: "automation",
    render: (root) => renderSchedule(page, id, root),
  });

  // ----- Watches -----
  function howOften(seconds) {
    if (!(seconds > 0)) return "";
    if (seconds >= 3600) return "every " + Math.round(seconds / 3600) + " h";
    if (seconds >= 60) return "every " + Math.round(seconds / 60) + " min";
    return "every " + seconds + " s";
  }

  function watchRow(w, again) {
    const name = w.name || w.watch_id;
    const about = [
      howOften(w.interval_secs),
      (w.poll_count || 0) + (w.max_polls ? " of " + w.max_polls : "") + " looks",
      w.stop_on ? "until " + w.stop_on : "until it changes",
      w.node_id && "on " + w.node_id,
    ];
    const stop = (b) => {
      if (!window.confirm("Stop the watch " + name + "?")) return;
      b.disabled = true;
      ask(WATCHES + "/" + encodeURIComponent(w.watch_id) + "/cancel", "POST", {
        node_id: w.node_id || "",
      })
        .then(() => showToast("Watch stopped"))
        .catch((err) => showToast(err.message, "error"))
        .finally(again);
    };
    const r = row(name, about.filter(Boolean).join(", "), [
      w.active ? button("Stop", stop, { kind: "bad", name }) : el("span", "set-tag", "Done"),
    ]);
    if (w.command) r.firstChild.append(el("code", "set-code", w.command));
    return r;
  }

  async function renderWatches(box, chosen = "") {
    try {
      const { watches } = await ask(WATCHES);
      const nodes = [...new Set(watches.map((w) => w.node_id).filter(Boolean))].sort();
      const node = nodes.includes(chosen) ? chosen : "";
      const shown = watches.filter((w) => !node || w.node_id === node);
      const parts = [];
      if (nodes.length > 1) {
        const pick = select(
          "On which node",
          [["", "All nodes"], ...nodes.map((n) => [n, n])],
          node,
        );
        pick.input.addEventListener("change", () => renderWatches(box, pick.input.value));
        const tools = el("div", "set-tools");
        tools.append(pick.box);
        parts.push(tools);
      }
      parts.push(
        shown.length
          ? card(...shown.map((w) => watchRow(w, () => renderWatches(box, node))))
          : note("No watches. An agent makes one when it waits for something."),
      );
      box.replaceChildren(...parts);
    } catch {
      box.replaceChildren(note("Could not load the watches"));
    }
  }

  window.loadAutomation = (root) => {
    const parts = [];
    const loading = [];
    const section = (title, fill) => {
      const box = el("div");
      parts.push(el("h3", "", title), box);
      loading.push(() => fill(box));
    };
    if (holds("admin.schedules"))
      section("Schedules", (box) =>
        renderSchedules(box, root, () => window.loadAutomation(root)),
      );
    if (holds("admin.watches")) section("Watches", (box) => renderWatches(box));
    root.replaceChildren(...parts);
    return Promise.all(loading.map((fill) => fill()));
  };
})();
