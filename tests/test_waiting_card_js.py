"""The pages: a card that waits hides nothing, an answered one masks credentials again."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from tests.test_approve_owner_js import _ROOT, _run

if TYPE_CHECKING:
    from pathlib import Path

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
all(p._buildVoiceApproval("cy2"));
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
ok(!draw("short", true).querySelector(".conv-diff-omit"), "a short text needs no note");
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
