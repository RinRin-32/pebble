"use strict";
/* Settings, Projects: the list, and a page for each with its people and what
   is in it. */
(function () {
  const {
    el,
    card,
    row,
    button,
    link,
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
    chatState,
  } = window.SettingsUI;
  const PROJECTS = "/v1/api/projects";
  const settings = () => window.TS_SHELL.settings;
  const at = (id) => PROJECTS + "/" + encodeURIComponent(id);
  const back = () => settings().open("projects");
  const me = () => sessionStorage.getItem("ts.user_id");
  const fail = (err) => showToast(err.message, "error");
  const many = (n, one, more = one + "s") => n + " " + (n === 1 ? one : more);

  const WHO = [
    ["private", "Only its members"],
    ["public", "Everybody"],
  ];

  /** The choosers and the list of chats show it too. */
  function changed(text) {
    showToast(text);
    window.TurnstoneProjects?.refreshProjects();
  }

  // ----- the list -----
  async function loadProjects(root) {
    let projects;
    try {
      ({ projects } = await ask(PROJECTS + "?include_archived=1"));
    } catch {
      root.replaceChildren(note("Could not load the projects"));
      return;
    }
    const tools = el("div", "set-tools");
    if (holds("project.create"))
      tools.append(
        button("Add a project", () => settings().open("project-new"), {
          kind: "main",
        }),
      );
    const rows = projects.map((p) =>
      link(
        p.name,
        [
          p.state === "archived" && "Archived",
          p.owner_id === me() && "Yours",
          p.visibility === "public" ? "For everybody" : "Only for its members",
        ]
          .filter(Boolean)
          .join(" · "),
        () => settings().open("project-" + p.project_id),
      ),
    );
    root.replaceChildren(
      tools,
      rows.length ? card(...rows) : note("There is no project yet"),
    );
  }

  // ----- one project -----
  function form(p, { owner, mayWrite }) {
    const id = p.project_id;
    const name = input("text", p.name || "", {
      autocomplete: "off",
      maxlength: "200",
    });
    name.disabled = !mayWrite;
    const who = select("Who sees it", WHO, p.visibility || "private");
    who.disabled = !owner;
    const rows = card(
      line("Name", "", name),
      line(
        "Who sees it",
        owner
          ? "Its chats too. With Everybody, all can also start chats in it."
          : "Only its owner can change this.",
        who,
      ),
    );
    if (!mayWrite) return [rows];
    const save = async () => {
      const now = { name: name.value.trim(), visibility: who.value };
      const problem = !now.name && wrong(name, "It needs a name");
      pointOut(problem, [name]);
      if (problem) throw problem;
      // A member may rename it, but the server refuses who sees it from them.
      for (const key of Object.keys(now))
        if (id && now[key] === p[key]) delete now[key];
      if (!Object.keys(now).length) return back();
      const saved = await ask(
        id ? at(id) : PROJECTS,
        id ? "PATCH" : "POST",
        now,
      );
      changed(id ? "Project saved" : "Project added");
      if (id) back();
      else settings().open("project-" + saved.project_id);
    };
    return [rows, ...saving(id ? "Save" : "Add", save, back)];
  }

  /** The names of people; without the right for users there are only ids. */
  const everybody = () =>
    holds("admin.users")
      ? ask("/v1/api/admin/users").then(
          (d) => d.users || [],
          () => [],
        )
      : Promise.resolve([]);

  function peopleCard(p, { owner, mayWrite }, members, users) {
    const nameOf = (id) =>
      users.find((u) => u.user_id === id)?.username ||
      // Enough of the id to tell two people apart.
      (id === me() ? "You" : `Another person (${id.slice(0, 6)})`);
    const box = el("div");
    const url = at(p.project_id) + "/members";
    const may = owner && mayWrite;

    function draw(ids) {
      const rows = [row(nameOf(p.owner_id), "Owner")];
      for (const id of ids)
        rows.push(row(nameOf(id), "Member", may ? [removal(id)] : []));
      const free = users.filter(
        (u) => u.user_id !== p.owner_id && !ids.includes(u.user_id),
      );
      if (may && free.length) {
        const chosen = select(
          "Add a member",
          [["", "Choose…"], ...free.map((u) => [u.user_id, u.username])],
          "",
          (id) => {
            if (!id) return;
            chosen.disabled = true;
            ask(url, "POST", { user_id: id })
              .then((d) => draw(d.members))
              .catch((err) => {
                fail(err);
                draw(ids);
              });
          },
        );
        rows.push(
          row(
            "Add a member",
            "Sees its chats and can start new ones in it.",
            [chosen],
            true,
          ),
        );
      }
      box.replaceChildren(
        card(...rows),
        ...(may && !users.length
          ? [note("To add people you also need the right for users.")]
          : []),
      );
    }

    const removal = (id) =>
      button(
        "Remove",
        (b) => {
          b.disabled = true;
          ask(url + "/" + encodeURIComponent(id), "DELETE")
            .then((d) => draw(d.members))
            .catch((err) => {
              fail(err);
              b.disabled = false;
            });
        },
        { kind: "bad", name: nameOf(id) },
      );

    draw(members);
    return box;
  }

  function sizeOf(n) {
    if (!(n >= 0)) return "";
    if (n < 1024) return n + " B";
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
    return (n / 1024 / 1024).toFixed(1) + " MB";
  }

  /** A file is served by the node of its chat, those of coordinators here. */
  function fileLink(file, nodes) {
    const node = nodes.get(file.ws_id);
    const a = el("a", "set-btn", "Open");
    a.href =
      (node ? "/node/" + encodeURIComponent(node) : "") +
      "/v1/api/workstreams/" +
      encodeURIComponent(file.ws_id) +
      "/attachments/" +
      encodeURIComponent(file.attachment_id) +
      "/content";
    a.target = "_blank";
    a.rel = "noopener";
    a.setAttribute("aria-label", "Open: " + file.filename);
    return a;
  }

  async function showContents(box, id) {
    let has;
    try {
      has = await ask(at(id) + "/resources");
    } catch {
      box.replaceChildren(note("Could not load what is in it"));
      return;
    }
    const day = (t) => String(t || "").slice(0, 10);
    const chats = has.workstreams || [];
    const files = has.attachments || [];
    const nodes = new Map(chats.map((c) => [c.ws_id, c.node_id]));
    const part = (list, one, draw) =>
      list.length
        ? fold(many(list.length, one), "", ...list.map(draw)).box
        : card(row("No " + one + "s", ""));
    box.replaceChildren(
      part(chats, "chat", (c) =>
        row(
          c.title || c.name || c.ws_id.slice(0, 12),
          [
            c.kind === "coordinator" && "Coordinator",
            chatState(c.state),
            day(c.updated),
          ]
            .filter(Boolean)
            .join(" · "),
        ),
      ),
      part(files, "file", (f) =>
        row(
          f.filename || f.attachment_id.slice(0, 12),
          [sizeOf(f.size_bytes), day(f.created)].filter(Boolean).join(" · "),
          [fileLink(f, nodes)],
        ),
      ),
      card(row(many(has.memory_count || 0, "memory", "memories"), "")),
    );
  }

  function endCard(p, { owner, mayWrite }) {
    const archived = p.state === "archived";
    const act = (url, method, body, done) => (b) => {
      b.disabled = true;
      ask(url, method, body)
        .then(() => {
          changed(done);
          back();
        })
        .catch((err) => {
          b.disabled = false;
          fail(err);
        });
    };
    const rows = [];
    if (mayWrite)
      rows.push(
        row(
          archived ? "Archived" : "Archive",
          archived
            ? "New chats cannot choose it."
            : "New chats can no longer choose it. You can bring it back.",
          [
            button(
              archived ? "Bring it back" : "Archive",
              act(
                at(p.project_id),
                "PATCH",
                { state: archived ? "active" : "archived" },
                archived ? "Project is back" : "Project archived",
              ),
            ),
          ],
        ),
      );
    if (owner && holds("project.delete"))
      rows.push(
        row("Delete this project", "Its memories too. Its chats stay.", [
          button(
            "Delete",
            (b) => {
              const question =
                "Delete the project " +
                p.name +
                " and its memories? Its chats stay, but no longer belong together" +
                (p.visibility === "private"
                  ? ", and are no longer kept to its members"
                  : "") +
                ". This cannot be undone.";
              if (window.confirm(question))
                act(at(p.project_id), "DELETE", null, "Project deleted")(b);
            },
            { kind: "bad" },
          ),
        ]),
      );
    return rows.length ? [el("h3", "", "When it is over"), card(...rows)] : [];
  }

  async function renderProject(root, page, id) {
    let p, members, users;
    try {
      [p, { members }, users] = await Promise.all([
        ask(at(id)),
        ask(at(id) + "/members"),
        everybody(),
      ]);
    } catch {
      root.replaceChildren(note("Could not load this project"));
      return;
    }
    settings().describe(page, { label: p.name });
    const owner = p.owner_id === me();
    const may = {
      owner,
      mayWrite: holds("project.write") && (owner || members.includes(me())),
    };
    const contents = el("div");
    root.replaceChildren(
      ...form(p, may),
      el("h3", "", "People"),
      peopleCard(p, may, members, users),
      el("h3", "", "What is in it"),
      contents,
      ...endCard(p, may),
    );
    showContents(contents, id);
  }

  window.loadProjects = loadProjects;
  window.projectPage = (page, id) => ({
    id: page,
    label: id === "new" ? "New project" : "Project",
    lead: "",
    parent: "projects",
    menu: "agents",
    render: (root) =>
      id === "new"
        ? root.replaceChildren(...form({}, { owner: true, mayWrite: true }))
        : renderProject(root, page, id),
  });
})();
