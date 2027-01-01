"""The pages: a card that waits hides nothing, an answered one masks credentials again."""

from __future__ import annotations

import functools
import http.server
import json
import queue
import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any

import pytest

from tests.test_approve_owner_js import _ROOT, _run

_CARDS = """
const conv = await import("file://ROOT/pebble/shared_static/conversation.js");
const BEGIN = "# -----BEGIN PRIVATE KEY-----", END = "# -----END PRIVATE KEY-----";
const token = "MY_TOKEN=$(touch /tmp/x)";
const block = [BEGIN, "touch /tmp/x", END].join("\\n");
const call = (id, header, preview) => ({
  call_id: id, func_name: "bash", needs_approval: true, header: "\\u2699 bash: " + header, preview,
});
const items = [call("c1", token, ""), call("c2", BEGIN + " ... (2 more lines)", block)];
const all = (el) => ok(
  el.textContent.includes(token) && el.textContent.includes(block) &&
  !el.textContent.includes("REDACTED"), "hides something: " + el.textContent);
const masked = (el) => ok(
  !el.textContent.includes("touch") && el.textContent.includes("REDACTED"),
  "not masked: " + el.textContent);
"""


def _cards(tmp_path: Path, body: str) -> None:
    _run(tmp_path, _CARDS.replace("ROOT", str(_ROOT)) + body)


_PAGE = """
document.createTextNode = document.createTextNode || ((t) => {
  const n = document.createElement("span"); n.textContent = t; return n; });
globalThis.requestAnimationFrame = () => 0;
const [p] = pane([]);
p.approvalCycles.clear();
p.announcedBlocks = new Map();
p.messagesEl = document.body;
Object.assign(p._proc, { placeTool: (el) => document.body.appendChild(el), noteItems() {} });
p._browserStarted = p._relinkAgentCards = () => {};
p._mayMoveFocus = () => false;
"""


def test_the_chat_page(tmp_path: Path) -> None:
    _cards(
        tmp_path,
        _PAGE
        + """
p.announceToolBlock(items);
const card = document.body.querySelector('[aria-busy="true"]');
masked(card);
p.showInlineToolBlock(items, false, false, "cy2");
all(card);
const spoken = p._buildVoiceApproval("cy2");
all(spoken);
const below = spoken.children[spoken.children.indexOf(spoken.querySelector(".voice-calls")) + 1];
ok(below.className === "conv-diff-omit", "voice mode does not say that there is more");
answer = 403;
p.resolveApproval(true, false, "", false, "cy2");
masked(card);
await settled();
all(card);
p.resolveApproval(false, false, "", true, "cy2");
masked(card);
p.showInlineToolBlock(items.map((i) => ({ ...i, call_id: i.call_id + "b",
  needs_approval: false, auto_approved: true })), true);
masked(document.body.querySelector(".conv-batch--auto"));
""",
    )


def test_a_sub_agents_step(tmp_path: Path) -> None:
    _cards(
        tmp_path,
        _PAGE
        + """
globalThis.CSS = { escape: (s) => s };
const agent = conv.buildAgentCardBody();
document.body.appendChild(agent.wrap);
p._ensureAgentCard = () => agent;
const steps = items.map((i) => ({ ...i, parent_call_id: "t" }));
p._routeAgentItems(steps, "pending");
masked(agent.body);
p._routeAgentItems(steps, "approve", false, "cy3");
all(agent.body);
ok(agent.body.querySelectorAll(".conv-row-cmd").length === 2, "drawn twice");
p.resolveApproval(true, false, "", true, "cy3");
masked(agent.body);
""",
    )


