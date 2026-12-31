"""One page of the settings on its own, run in node with a server that is made up."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from tests.test_settings_js import _DOM, _PAGES, _menu, _node

if TYPE_CHECKING:
    from pathlib import Path


def open_page(
    code: Path | tuple[Path, ...],
    page: str,
    steps: str = "",
    *,
    replies: dict[str, Any],
    rights: str,
    refuse: str = "",
    agree: bool = True,
) -> dict[str, Any]:
    """Opens *page* of *code* (one file or some in their order), does *steps*; what was sent, said, opened and is shown.

    *refuse* is a part of the requests the server says no to, *agree* the
    answer to each question of the page."""
    files = code if isinstance(code, tuple) else (code,)
    return _node(  # type: ignore[no-any-return]
        f"""
        globalThis.window = globalThis;
        {_DOM}
        El.prototype.removeAttribute = function (k) {{ delete this.attrs[k]; }};
        El.prototype.closest = () => null;
        El.prototype.focus = () => {{}};
        Object.defineProperty(El.prototype, "isConnected", {{ get() {{ return false; }} }});
        globalThis.sessionStorage = {{ getItem: (k) => (k === "ts.user_id" ? "me" : {json.dumps(rights)}) }};
        globalThis.location = {{ href: "https://pebble.example.com/#settings/x" }};
        const said = [], sent = [], opened = [], windows = [], asked = [], read = [], heads = [];
        globalThis.showToast = (t) => said.push(t);
        globalThis.confirm = (t) => (asked.push(t), {json.dumps(agree)});
        globalThis.open = (url) => windows.push(url);
        const replies = {json.dumps(replies)};
        globalThis.authFetch = async (url, o) => {{
          if (o.method === "GET") read.push(url);
          else sent.push([o.method, url, o.body ? JSON.parse(o.body) : null]);
          const bad = {json.dumps(refuse)} && (o.method + " " + url).includes({json.dumps(refuse)});
          return {{ ok: !bad, json: async () => (bad ? {{ error: "No, not this" }} : replies[url] || {{}}) }};
        }};
        window.TS_SHELL = {{ settings: {{
          open: (id) => opened.push(id), describe: (_, text) => heads.push(text),
        }} }};
        {_menu()}
        window.TS_ADMIN = {{ meta: _adminTabMeta }};
        {_PAGES.read_text("utf-8")}
        {"".join(f.read_text("utf-8") for f in files)}
        const wait = (ms = 5) => new Promise((done) => setTimeout(done, ms));
        const root = new El("div");
        const visible = (e) => e.hidden ? [] : [e, ...e.kids.flatMap((k) => (k.all ? visible(k) : []))];
        const press = async (name) => {{
          const b = visible(root).find((e) => e.tag === "button" && (e.attrs["aria-label"] || e.own) === name);
          if (!b) throw new Error("no button " + name);
          b.on.click();
          await wait();
        }};
        const named = (label) => visible(root).find((e) => e.attrs["aria-label"] === label);
        const set = async (label, value) => {{
          const i = named(label) ||
            visible(root).find((e) => e.tag === "label" && e.kids[0]?.own === label)?.kids[1];
          if (!i) throw new Error("no field " + label);
          i.value = value;
          i.on.change?.();
          i.on.blur?.();
          await wait();
        }};
        const tick = async (label) => {{
          const row = root.all().find((e) => e.tag === "label" && e.text().includes("|" + label + "|"));
          const i = row.all().find((e) => e.tag === "input");
          i.checked = !i.checked;
          await wait();
        }};
        const out = {{}};
        (async () => {{
          TS_SETTINGS.find({json.dumps(page)})?.render(root);
          await wait();
          {steps}
          const text = visible(root).map((e) => e.own).join("|");
          console.log(JSON.stringify({{
            ...out, sent, said, opened, windows, asked, read, heads, text,
          }}));
          process.exit(0);
        }})();
        """
    )
