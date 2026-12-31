"use strict";
/* Settings, Roles: which rights belong together, and one page per role. */
(function () {
  const { el, card, row, button, link, toggle, field, saving, note, ask } =
    window.SettingsUI;
  const ROLES = "/v1/api/admin/roles";
  const NEW = "new";
  const settings = () => window.TS_SHELL.settings;

  // Every right there is, in plain words (tests compare it with the server).
  const RIGHTS = [
    {
      title: "In general",
      rights: {
        read: "Read",
        write: "Write and change",
        approve: "Approve",
      },
    },
    {
      title: "Chats",
      rights: {
        "workstreams.create": "Start chats",
        "workstreams.close": "Close chats",
        "conversation.modify": "Go back in a chat, or try an answer again",
        "tools.approve": "Approve the steps of an agent",
      },
    },
    {
      title: "Projects and personas",
      rights: {
        "project.read": "See projects",
        "project.create": "Make projects",
        "project.write": "Change projects",
        "project.delete": "Delete projects",
        "persona.read": "See personas",
        "persona.create": "Make personas",
        "persona.write": "Change personas",
      },
    },
    {
      title: "Administration",
      rights: {
        "admin.users": "Users, API tokens and chat apps",
        "admin.roles": "Roles",
        "admin.orgs": "Organisations",
        "admin.models": "Models",
        "admin.mcp": "MCP servers",
        "admin.skills": "Skills",
        "admin.policies": "Tool rules",
        "admin.prompt_policies": "Prompt rules",
        "admin.judge": "Safety check",
        "admin.schedules": "Schedules",
        "admin.watches": "Watches",
        "admin.usage": "Usage",
        "admin.audit": "Activity log",
        "admin.memories": "Memories",
        "admin.nodes": "Nodes",
        "admin.settings": "Server settings",
      },
    },
    {
      title: "Coordinators",
      rights: {
        "admin.coordinator": "Start and lead coordinators",
        "admin.cluster.inspect": "Look into every running chat",
        "coordinator.trust.send":
          "Let a coordinator write to its chats without asking",
        "model.skills.write": "Let their agents change skills",
      },
    },
  ];

  const split = (text) =>
    (text || "")
      .split(",")
      .map((p) => p.trim())
      .filter(Boolean);

  const count = (n) => n + (n === 1 ? " right" : " rights");

  // ----- the list -----
  async function loadRoles(root) {
    try {
      const { roles } = await ask(ROLES);
      const tools = el("div", "set-tools");
      tools.append(
        button("Add a role", () => settings().open("role-" + NEW), {
          kind: "main",
        }),
      );
      root.replaceChildren(
        tools,
        card(
          ...roles.map((role) => {
            const changed = role.grants.length + role.revokes.length;
            const kind = role.builtin
              ? changed
                ? ", built in, changed"
                : ", built in"
              : "";
            return link(role.display_name, count(role.effective.length) + kind, () =>
              settings().open("role-" + role.role_id),
            );
          }),
        ),
      );
    } catch {
      root.replaceChildren(note("Could not load the roles"));
    }
  }

  // ----- one role -----
  /** The switches; `standard` is what a built-in role has by itself. */
  function switches(chosen, standard) {
    const known = RIGHTS.flatMap((s) => Object.keys(s.rights));
    // A right this page does not know must be seen, not lost by a save.
    const others = [...new Set([...chosen, ...(standard || [])])].filter(
      (right) => !known.includes(right),
    );
    const sections = others.length
      ? [
          ...RIGHTS,
          { title: "Others", rights: Object.fromEntries(others.map((r) => [r, r])) },
        ]
      : RIGHTS;
    const inputs = new Map();
    const parts = sections.flatMap(({ title, rights }) => [
      el("h3", "", title),
      card(
        ...Object.entries(rights).map(([right, words]) => {
          const t = toggle(words, right, chosen.includes(right));
          const mark = () => {
            const usual = standard && standard.includes(right);
            t.note.textContent =
              standard && usual !== t.input.checked
                ? right + ", changed: usually " + (usual ? "on" : "off")
                : right;
          };
          t.input.addEventListener("change", mark);
          mark();
          inputs.set(right, t.input);
          return t.row;
        }),
      ),
    ]);
    return {
      parts,
      chosen: () => [...inputs].filter(([, i]) => i.checked).map(([r]) => r),
    };
  }

  function done(text) {
    showToast(text);
    settings().open("roles");
  }

  function editRole(root, page, role) {
    const url = ROLES + "/" + encodeURIComponent(role.role_id);
    const standard = role.builtin ? split(role.permissions) : null;
    const list = switches(role.effective, standard);
    settings().describe(page, {
      label: role.display_name,
      lead: role.builtin
        ? "Built in. You can change its rights, and go back."
        : "Everybody with this role has these rights.",
    });
    const name = field("Name");
    name.input.value = role.display_name;
    const save = async () => {
      const now = list.chosen();
      if (role.builtin)
        await ask(url + "/overrides", "PUT", {
          grant: now.filter((r) => !standard.includes(r)),
          revoke: standard.filter((r) => !now.includes(r)),
        });
      else {
        const display_name = name.input.value.trim();
        if (!display_name) throw new Error("A name is needed");
        await ask(url, "PUT", { display_name, permissions: now.join(",") });
      }
      done("Role saved");
    };
    const act = (question, method, path, body, text) => (b) => {
      if (!window.confirm(question)) return;
      b.disabled = true;
      ask(url + path, method, body)
        .then(() => done(text))
        .catch((err) => {
          b.disabled = false;
          showToast(err.message, "error");
        });
    };
    const last = [];
    if (role.builtin && role.grants.length + role.revokes.length)
      last.push(
        row("Go back to the usual rights", "As this role came with pebble.", [
          button(
            "Go back",
            act(
              "Go back to the usual rights of this role?",
              "PUT",
              "/overrides",
              { grant: [], revoke: [] },
              "Role has its usual rights again",
            ),
          ),
        ]),
      );
    if (!role.builtin)
      last.push(
        row("Delete this role", "This cannot be undone.", [
          button(
            "Delete",
            act(
              "Delete the role " +
                role.display_name +
                "? Who has it loses its rights.",
              "DELETE",
              "",
              null,
              "Role deleted",
            ),
            { kind: "bad" },
          ),
        ]),
      );
    root.replaceChildren(
      ...(role.builtin ? [] : [name.box]),
      ...list.parts,
      ...saving("Save", save, () => settings().open("roles")),
      ...(last.length ? [el("h3", "", "More"), card(...last)] : []),
    );
  }

  function addRole(root) {
    const name = field("Name");
    const short = field("Short name, cannot be changed later", "text", {
      autocapitalize: "none",
      spellcheck: "false",
    });
    let own = false;
    short.input.addEventListener("input", () => (own = true));
    name.input.addEventListener("input", () => {
      if (!own)
        short.input.value = name.input.value
          .trim()
          .toLowerCase()
          .replace(/[^a-z0-9._-]+/g, "-")
          .replace(/^-+|-+$/g, "")
          .slice(0, 64);
    });
    const list = switches([], null);
    const save = async () => {
      const display_name = name.input.value.trim();
      if (!display_name) throw new Error("A name is needed");
      await ask(ROLES, "POST", {
        name: short.input.value.trim(),
        display_name,
        permissions: list.chosen().join(","),
      });
      done("Role added");
    };
    const box = el("div", "set-panel");
    box.append(name.box, short.box);
    root.replaceChildren(
      card(box),
      ...list.parts,
      ...saving("Add", save, () => settings().open("roles")),
    );
  }

  async function renderRole(root, page, id) {
    if (id === NEW) {
      addRole(root);
      return;
    }
    try {
      const { roles } = await ask(ROLES);
      const role = roles.find((r) => r.role_id === id);
      if (role) editRole(root, page, role);
      else root.replaceChildren(note("This role is not there any more"));
    } catch {
      root.replaceChildren(note("Could not load this role"));
    }
  }

  window.loadRoles = loadRoles;
  window.rolePage = (page, id) => ({
    id: page,
    label: id === NEW ? "New role" : "Role",
    lead: id === NEW ? "Choose what people with this role may do." : "",
    parent: "roles",
    render: (root) => renderRole(root, page, id),
  });
})();
