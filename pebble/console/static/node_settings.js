"use strict";
/* Settings, Nodes and Certificates: what is known about the machines pebble
   runs on, and the certificates they show each other. */
(function () {
  const {
    el,
    card,
    row,
    button,
    saving,
    note,
    input,
    line,
    fold,
    wrong,
    pointOut,
    ask,
  } = window.SettingsUI;
  const CERTS = "/v1/api/admin/tls/certs";
  const fail = (err) => showToast(err.message, "error");
  const many = (n, one, more = one + "s") => n + " " + (n === 1 ? one : more);
  const about = (id) =>
    "/v1/api/admin/nodes/" + encodeURIComponent(id) + "/metadata";

  // ----- nodes -----
  const shown = (value) =>
    typeof value === "string" ? value : JSON.stringify(value);

  function nodeCard(id, entries, open) {
    const box = el("div", "set-node");
    /** Only this node is drawn again; what was typed for others stays. */
    const again = async () => {
      const { metadata } = await ask(about(id));
      box.replaceChildren(nodeCard(id, metadata, true));
    };
    const at = (key) => about(id) + "/" + encodeURIComponent(key);
    const rows = entries.map((e) => {
      const r = row(
        e.key,
        shown(e.value),
        e.source === "auto"
          ? []
          : [
              button(
                "Delete",
                (b) => {
                  if (!window.confirm(`Delete ${e.key} of ${id}?`)) return;
                  b.disabled = true;
                  ask(at(e.key), "DELETE")
                    .then(() => {
                      showToast("Deleted");
                      return again();
                    })
                    .catch((err) => {
                      b.disabled = false;
                      fail(err);
                    });
                },
                { kind: "bad", name: e.key },
              ),
            ],
      );
      return r;
    });
    const key = input("text", "", { autocomplete: "off", maxlength: "128" });
    const value = input("text", "", { autocomplete: "off" });
    const add = async () => {
      pointOut(null, [key]);
      const name = key.value.trim();
      try {
        if (!name) throw wrong(key, "Enter a name");
        if (name.includes("/")) throw wrong(key, "A name has no / in it");
        if (entries.some((e) => e.key === name && e.source === "auto"))
          throw wrong(key, "The node fills this in itself");
      } catch (err) {
        pointOut(err, [key]);
        throw err;
      }
      let v = value.value.trim();
      try {
        v = JSON.parse(v);
      } catch {
        // plain text
      }
      await ask(at(name), "PUT", { value: v });
      showToast("Saved");
      await again();
    };
    const mine = entries.filter((e) => e.source !== "auto").length;
    const f = fold(
      id,
      many(entries.length, "entry", "entries") +
        (mine ? `, ${mine} of them added` : ""),
      ...rows,
      line("Name", "One that is there already gets the new value.", key),
      line("Value", "Text, a number, true, false or JSON.", value),
      ...saving("Add", add),
    );
    f.box.open = open;
    box.append(f.box);
    return box;
  }

  async function loadNodes(root) {
    let nodes;
    try {
      ({ nodes } = await ask("/v1/api/admin/node-metadata"));
    } catch {
      root.replaceChildren(note("Could not load the nodes"));
      return;
    }
    const ids = Object.keys(nodes).sort();
    root.replaceChildren(
      ...(ids.length
        ? [
            note(
              "Each node says what it is and has. You can add entries of your own; agents can choose a node by them.",
            ),
            ...ids.map((id) => nodeCard(id, nodes[id], ids.length === 1)),
          ]
        : [note("No node has signed on yet")]),
    );
  }

  // ----- certificates -----
  const day = (text) => {
    const d = new Date(text);
    return Number.isNaN(d.getTime())
      ? "unknown"
      : d.toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
  };

  async function loadCertificates(root) {
    let ca, certs;
    try {
      [ca, { certs }] = await Promise.all([
        ask("/v1/api/admin/tls/ca"),
        ask(CERTS),
      ]);
    } catch {
      root.replaceChildren(note("Could not load the certificates"));
      return;
    }
    if (!ca.enabled) {
      root.replaceChildren(
        note(
          "The nodes do not encrypt what they send each other. Switch it on under Server settings, Encryption.",
        ),
      );
      return;
    }
    const act = (label, method, path, question, done, kind) => (c) =>
      button(
        label,
        (b) => {
          if (!window.confirm(question(c.domain))) return;
          b.disabled = true;
          ask(CERTS + "/" + encodeURIComponent(c.domain) + path, method)
            .then(() => {
              showToast(done);
              return loadCertificates(root);
            })
            .catch((err) => {
              b.disabled = false;
              fail(err);
            });
        },
        { kind, name: c.domain },
      );
    const renew = act(
      "Renew",
      "POST",
      "/renew",
      (d) => `Make a new certificate for ${d} now?`,
      "Certificate renewed",
    );
    const remove = act(
      "Delete",
      "DELETE",
      "",
      (d) => `Delete the certificate for ${d}? This cannot be undone.`,
      "Certificate deleted",
      "bad",
    );
    const rows = certs.map((c) => {
      const others = c.domains.filter((d) => d !== c.domain);
      const over = new Date(c.expires_at) < new Date();
      return row(
        c.domain,
        [
          others.length && "also for " + others.join(", "),
          "made " + day(c.issued_at),
          (over ? "Expired " : "valid until ") + day(c.expires_at),
        ]
          .filter(Boolean)
          .join(" · "),
        [renew(c), remove(c)],
        true,
      );
    });
    root.replaceChildren(
      note(
        `${many(ca.cert_count, "certificate")}, made by ${ca.ca_cn}. They are renewed by themselves.`,
      ),
      ...(rows.length ? [card(...rows)] : []),
    );
  }

  window.loadNodes = loadNodes;
  window.loadCertificates = loadCertificates;
})();
