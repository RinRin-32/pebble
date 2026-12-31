"""The choice at the message box (approval_mode.js), run in node."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parent.parent / "pebble"
_MODULE = _ROOT / "shared_static/approval_mode.js"
_STATE = {
    "ok": True,
    "mode": "ask",
    "allowed": ["ask", "auto"],
    "armed": False,
    "judge": True,
    "from_server": True,
    "never_asks": False,
}

_HARNESS = """
class Node {
  constructor(tag) { this.tag = tag; this.kids = []; this.dataset = {}; this.on = {}; this.attrs = {}; }
  append(...k) { this.kids.push(...k); }
  replaceChildren(...k) { this.kids = k; }
  setAttribute(k, v) { this.attrs[k] = v; }
  removeAttribute(k) { if (k === "data-state") delete this.dataset.state; }
  addEventListener(k, f) { this.on[k] = f; }
}
globalThis.document = { createElement: (t) => new Node(t) };
globalThis.window = { confirm: () => { log.confirms++; return CONFIRM; } };
const log = { confirms: 0, toasts: [], requests: [] };
const showToast = (m, t) => log.toasts.push([m, t || ""]);
const answers = ANSWERS;
const authFetch = async (url, o) => {
  log.requests.push([(o && o.method) || "GET", o && o.body ? JSON.parse(o.body) : null]);
  const [status, data] = answers.shift();
  if (!status) throw new Error("down");
  return { status, json: async () => data };
};
const view = () => ({
  hidden: a.select.hidden, value: a.select.value, disabled: a.select.disabled,
  options: a.select.kids.map((o) => o.textContent), mark: a.select.dataset.mode,
  title: a.select.title, bar: a.bar.hidden ? null : [a.bar.dataset.state, a.bar.kids[0].textContent],
});
"""


def _run(answers: list[Any], steps: str, *, confirm: bool = True) -> dict[str, Any]:
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    source = re.sub(r"^import .*$", "", _MODULE.read_text("utf-8"), flags=re.M)
    source = source.replace("export class", "class")
    harness = _HARNESS.replace("CONFIRM", json.dumps(confirm)).replace(
        "ANSWERS", json.dumps(answers)
    )
    script = f'{harness}\n{source}\nconst a = new ApprovalMode(() => "/x");\n{steps}\n'
    script += "console.log(JSON.stringify({ ...view(), log }));"
    proc = subprocess.run(
        ["node", "--input-type=module"], input=script, capture_output=True, text=True, timeout=30
    )
    assert proc.returncode == 0, proc.stderr
    out: dict[str, Any] = json.loads(proc.stdout)
    return out


def _state(**extra: Any) -> list[Any]:
    return [200, {**_STATE, **extra}]


def test_it_offers_what_the_server_allows() -> None:
    out = _run([_state()], "await a.refresh();")
    assert out["options"] == ["Ask", "Auto"] and out["value"] == "ask"
    assert not out["disabled"] and out["bar"] is None
    out = _run([_state(allowed=["ask", "auto", "full_access"])], "await a.refresh();")
    assert out["options"] == ["Ask", "Auto", "Full access"]


def test_someone_who_may_not_switch_sees_the_choice() -> None:
    out = _run([_state(mode="auto", allowed=[])], "await a.refresh();")
    assert out["options"] == ["Auto"] and out["disabled"]


def test_auto_without_a_judge_says_so() -> None:
    out = _run([_state(mode="auto", judge=False)], "await a.refresh();")
    assert "Auto, judge off" in out["options"] and "Every call asks" in out["title"]


def test_a_chat_that_never_asks_does_not_look_like_one_that_does() -> None:
    out = _run([_state(never_asks=True)], "await a.refresh();")
    assert out["options"] == ["Never asks"] and out["disabled"] and out["mark"] == "full_access"


def test_switching() -> None:
    out = _run([_state(), _state(mode="auto")], 'await a.refresh(); await a.set("auto");')
    assert out["log"]["requests"][-1] == ["POST", {"mode": "auto"}]
    assert out["value"] == "auto" and out["log"]["confirms"] == 0


def test_full_access_is_confirmed_and_has_a_banner() -> None:
    allowed = ["ask", "auto", "full_access"]
    start = _state(mode="auto", allowed=allowed)
    armed = _state(mode="full_access", armed=True, allowed=allowed, changed_by="rin")
    steps = 'await a.refresh(); await a.set("full_access");'
    out = _run([start, armed], steps)
    assert out["bar"][0] == "armed" and "rin" in out["bar"][1]
    out = _run([start], steps, confirm=False)
    assert len(out["log"]["requests"]) == 1 and out["value"] == "auto"


@pytest.mark.parametrize("answer", [[503, {"error": "NOT saved"}], [0, None]])
def test_a_failed_switch_shows_what_is_stored(answer: list[Any]) -> None:
    out = _run(
        [_state(mode="auto"), answer, _state(mode="auto")],
        'await a.refresh(); await a.set("ask");',
    )
    assert out["value"] == "auto" and not out["disabled"]
    message, kind = out["log"]["toasts"][0]
    assert message.startswith("NOT changed to Ask") and kind == "error"


@pytest.mark.parametrize("answer", [[503, {"error": "x"}], [500, {}], [0, None]])
def test_an_unreadable_state_is_shown_as_danger(answer: list[Any]) -> None:
    out = _run([_state(), answer], "await a.refresh(); await a.refresh();")
    assert out["bar"][0] == "unknown" and out["options"] == ["Unknown"]


def test_nothing_without_a_chat() -> None:
    assert _run([[404, {}]], "await a.refresh();")["hidden"]


def test_an_old_answer_does_not_overwrite_a_new_one() -> None:
    out = _run(
        [_state(mode="ask"), _state(mode="auto")],
        'const old = a.refresh(); await a.set("auto"); await old;',
    )
    assert out["value"] == "auto"


def test_both_pages_have_it() -> None:
    pane = (_ROOT / "shared_static/interactive.js").read_text("utf-8")
    coordinator = (_ROOT / "console/static/coordinator/coordinator.js").read_text("utf-8")
    for js, name in ((pane, "this._approval"), (coordinator, "approval")):
        for call in (f"{name}.mount(", f"{name}.start()", ".stop();"):
            assert call in js, call
        assert "/approval-mode" in js


def test_the_personal_default_has_a_page() -> None:
    admin = (_ROOT / "console/static/admin.js").read_text("utf-8")
    html = (_ROOT / "console/static/index.html").read_text("utf-8")
    page = (_ROOT / "console/static/approval_settings.js").read_text("utf-8")
    assert '{ tab: "approvals", label: "Approvals", perm: null }' in admin
    assert "loadApprovalSettings()" in admin and 'id="admin-approvals-content"' in html
    assert "/static/approval_settings.js" in html
    assert '"/v1/api/approval-default"' in page
