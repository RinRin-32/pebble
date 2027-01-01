"""The rules of the safety check over the console's API: what the judge could not
use is refused, and what the settings page sends is taken."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from pebble.console.server import (
    admin_create_heuristic_rule,
    admin_list_heuristic_rules,
    admin_update_heuristic_rule,
)
from pebble.core.approval_mode import judge_finds_harmless
from pebble.core.judge import _HEURISTIC_RULES, evaluate_heuristic
from pebble.core.rule_registry import RuleRegistry
from pebble.core.session_ui_base import SessionUIBase
from pebble.core.storage._sqlite import SQLiteBackend

if TYPE_CHECKING:
    from pathlib import Path

_URL = "/rules"


@pytest.fixture
def storage(tmp_path: Path) -> SQLiteBackend:
    return SQLiteBackend(str(tmp_path / "t.db"))


@pytest.fixture
def client(storage: SQLiteBackend, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    async def told(request: object) -> None:
        return None

    monkeypatch.setattr("pebble.core.auth.require_permission", lambda request, right: None)
    monkeypatch.setattr("pebble.console.server._audit_context", lambda request: ("ann", ""))
    monkeypatch.setattr("pebble.console.server._publish_config_change", told)
    app = Starlette(
        routes=[
            Route(_URL, admin_list_heuristic_rules),
            Route(_URL, admin_create_heuristic_rule, methods=["POST"]),
            Route(_URL + "/{rule_id}", admin_update_heuristic_rule, methods=["PUT"]),
        ]
    )
    app.state.auth_storage = storage
    return TestClient(app)


@pytest.mark.parametrize(
    "text", ["Runs {cmd}", "{", "}", "{}", "{arg_snippet.x}", "{0}", "{arg_snippet[a]}"]
)
def test_a_text_the_judge_cannot_fill_in_is_refused(client: TestClient, text: str) -> None:
    refused = client.post(_URL, json={"name": "mine", "intent_template": text})
    assert refused.status_code == 400 and "{arg_snippet}" in refused.json()["error"]
    rule = client.post(_URL, json={"name": "mine", "intent_template": "Old"}).json()
    refused = client.put(f"{_URL}/{rule['rule_id']}", json={"intent_template": text})
    assert refused.status_code == 400
    kept = {r["name"]: r for r in client.get(_URL).json()["rules"]}["mine"]
    assert kept["intent_template"] == "Old"


def test_a_changed_built_in_rule_is_used_and_fills_in_its_text(
    client: TestClient, storage: SQLiteBackend
) -> None:
    listed = {r["name"]: r for r in client.get(_URL).json()["rules"]}
    assert len(listed) == len(_HEURISTIC_RULES)
    row = {k: v for k, v in listed["rm-root"].items() if k not in {"rule_id", "source"}}
    text = "{func_name} does {arg_snippet}"
    made = client.post(_URL, json=row | {"intent_template": text, "confidence": 0.5})
    assert made.status_code == 201
    rules = RuleRegistry(storage=storage).heuristic_rules
    verdict = evaluate_heuristic("bash", {"command": "rm -rf /etc"}, "bash", rules=rules)
    assert verdict.confidence == 0.5 and verdict.intent_summary.startswith("bash does ")


def _own(client: TestClient, name: str, **more: object) -> None:
    rule = {"name": name, "tool_pattern": "bash", "tier": "high", "risk_level": "high"}
    assert client.post(_URL, json=rule | more).status_code == 201


def test_the_list_has_the_order_the_judge_uses(client: TestClient, storage: SQLiteBackend) -> None:
    _own(client, "own-no", recommendation="deny")
    _own(client, "own-look", recommendation="review", priority=3)
    _own(client, "own-critical", recommendation="review", risk_level="critical")
    _own(client, "own-fine", recommendation="approve", priority=9)
    changed = {r["name"]: r for r in client.get(_URL).json()["rules"]}["http-mutation"]
    _own(client, "http-mutation", **{k: changed[k] for k in ("recommendation", "builtin")})
    listed = [r["name"] for r in client.get(_URL).json()["rules"]]
    assert listed == [r.name for r in RuleRegistry(storage=storage).heuristic_rules]
    high = listed[listed.index("own-no") : listed.index("own-fine") + 1]
    assert high[:4] == ["own-no", "own-critical", "own-look", "sudo-su"]
    # A changed built-in one stays in its place.
    assert high.index("http-mutation") == high.index("edit-secrets") + 1


def test_an_own_no_wins_over_a_built_in_rule_of_the_same_order(
    client: TestClient, storage: SQLiteBackend
) -> None:
    def advice() -> str:
        rules = RuleRegistry(storage=storage).heuristic_rules
        command = {"command": "curl -X POST -d @f http://x"}
        return evaluate_heuristic("bash", command, "bash", rules=rules).recommendation

    assert advice() == "review"
    _own(client, "own-fine", recommendation="approve", arg_patterns=["curl"], priority=9)
    assert advice() == "review"
    _own(client, "no-curl", recommendation="deny", arg_patterns=["curl"])
    assert advice() == "deny"


@pytest.mark.parametrize("risk", ["high", "critical"])
def test_a_risky_rule_counts_also_behind_a_milder_one(
    client: TestClient, storage: SQLiteBackend, risk: str
) -> None:
    def verdict() -> dict[str, Any]:
        rules = RuleRegistry(storage=storage).heuristic_rules
        call = ("bash", {"command": "python3 a.py"}, "bash")
        return evaluate_heuristic(*call, rules=rules).to_dict()

    def unasked() -> tuple[bool, bool]:
        """With a model that finds it harmless: Smart Approvals, Auto."""
        llm = {"tier": "llm", "recommendation": "approve", "confidence": 1.0, "risk_level": "low"}
        smart = SessionUIBase()._qualifies(llm, verdict())
        return smart, smart and judge_finds_harmless(llm, verdict())

    assert unasked() == (True, True) and "highest_risk" not in verdict()
    _own(client, "odd", tier="medium", recommendation="approve", risk_level=risk, priority=5)
    shown = verdict()
    assert (shown["evidence"], shown["risk_level"]) == (
        ["Matched rule: interpreter-exec"],
        "medium",
    )
    assert shown["highest_risk"] == risk
    assert unasked() == (risk == "high", False)
    (row,) = storage.list_heuristic_rules()
    storage.update_heuristic_rule(row["rule_id"], risk_level="odd")  # by hand
    assert "highest_risk" not in verdict()
    storage.update_heuristic_rule(row["rule_id"], risk_level=risk)
    # Nor does a milder rule in front hide it.
    _own(client, "first", tier="critical", recommendation="approve", risk_level="low")
    assert verdict()["evidence"] == ["Matched rule: first"] and unasked() == (risk == "high", False)


def test_the_built_in_rules_keep_their_order() -> None:
    names = [r.name for r in RuleRegistry(storage=None).heuristic_rules]
    assert names == [r.name for r in _HEURISTIC_RULES]


def test_an_older_rule_with_a_mistake_is_marked(client: TestClient, storage: SQLiteBackend) -> None:
    _own(client, "old")
    (row,) = storage.list_heuristic_rules()
    storage.update_heuristic_rule(row["rule_id"], intent_template="Runs {cmd}")
    listed = client.get(_URL).json()["rules"]
    assert [r["name"] for r in listed if r["text_error"]] == ["old"]
