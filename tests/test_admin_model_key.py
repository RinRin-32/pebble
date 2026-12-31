"""Models in the administration: where a stored key goes, and what the nodes still have."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.routing import Route
from starlette.testclient import TestClient

from pebble.console import server
from pebble.core.storage._sqlite import SQLiteBackend
from tests._coord_test_helpers import _AuthMiddleware

_BASE = "/v1/api/admin/model-definitions"
_HOME = "http://home.test/v1"


@pytest.fixture
def storage(tmp_path: Any) -> SQLiteBackend:
    return SQLiteBackend(str(tmp_path / "models.db"))


@pytest.fixture
def client(storage: SQLiteBackend) -> TestClient:
    app = Starlette(
        routes=[
            Route(_BASE, server.admin_list_model_definitions),
            Route(_BASE + "/detect", server.admin_detect_model, methods=["POST"]),
            Route(_BASE + "/{definition_id}", server.admin_get_model_definition),
            Route(
                _BASE + "/{definition_id}", server.admin_update_model_definition, methods=["PUT"]
            ),
        ],
        middleware=[Middleware(_AuthMiddleware)],
    )
    app.state.auth_storage = storage
    app.state.config_store = MagicMock()
    app.state.config_store.get.return_value = ""
    client = TestClient(app)
    client.headers.update({"X-Test-User": "admin", "X-Test-Perms": "admin.models"})
    return client


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Address and key of each request to a model server."""
    seen: list[tuple[str, str]] = []

    def probe(_provider: str, url: str, key: str, _model: str) -> dict[str, Any]:
        seen.append((url, key))
        return {"reachable": True}

    def calibrate(url: str, _model: str, key: str, _text: str) -> tuple[None, str]:
        seen.append((url, key))
        return None, "no"

    monkeypatch.setattr("pebble.core.model_registry.probe_model_endpoint", probe)
    monkeypatch.setattr(server, "_run_rerank_calibration", calibrate)
    return seen


def _store(storage: SQLiteBackend, **more: Any) -> None:
    storage.create_model_definition(
        **{
            "definition_id": "m1",
            "alias": "home",
            "model": "m",
            "provider": "openai-compatible",
            "base_url": _HOME,
            "api_key": "stored",
            "context_window": 0,
            "capabilities": json.dumps({}),
            "created_by": "admin",
        }
        | more
    )


def _try(client: TestClient, **body: Any) -> Any:
    sent = {"provider": "openai-compatible", "model": "m", "definition_id": "m1"} | body
    return client.post(_BASE + "/detect", json=sent)


@pytest.mark.parametrize("url", ["", _HOME, _HOME + "/"])
def test_the_stored_key_goes_to_the_stored_address(
    storage: SQLiteBackend, client: TestClient, calls: list[tuple[str, str]], url: str
) -> None:
    _store(storage)
    assert _try(client, base_url=url).status_code == 200
    assert calls == [(url or _HOME, "stored")]


@pytest.mark.parametrize("rerank", [False, True])
@pytest.mark.parametrize("key", ["", "***"])
def test_another_address_needs_its_own_key(
    storage: SQLiteBackend,
    client: TestClient,
    calls: list[tuple[str, str]],
    key: str,
    rerank: bool,
) -> None:
    _store(storage)
    other = {"base_url": "http://other.test/v1", "supports_rerank": rerank}
    answer = _try(client, api_key=key, **other)
    assert answer.status_code == 400 and "API key" in answer.json()["error"]
    assert calls == []
    _try(client, api_key="typed", **other)
    assert calls == [("http://other.test/v1", "typed")]


def test_another_provider_is_another_address(
    storage: SQLiteBackend, client: TestClient, calls: list[tuple[str, str]]
) -> None:
    _store(storage, provider="openai", base_url="")
    assert _try(client, provider="anthropic").status_code == 400
    assert calls == []
    assert _try(client, provider="openai").status_code == 200
    # The usual address, written out, is the same one.
    assert _try(client, provider="openai", base_url="https://api.openai.com/v1").is_success
    assert [key for _, key in calls] == ["stored", "stored"]