def test_a_long_text_can_be_reached(tmp_path: Path) -> None:
    _cards(
        tmp_path,
        """
const draw = (preview, waiting) => {
  const d = document.createElement("div");
  d.appendChild(conv.buildConvCmd(call("c", "x", preview), waiting));
  return d;
};
const lines = Array.from({ length: 1000 }, (_, i) => "line " + i).join("\\n");
const card = draw(lines, true);
ok(card.querySelector(".conv-row-diff").textContent === lines, "not all lines");
ok(card.querySelector(".conv-diff-omit").textContent.includes("Scroll to read all of it (1000 lines"),
  "does not say that there is more");
ok(draw("x".repeat(5000), true).querySelector(".conv-diff-omit"), "one long line");
// Measured, and again when the size changes.
let measure;
globalThis.ResizeObserver = class { constructor(f) { measure = f; } observe() {} };
const short = draw("short", true), note = short.querySelector(".conv-diff-omit");
const box = short.querySelector(".conv-row-diff");
for (const [inside, hidden] of [[200, true], [900, false], [240, true]]) {
  Object.assign(box, { clientHeight: 240, scrollHeight: inside });
  measure();
  ok(note.hidden === hidden, "note at " + inside);
}
ok(!draw(lines, false).textContent.includes("line 999"), "the history stays short");
""",
    )


_COORDINATOR = (_ROOT / "pebble/console/static/coordinator/coordinator.js").read_text()


def _function(name: str) -> str:
    """A function of the coordinator page, which is one closure and cannot be imported."""
    found = re.search(rf"^  function {name}\(.*?^  }}$", _COORDINATOR, re.S | re.M)
    assert found, name
    return found[0]


def test_the_coordinator_page(tmp_path: Path) -> None:
    names = ("_formatBatchArgs", "_showCall", "_renderBatchRow", "_morphBatchResolved")
    _cards(
        tmp_path,
        "const { buildConvRow, buildConvCmd, showConvCmd, dropConvCmd, isWaiting } = conv;\n"
        "const toolRows = new Map(); let activeBatch = null;\n"
        "const _refreshRowStatus = () => {}, _buildStatusPill = () => null;\n"
        + "\n".join(map(_function, names))
        + """
const batch = document.createElement("div");
items.forEach((it) => {
  const row = _renderBatchRow(it, "", true);
  batch.appendChild(row);
  toolRows.set(it.call_id, { batch, row });
});
const shown = (el) => el.querySelectorAll(".conv-row-cmd, .conv-row-diff")
  .map((e) => e.textContent).join("\\n");
all({ textContent: shown(batch) });
ok(batch.querySelectorAll(".conv-row--waiting").length === 2, "one line stays beside it");
_morphBatchResolved(batch, { approved: true });
ok(!batch.querySelector(".conv-row--waiting") && shown(batch) === "", "still open");
masked(batch);
masked(_renderBatchRow(items[0], "", false));
""",
    )


def test_a_row_drawn_before_the_question_on_the_coordinator_page(tmp_path: Path) -> None:
    names = ("_formatBatchArgs", "_showCall", "_renderBatchRow", "appendToolBatch")
    _cards(
        tmp_path,
        "const { buildConvRow, showConvCmd, dropConvCmd, isWaiting, buildConvBatchShell } = conv;\n"
        "const toolRows = new Map(), judgeVerdicts = new Map(); let activeBatch = null;\n"
        "const proc = { noteItems() {}, placeTool: (el) => document.body.appendChild(el) };\n"
        "const messagesEl = document.body, text = () => '', nothing = () => {};\n"
        "const _refreshRowStatus = nothing, _announceAssertive = nothing, _scheduleScroll = nothing;\n"
        "const _approvalAriaLabel = text, _pendingKickerText = text, _pickBatchTier = text;\n"
        "const batchKicker = text, indexLabel = text;\n"
        "const _buildBatchActions = () => document.createElement('div');\n"
        "const _buildStatusPill = _buildBatchActions;\n"
        + "\n".join(map(_function, names))
        + """
const rows = () => items.map((it) => toolRows.get(it.call_id).row);
const shown = () => rows().flatMap((r) => r.querySelectorAll(".conv-row-cmd, .conv-row-diff"))
  .map((e) => e.textContent).join("\\n");
appendToolBatch(items, { announce: true, running: true });
ok(shown() === "", "nobody is asked yet");
appendToolBatch(items, { pending: true, cycleId: "cy" });
all({ textContent: shown() });
appendToolBatch(items, { auto: true });
ok(shown() === "", "still open");
""",
    )


