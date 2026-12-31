"""The rules of the safety check over the console's API: what the judge could not
use is refused, and what the settings page sends is taken."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from pebble.console.server import (
    admin_create_heuristic_rule,
    admin_list_heuristic_rules,
    admin_update_heuristic_rule,
)
from pebble.core.judge import _HEURISTIC_RULES, evaluate_heuristic
from pebble.core.rule_registry import RuleRegistry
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


@pytest.mark.parametrize("text", ["Runs {cmd}", "{", "}", "{}", "{arg_snippet.x}", "{0}"])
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
