"""Who may reach a node's admin routes, also through the console's ``/node/{id}/``."""

from __future__ import annotations

import asyncio
import logging
import queue
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
from starlette.testclient import TestClient

from pebble.console.server import _proxy_auth_headers, _publish_config_change
from pebble.core.auth import AuthResult
from pebble.server import create_app

_SECRET = "test-jwt-secret-minimum-32-chars!"
_SCOPES = frozenset({"read", "write", "approve"})
_ADMIN = frozenset({"admin.settings", "admin.judge", "admin.models", "admin.mcp", "admin.users"})

_ROUTES = {
    ("GET", "/api/admin/settings"): {"admin.settings"},
    ("POST", "/api/admin/settings/interface.theme"): {"admin.settings"},
    ("PUT", "/api/admin/settings/interface.theme"): {"admin.settings"},
    # What the console calls after a save of settings, judge rules or models.
    ("POST", "/api/_internal/config-reload"): {"admin.settings", "admin.judge", "admin.models"},
    ("POST", "/api/_internal/mcp-reload"): {"admin.mcp"},
    ("GET", "/api/_internal/mcp-status"): {"admin.mcp"},
    ("POST", "/api/_internal/mcp-refresh/srv"): {"admin.mcp"},
    ("POST", "/api/_internal/mcp-reconnect/srv"): {"admin.mcp"},
    ("POST", "/api/_internal/model-reload"): {"admin.models"},
    ("GET", "/api/_internal/model-status"): {"admin.models"},
}


@pytest.fixture
def app() -> Any:
    mcp = MagicMock()
    mcp.get_all_server_status.return_value = {}
    mcp.get_server_status.return_value = {}
    mcp.reconcile_sync.return_value = {}
    mcp.reconnect_sync.return_value = {}
    return create_app(
        workstreams=MagicMock(),
        global_queue=queue.Queue(),
        global_listeners=[],
        global_listeners_lock=threading.Lock(),
        skip_permissions=False,
        jwt_secret=_SECRET,
        auth_storage=MagicMock(),
        mcp_client=mcp,
    )


def _status(app: Any, route: tuple[str, str], rights: set[str], **scopes: Any) -> int:
    """Call *route* with the token the console makes for a person with *rights*."""
    person = AuthResult(
        user_id="ben",
        scopes=scopes.get("scopes", _SCOPES),
        token_source="password",
        permissions=frozenset(rights),
    )
    headers = _proxy_auth_headers(
        SimpleNamespace(  # type: ignore[arg-type]
            state=SimpleNamespace(auth_result=person),
            app=SimpleNamespace(state=SimpleNamespace(jwt_secret=_SECRET)),
        )
    )
    method, path = route
    body = {} if method == "GET" else {"json": {}}
    client = TestClient(app, raise_server_exceptions=False)
    return client.request(method, "/v1" + path, headers=headers, **body).status_code


@pytest.mark.parametrize("route", _ROUTES, ids=" ".join)
def test_only_the_right_for_it_opens_a_route(app: Any, route: tuple[str, str]) -> None:
    ordinary = {"read", "write", "approve", "tools.approve", "workstreams.create", "project.read"}
    assert _status(app, route, ordinary) == 403
    for right in _ADMIN:
        allowed = _status(app, route, ordinary | {right}) not in (401, 403)
        assert allowed == (right in _ROUTES[route]), right


@pytest.mark.parametrize("route", _ROUTES, ids=" ".join)
def test_the_consoles_own_token_opens_it(app: Any, route: tuple[str, str]) -> None:
    assert _status(app, route, set(), scopes=_SCOPES | {"service"}) not in (401, 403)


def test_no_admin_route_is_missing_above(app: Any) -> None:
    v1 = next(r for r in app.routes if getattr(r, "path", "") == "/v1")
    found = {
        (method, r.path)
        for r in v1.routes
        if r.path.startswith(("/api/admin/", "/api/_internal/"))
        for method in r.methods - {"HEAD"}
    }
    listed = {
        (m, p.replace("interface.theme", "{key:path}").replace("/srv", "/{name}"))
        for m, p in _ROUTES
    }
    assert found == listed


def test_the_console_logs_a_node_that_refuses_to_reload(caplog: pytest.LogCaptureFixture) -> None:
    async def publish() -> None:
        def answer(request: httpx.Request) -> httpx.Response:
            return httpx.Response({"good": 200, "old": 403}[request.url.host])

        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            collector = MagicMock()
            collector.get_all_nodes.return_value = [
                {"server_url": "http://good"},
                {"server_url": "http://old"},
            ]
            state = SimpleNamespace(collector=collector, proxy_client=client)
            await _publish_config_change(SimpleNamespace(app=SimpleNamespace(state=state)))  # type: ignore[arg-type]

    with caplog.at_level(logging.WARNING, logger="pebble.console.server"):
        asyncio.run(publish())
    said = [r.getMessage() for r in caplog.records if r.name == "pebble.console.server"]
    assert said == ["Config reload: http://old answered 403"]
