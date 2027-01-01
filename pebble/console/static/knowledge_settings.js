"use strict";
/* Settings, Knowledge and Map of skills: a picture of what belongs together,
   the same things as a list, and a page for each note. */
(function () {
  const { el, card, row, button, link, note, input, ask, holds } =
    window.SettingsUI;
  const SVG = "http://www.w3.org/2000/svg";
  const MOST = 60; // beyond this the picture cannot be read any more
  const HUES = [
    "#e8853a",
    "#3ba7bb",
    "#a78bfa",
    "#34a97b",
    "#e0649f",
    "#c79a10",
    "#60a5fa",
    "#fb7185",
  ];
  const settings = () => window.TS_SHELL.settings;
  const many = (n, one, more = one + "s") => n + " " + (n === 1 ? one : more);
  const short = (text, most) =>
    text.length > most ? text.slice(0, most - 1) + "…" : text;
  // Colours come from whoever wrote the note.
  const colour = (text) =>
    /^#(?:[0-9a-f]{3}|[0-9a-f]{6})$/i.test(text || "") ? text : "";

  // A title can hold any letter, an address only a few.
  function pageOf(title) {
    const bytes = String.fromCharCode(...new TextEncoder().encode(title));
    const code = btoa(bytes).replace(/\+/g, "-").replace(/\//g, "_");
    return "note-" + code.replace(/=+$/, "");
  }
  function titleOf(code) {
    try {
      const bytes = atob(code.replace(/-/g, "+").replace(/_/g, "/"));
      return new TextDecoder().decode(
        Uint8Array.from(bytes, (c) => c.charCodeAt(0)),
      );
    } catch {
      return "";
    }
  }
  const openNote = (title) => settings().open(pageOf(title));

  // ----- the picture -----
  /** Gives each node its x and y: one region for each repository.  Nothing is
      left to chance, so the same notes always make the same picture. */
  function arrange(nodes, links, width, height) {
    const groups = Object.create(null); // a name can be "constructor"
    for (const n of nodes) (groups[n.repo || "No repository"] ??= []).push(n);
    const names = Object.keys(groups).sort(
      (a, b) => groups[b].length - groups[a].length || a.localeCompare(b),
    );
    const ring = names.length > 1 ? Math.min(width, height) * 0.34 : 0;
    names.forEach((name, i) => {
      const turn = (2 * Math.PI * i) / names.length - Math.PI / 2;
      const home = {
        x: width / 2 + Math.cos(turn) * ring,
        y: height / 2 + Math.sin(turn) * ring * 0.82,
      };
      groups[name].forEach((n, k) => {
        const a = k * 2.399963229728653;
        const r = 34 * Math.sqrt((k + 1) / groups[name].length) + 8;
        n.x = home.x + Math.cos(a) * r;
        n.y = home.y + Math.sin(a) * r;
        Object.assign(n, { vx: 0, vy: 0, group: name, home });
      });
    });
    const push = (a, b, x, y) => {
      a.vx += x;
      a.vy += y;
      b.vx -= x;
      b.vy -= y;
    };
    for (let step = 0; step < 380; step++) {
      nodes.forEach((a, i) => {
        for (let j = i + 1; j < nodes.length; j++) {
          const b = nodes[j];
          let dx = a.x - b.x;
          let dy = a.y - b.y;
          if (dx * dx + dy * dy < 1) [dx, dy] = [i - j, 1];
          const d2 = dx * dx + dy * dy;
          const f = (a.group === b.group ? 3400 : 9000) / d2 / Math.sqrt(d2);
          push(a, b, dx * f, dy * f);
        }
      });
      for (const { from, to } of links) {
        const dx = to.x - from.x;
        const dy = to.y - from.y;
        const d = Math.hypot(dx, dy) || 1;
        const f = ((d - 62) * 0.014) / d;
        push(from, to, dx * f, dy * f);
      }
      for (const n of nodes) {
        n.vx = (n.vx + (n.home.x - n.x) * 0.021) * 0.84;
        n.vy = (n.vy + (n.home.y - n.y) * 0.021) * 0.84;
        n.x = Math.max(52, Math.min(width - 52, n.x + n.vx));
        n.y = Math.max(30, Math.min(height - 34, n.y + n.vy));
      }
    }
    return names.map((name) => [name, groups[name]]);
  }

  function shape(tag, cls, attributes, text) {
    const s = document.createElementNS(SVG, tag);
    s.setAttribute("class", cls);
    for (const [name, value] of Object.entries(attributes))
      s.setAttribute(
        name,
        typeof value === "number" ? String(Math.round(value * 10) / 10) : value,
      );
    if (text) s.textContent = text;
    return s;
  }

  /** A node: title, repo, r (its size), and if wanted color, kind (its look),
      tip, plain (no words below it) and open (what a click does). */
  function picture(nodes, links, { name, legend, frames = false }) {
    const width = 1000;
    const height = Math.max(300, Math.min(760, 240 + nodes.length * 12));
    const groups = arrange(nodes, links, width, height);
    const svg = shape("svg", "", { viewBox: `0 0 ${width} ${height}` });
    svg.setAttribute("role", "group");
    svg.setAttribute("aria-label", name);
    const hue = Object.create(null);
    groups.forEach(([group, members], i) => {
      // The colour most of its notes ask for, else one of ours.
      const votes = {};
      for (const { color } of members)
        if (color) votes[color] = (votes[color] || 0) + 1;
      hue[group] =
        Object.keys(votes).sort(
          (a, b) => votes[b] - votes[a] || a.localeCompare(b),
        )[0] || HUES[i % HUES.length];
      if (!frames) return;
      const xs = members.map((n) => n.x);
      const ys = members.map((n) => n.y);
      const x = Math.min(...xs) - 26;
      const y = Math.min(...ys) - 26;
      svg.append(
        shape("rect", "map-group", {
          x,
          y,
          width: Math.max(...xs) + 26 - x,
          height: Math.max(...ys) + 26 - y,
          rx: 10,
          stroke: hue[group],
        }),
        shape(
          "text",
          "map-group-name",
          { x: x + 8, y: y + 17 },
          group + " · " + members.length,
        ),
      );
    });
    for (const { from, to } of links)
      svg.append(
        shape(
          "line",
          "map-line" + (to.kind === "missing" ? " map-line--missing" : ""),
          {
            x1: from.x,
            y1: from.y,
            x2: to.x,
            y2: to.y,
          },
        ),
      );
    for (const n of nodes) {
      const g = shape(
        "g",
        "map-node" + (n.kind ? " map-node--" + n.kind : ""),
        {},
      );
      g.append(
        shape("title", "", {}, n.tip || n.title),
        shape("circle", "", {
          cx: n.x,
          cy: n.y,
          r: n.r,
          fill: n.color || hue[n.group],
        }),
      );
      if (!n.plain)
        g.append(
          shape("text", "", { x: n.x, y: n.y + n.r + 13 }, short(n.title, 22)),
        );
      if (n.open) {
        g.setAttribute("role", "button");
        g.setAttribute("tabindex", "0");
        g.setAttribute("aria-label", n.title);
        g.addEventListener("click", n.open);
        g.addEventListener("keydown", (e) => {
          if (e.key !== "Enter" && e.key !== " ") return;
          e.preventDefault();
          n.open();
        });
      }
      svg.append(g);
    }
    const scroll = el("div", "map-scroll");
    scroll.append(svg);
    // On a phone it begins in the middle, where most is.
    queueMicrotask(() => {
      scroll.scrollLeft = (scroll.scrollWidth - scroll.clientWidth) / 2;
    });
    const words = el("p", "map-legend");
    for (const [kind, text] of legend) {
      const item = el("span", "", text);
      if (kind) item.className = "map-key map-key--" + kind;
      words.append(item);
    }
    const box = card(scroll, words);
    box.className += " map";
    return box;
  }

  // ----- the notes -----
  function notesPicture(notes, edges) {
    const nodes = new Map();
    for (const n of notes)
      nodes.set(n.title, {
        title: n.title,
        repo: n.repo_id,
        color: colour(n.color),
        tip: [n.title + " (" + n.kind + ")", n.summary]
          .filter(Boolean)
          .join("\n"),
        links: 0,
      });
    let links = [];
    for (const e of edges) {
      const from = nodes.get(e.from);
      if (!from) continue;
      // Linked to and not written yet: that is where to go on.
      if (!nodes.has(e.to))
        nodes.set(e.to, {
          title: e.to,
          kind: "missing",
          tip: e.to + "\nNot written yet",
          links: 0,
        });
      const to = nodes.get(e.to);
      from.links++;
      to.links++;
      links.push({ from, to });
    }
    let shown = [...nodes.values()];
    const all = shown.length;
    if (all > MOST) {
      shown = shown.sort((a, b) => b.links - a.links).slice(0, MOST);
      links = links.filter(
        (l) => shown.includes(l.from) && shown.includes(l.to),
      );
    }
    for (const n of shown) {
      n.r = 4.5 + Math.min(9, Math.sqrt(n.links) * 3);
      n.kind ||= n.links ? "" : "alone";
      n.plain = shown.length > 24 && n.links < 2 && n.kind !== "missing";
      n.open = () => openNote(n.title);
    }
    return picture(shown, links, {
      name: "Map of the notes",
      frames: true,
      legend: [
        ["note", "Note"],
        ["missing", "Not written yet"],
        ["alone", "Without links"],
        ...(all > MOST
          ? [["", `Only the ${MOST} with the most links, of ${all}`]]
          : []),
      ],
    });
  }

  async function loadKnowledge(root) {
    let data;
    try {
      data = await ask("/v1/api/admin/knowledge");
    } catch {
      root.replaceChildren(note("Could not load the notes"));
      return;
    }
    const { notes, edges = [], frontier, stats } = data;
    const refresh = button("Refresh", () => loadKnowledge(root));
    const tools = el("div", "set-tools");
    if (!notes.length) {
      tools.append(refresh);
      root.replaceChildren(
        tools,
        note("There are no notes yet. Agents write them with the tool kb."),
      );
      return;
    }
    const search = input("search", "", {
      placeholder: "Search",
      "aria-label": "Search notes",
    });
    tools.append(search, refresh);
    const list = el("div");
    const draw = (words) => {
      const fit = notes.filter((n) =>
        [n.title, n.kind, n.repo_id, n.summary]
          .join("\n")
          .toLowerCase()
          .includes(words),
      );
      list.replaceChildren(
        fit.length
          ? card(
              ...fit.map((n) =>
                link(
                  n.title,
                  [
                    n.kind,
                    n.repo_id,
                    many(n.links_out, "link"),
                    n.links_in && "linked from " + n.links_in,
                    n.summary,
                  ]
                    .filter(Boolean)
                    .join(" · "),
                  () => openNote(n.title),
                ),
              ),
            )
          : note("Nothing found"),
      );
    };
    search.addEventListener("input", () =>
      draw(search.value.trim().toLowerCase()),
    );
    draw("");
    root.replaceChildren(
      note(
        [
          many(stats.notes, "note"),
          many(stats.links, "link"),
          stats.orphans + " without links",
          stats.frontier + " not written yet",
        ].join(" · "),
      ),
      notesPicture(notes, edges),
      ...(frontier.length
        ? [
            el("h3", "", "Not written yet"),
            note("Other notes link to these."),
            card(
              ...frontier
                .slice(0, 8)
                .map((f) =>
                  link(f.title, "Linked from " + many(f.count, "note"), () =>
                    openNote(f.title),
                  ),
                ),
            ),
            ...(frontier.length > 8
              ? [note("And " + (frontier.length - 8) + " more")]
              : []),
          ]
        : []),
      el("h3", "", "Notes"),
      tools,
      list,
    );
  }

  // ----- one note -----
  /** The text as it is; only a [[note]] or [[note|other words]] that the server
      counts as a link becomes one.  In an example of code it stays text. */
  function written(body, links) {
    const box = el("div", "set-card map-text");
    for (const part of body.split(/(\[\[[^\][]+\]\])/)) {
      const [, title, words] =
        /^\[\[([^\]|#]+)[^\]|]*\|?([^\]]*)/.exec(part) || [];
      const target = title?.trim();
      if (!links.includes(target)) {
        if (part) box.append(el("span", "", part));
        continue;
      }
      const b = el("button", "map-link", words || target);
      b.type = "button";
      b.addEventListener("click", () => openNote(target));
      box.append(b);
    }
    return box;
  }

  const others = (heading, titles) =>
    titles?.length
      ? [
          el("h3", "", heading),
          card(...titles.map((t) => link(t, "", () => openNote(t)))),
        ]
      : [];

  async function renderNote(root, page, title) {
    let n;
    try {
      n = await ask(
        "/v1/api/admin/knowledge/note?title=" + encodeURIComponent(title),
      );
    } catch {
      root.replaceChildren(note("Could not load this note"));
      return;
    }
    if (!n.found) {
      root.replaceChildren(
        note(
          "Not written yet. Another note links here, but nobody wrote this one.",
        ),
      );
      return;
    }
    settings().describe(page, { label: n.title, lead: n.summary });
    root.replaceChildren(
      note(
        [n.kind, n.repo_name || n.repo, ...n.tags].filter(Boolean).join(" · "),
      ),
      written(n.body, n.links),
      ...others("Links to", n.links),
      ...others("Linked from", n.backlinks),
    );
  }

  function notePage(page, code) {
    const title = titleOf(code);
    return {
      id: page,
      label: title || "Note",
      lead: "",
      parent: "knowledge",
      menu: "agents",
      render: (root) => renderNote(root, page, title),
    };
  }

  // ----- the skills -----
  const skillKind = (s) =>
    s.archived ? "archived" : s.doomed ? "doomed" : s.candidate ? "fading" : "";
  const FATE = {
    archived: "In the archive",
    doomed: "Could be deleted",
    fading: "Could go to the archive",
  };

  /** The skills, sized by how often they ran, and the notes that name them. */
  function skillsPicture(skills, edges) {
    const nodes = skills.map((s) => ({
      title: s.name,
      repo: s.repo,
      kind: skillKind(s),
      // Shipped and never run must not look important.
      r: 5 + Math.min(11, Math.sqrt(s.invoked) * 3.2),
      tip: [s.name, aboutSkill(s)].join("\n"),
      open: opens(s),
    }));
    const byName = new Map(nodes.map((n) => [n.title, n]));
    const notes = new Map();
    const links = [];
    for (const e of edges) {
      const from = byName.get(e.skill);
      if (!from) continue;
      if (!notes.has(e.note))
        notes.set(e.note, {
          title: e.note,
          repo: from.repo,
          kind: "alone",
          r: 3.5,
          tip: e.note + "\nA note that names this skill",
          open: () => openNote(e.note),
        });
      links.push({ from, to: notes.get(e.note) });
    }
    const all = [...nodes, ...notes.values()];
    for (const n of notes.values()) n.plain = all.length > 30;
    return picture(all, links, {
      name: "Map of the skills",
      legend: [
        ["", "The larger, the more often it ran"],
        ["fading", "Could go to the archive"],
        ["doomed", "Could be deleted"],
        ["archived", "In the archive"],
        ["alone", "Note that names it"],
      ],
    });
  }

  const opens = (s) =>
    holds("admin.skills") && s.skill_id
      ? () => settings().open("skill-" + s.skill_id)
      : null;

  const aboutSkill = (s) =>
    [
      s.repo || "For every repository",
      s.invoked
        ? `ran ${many(s.invoked, "time")} in ${many(s.invoked_sessions, "chat")}`
        : "never ran",
      `sent out ${many(s.pulled, "time")}`,
      FATE[skillKind(s)],
      ...s.reasons,
    ]
      .filter(Boolean)
      .join(" · ");

  async function loadSkillsMap(root) {
    let data;
    try {
      data = await ask("/v1/api/admin/skills/graph");
    } catch {
      root.replaceChildren(note("Could not load the skills"));
      return;
    }
    const { skills, edges, stats } = data;
    if (!skills.length) {
      root.replaceChildren(note("There is no skill yet"));
      return;
    }
    const tools = el("div", "set-tools");
    tools.append(button("Refresh", () => loadSkillsMap(root)));
    root.replaceChildren(
      tools,
      note(
        [
          many(stats.skills, "skill"),
          stats.invoked + " ran at least once",
          stats.candidates + " could go to the archive",
          stats.archived + " in the archive",
        ].join(" · "),
      ),
      note(
        "Only a skill that never ran, that no note names and that is at least 30 days old could go there.",
      ),
      skillsPicture(skills, edges),
      card(
        ...skills.map((s) =>
          opens(s)
            ? link(s.name, aboutSkill(s), opens(s))
            : row(s.name, aboutSkill(s)),
        ),
      ),
    );
  }

  window.loadKnowledge = loadKnowledge;
  window.loadSkillsMap = loadSkillsMap;
  window.notePage = notePage;
})();