@pytest.mark.parametrize("key", [{}, {"api_key": ""}, {"api_key": "***"}])
@pytest.mark.parametrize(
    "change",
    [{"base_url": "http://other.test/v1"}, {"provider": "anthropic", "base_url": ""}],
)
def test_saving_another_address_needs_its_own_key(
    storage: SQLiteBackend, client: TestClient, change: dict[str, str], key: dict[str, str]
) -> None:
    _store(storage)
    answer = client.put(_BASE + "/m1", json={"alias": "new", **change, **key})
    assert answer.status_code == 400
    assert answer.json()["error"] == "Enter the API key for the new address"
    row = storage.get_model_definition("m1")
    assert row and (row["alias"], row["base_url"], row["api_key"]) == ("home", _HOME, "stored")


def test_another_provider_alone_needs_its_own_key(
    storage: SQLiteBackend, client: TestClient
) -> None:
    _store(storage, provider="openai", base_url="")
    assert client.put(_BASE + "/m1", json={"provider": "anthropic"}).status_code == 400
    assert client.put(_BASE + "/m1", json={"provider": "openai"}).status_code == 200


@pytest.mark.parametrize("change", [{"base_url": _HOME + "/"}, {"alias": "new"}])
def test_saving_the_same_address_keeps_the_key(
    storage: SQLiteBackend, client: TestClient, change: dict[str, str]
) -> None:
    _store(storage)
    assert client.put(_BASE + "/m1", json=change | {"api_key": ""}).status_code == 200
    row = storage.get_model_definition("m1")
    assert row and row["api_key"] == "stored"


def test_another_address_is_saved_with_a_typed_key_or_when_none_is_stored(
    storage: SQLiteBackend, client: TestClient
) -> None:
    _store(storage)
    _store(storage, definition_id="m2", alias="free", api_key="")
    other = {"base_url": "http://other.test/v1"}
    assert client.put(_BASE + "/m1", json=other | {"api_key": "typed"}).status_code == 200
    assert client.put(_BASE + "/m2", json=other).status_code == 200
    rows = [storage.get_model_definition(i) for i in ("m1", "m2")]
    assert [(r["base_url"], r["api_key"]) for r in rows if r] == [
        ("http://other.test/v1", "typed"),
        ("http://other.test/v1", ""),
    ]


def test_without_a_stored_key_every_address_can_be_tried(
    storage: SQLiteBackend, client: TestClient, calls: list[tuple[str, str]]
) -> None:
    _store(storage, api_key="")
    assert _try(client, base_url="http://other.test/v1").status_code == 200
    assert calls == [("http://other.test/v1", "")]


def test_what_only_nodes_have_is_from_their_file_or_was_deleted(
    storage: SQLiteBackend, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _store(storage)
    nodes = {
        "one": {"gone": {"source": "db"}, "file": {"source": "config"}, "both": {"source": "db"}},
        "two": {"both": {"source": "config"}, "home": {"source": "db"}},
    }
    monkeypatch.setattr(server, "_collect_model_status", AsyncMock(return_value=nodes))
    client.app.state.config_store.get.return_value = "gone"  # type: ignore[attr-defined]
    answer = client.get(_BASE).json()
    found = {m["alias"]: (m["source"], m["enabled"]) for m in answer["models"]}
    assert found == {
        "home": ("db", True),
        "both": ("config", True),
        "file": ("config", True),
        "gone": ("removed", False),
    }
    assert answer["default_alias"] == "home"


def test_a_model_says_what_it_is_used_for(storage: SQLiteBackend, client: TestClient) -> None:
    _store(storage)
    chosen = {"judge.model": "home", "model.default_alias": "other"}
    client.app.state.config_store.get.side_effect = chosen.get  # type: ignore[attr-defined]
    answer = client.get(_BASE + "/m1").json()
    assert answer["used_for"] == ["judge.model"] and answer["api_key"] == "***"
