"""The approval card of a step only one person may approve, run under node."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent

_SETUP = """
import {{ installFakeDom }} from "file://{root}/tests/_fake_dom.mjs";
installFakeDom();
document.getElementById = () => null;
let me = "ann";
globalThis.sessionStorage = {{ getItem: (k) => (k === "ts.user_id" ? me : null), setItem() {{}} }};
const posts = [];
let answer = 200;
globalThis.fetch = async (url, opts) => {{
  posts.push(JSON.parse(opts.body));
  return {{ status: answer, ok: answer < 400, headers: new Map(), json: async () => ({{}}) }};
}};
const {{ InteractivePane: Pane }} = await import("file://{root}/pebble/shared_static/interactive.js");
const {{ buildConvActions }} = await import("file://{root}/pebble/shared_static/conversation.js");
function ok(c, m) {{ if (!c) throw new Error(m); }}
function pane(items) {{
  const block = document.createElement("div");
  block.className = "conv-batch";
  document.body.appendChild(block);
  block.appendChild(buildConvActions({{ withFeedback: true }}));
  const p = Object.create(Pane.prototype);
  Object.assign(p, {{
    approvalCycles: new Map(), wsId: "ws", _base: "", errors: [],
    inputEl: {{ focus() {{}} }}, _proc: {{ refresh() {{}} }}, _live: {{ approvals() {{}} }},
    isNearBottom: () => true, scrollToBottom() {{}}, _reconcileSendDisabled() {{}},
    addErrorMessage(m) {{ this.errors.push(m); }},
  }});
  p._registerApprovalCycle("cy", [block], items);
  return [p, block];
}}
const step = [{{ call_id: "c1", func_name: "computer", needs_approval: true, approver: "ann" }}];
const settled = () => new Promise((r) => setTimeout(r, 20));
"""


def _run(tmp_path: Path, body: str) -> None:
    if shutil.which("node") is None:
        pytest.skip("node binary not available on PATH")
    script = tmp_path / "harness.mjs"
    # The page keeps timers going, hence the explicit exit.
    script.write_text(
        _SETUP.format(root=_ROOT) + body + "\nconsole.log('OK');\nprocess.exit(0);\n",
        encoding="utf-8",
    )
    proc = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=20)
    assert proc.returncode == 0 and "OK" in proc.stdout, proc.stderr


def test_the_owner_approves(tmp_path: Path) -> None:
    _run(
        tmp_path,
        """
const [p, block] = pane(step);
p.resolveApproval(true, false, "", false, "cy");
await settled();
ok(posts.length === 1 && posts[0].approved === true, "sent");
ok(block.classList.contains("conv-batch--approved") && !p.pendingApproval, "shown");
""",
    )


def test_others_cannot_approve_but_can_deny(tmp_path: Path) -> None:
    _run(
        tmp_path,
        """
me = "bob";
const [p, block] = pane(step);
p.resolveApproval(true, false, "", false, "cy");  // what the y key does
await settled();
ok(posts.length === 0 && p.pendingApproval, "no yes from bob");
ok(block.querySelector(".conv-actions"), "the buttons stay");
p.resolveApproval(false, false, "", false, "cy");
await settled();
ok(posts.length === 1 && posts[0].approved === false, "bob says no");
ok(block.classList.contains("conv-batch--denied"), "shown");
const actions = buildConvActions({ approveBlocked: "why", alwaysLabel: "x" });
const off = [...actions.querySelectorAll("button")].map((b) => !!b.disabled);
ok(JSON.stringify(off) === "[false,true,true]", "deny stays: " + off);
""",
    )


def test_a_yes_the_server_refuses_brings_the_card_back(tmp_path: Path) -> None:
    _run(
        tmp_path,
        """
me = null;  // this page does not know who it is
answer = 403;
const [p, block] = pane(step);
p.resolveApproval(true, false, "", false, "cy");
await settled();
ok(posts.length === 1, "sent");
ok(p.pendingApproval && p.approvalCycles.has("cy"), "still open");
ok(!block.classList.contains("conv-batch--approved"), "not shown as approved");
ok(!block.querySelector(".conv-status") && block.querySelector(".conv-actions"), "buttons back");
ok(p.errors.length === 1, "said why");
""",
    )