def test_a_child_chat_on_the_coordinator_page(tmp_path: Path) -> None:
    _cards(
        tmp_path,
        "const { buildConvCmd, isWaiting, maxSeverityItem } = conv;\n"
        "const submitChildApproval = () => {}, _evidenceLineText = String;\n"
        + _function("_renderSubItem")
        + _function("renderApprovalBlock")
        + """
const el = renderApprovalBlock({ ws_id: "w" }, { items });
all(el);
ok(el.querySelector(".approval-disclosure").open === true, "the second call is folded away");
""",
    )


def _browser() -> str | None:
    for name in ("google-chrome", "chromium", "chrome-headless-shell"):
        if found := shutil.which(name):
            return found
    cache = Path.home() / "Library/Caches/ms-playwright"
    return next(map(str, cache.glob("chromium_headless_shell-*/*/chrome-headless-shell")), None)


_MEASURE = """<!doctype html><meta charset="utf-8">
<link rel="stylesheet" href="/base.css">
<link rel="stylesheet" href="/conversation.css">
<body><script type="module">
import { buildConvCmd } from "/conversation.js";
const twelve = (line) => Array(11).fill(line).concat("rm -rf ~/Documents").join("\\n");
const texts = { short: "ls", words: twelve("echo " + "word ".repeat(14)),
  tabs: twelve("\\t".repeat(30) + "x"), wide: twelve("\\u6f22".repeat(70)) };
const boxes = [];
for (const width of [320, 390, 768, 1280])
  for (const [name, preview] of Object.entries(texts)) {
    const at = document.createElement("div");
    at.style.width = width + "px";
    at.append(buildConvCmd({ func_name: "bash", needs_approval: true, header: "x", preview }, true));
    document.body.append(at);
    boxes.push([name, width, at]);
  }
// The observer of a card comes first, so when this one is told, all of them were.
const measured = () => new Promise((r) => new ResizeObserver(r).observe(document.body));
const seen = () => boxes.map(([name, width, at]) => {
  const box = at.querySelector(".conv-row-diff"), note = at.querySelector(".conv-diff-omit");
  return [name, width, box.scrollHeight > box.clientHeight + 1, note.offsetHeight > 0];
});
await measured();
const before = seen();
boxes.forEach(([, , at]) => { at.style.width = "390px"; });
await measured();
await fetch("/done", { method: "POST", body: JSON.stringify([before, seen()]) });
</script>"""


def test_a_phone_says_that_there_is_more(tmp_path: Path) -> None:
    """In a real browser, where it can be measured."""
    browser = _browser()
    if browser is None:
        pytest.skip("no Chrome here")
    answers: queue.Queue[Any] = queue.Queue()

    class Handler(http.server.SimpleHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path != "/":
                return super().do_GET()
            self._say(_MEASURE.encode())

        def do_POST(self) -> None:  # noqa: N802
            answers.put(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self._say(b"")

        def _say(self, body: bytes) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: Any) -> None:
            pass

    handler = functools.partial(Handler, directory=str(_ROOT / "pebble/shared_static"))
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        options = ["--headless", "--no-sandbox", "--disable-gpu", "--no-first-run"]
        running = subprocess.Popen(
            [
                browser,
                *options,
                f"--user-data-dir={tmp_path / 'profile'}",
                f"http://127.0.0.1:{server.server_port}/",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            before, after = answers.get(timeout=60)
        finally:
            running.terminate()
            running.wait(timeout=20)
            server.shutdown()
            thread.join()
    for name, width, more, noted in before + after:
        assert noted is more, (name, width)
    more_at = {(name, width) for name, width, more, _ in before if more}
    assert {("words", 320), ("words", 390)} <= more_at
    assert not any(name == "short" for name, _ in more_at)
    assert all(more for name, _, more, _ in after if name == "words")
