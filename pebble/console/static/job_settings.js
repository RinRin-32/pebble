"use strict";
/* Settings, Coding jobs: the chats that work in a repository. */
(function () {
  const { el, card, row, button, note, ask } = window.SettingsUI;
  const MOST = 100; // the server sends no more
  const STATES = {
    running: "Working",
    thinking: "Working",
    attention: "Waiting for an answer",
    idle: "Done for now",
    error: "Stopped with an error",
    closed: "Closed",
  };
  const many = (n, one, more = one + "s") => n + " " + (n === 1 ? one : more);

  async function loadCodingJobs(root) {
    let jobs, stats;
    try {
      ({ jobs, stats } = await ask("/v1/api/admin/coding-jobs"));
    } catch {
      root.replaceChildren(note("Could not load the coding jobs"));
      return;
    }
    const tools = el("div", "set-tools");
    tools.append(button("Refresh", () => loadCodingJobs(root)));
    if (!jobs.length) {
      root.replaceChildren(
        tools,
        note(
          "No chat works in a repository yet. An agent starts with the tool bind_repo, or you with: " +
            'pebble-client dispatch --repo <name> "task"',
        ),
      );
      return;
    }
    const rows = jobs.map((j) => {
      const state = el(
        "span",
        j.state === "attention" ? "set-state set-state--wait" : "set-state",
        STATES[j.state] || j.state,
      );
      const r = row(
        j.name || j.ws_id,
        [
          j.repo_name || j.repo,
          j.env,
          j.persona,
          j.model,
          j.node_id && "on " + j.node_id,
        ]
          .filter(Boolean)
          .join(" · "),
        [state],
        true,
      );
      r.title = j.ws_id;
      return r;
    });
    root.replaceChildren(
      tools,
      note(
        [
          jobs.length < MOST
            ? many(jobs.length, "chat")
            : "The latest " + MOST + " chats",
          many(stats.repos, "repository", "repositories"),
          stats.active + " active",
          stats.awaiting_approval + " waiting for an answer",
        ].join(" · "),
      ),
      card(...rows),
    );
  }

  window.loadCodingJobs = loadCodingJobs;
})();
