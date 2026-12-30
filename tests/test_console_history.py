"""The side menu's history: a user's own sessions, and per-user pins."""

from __future__ import annotations

from typing import Any

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.routing import Route
from starlette.testclient import TestClient

from pebble.console.history import list_history, set_pin
from pebble.core.auth import AuthResult


def _client(user_id: str) -> TestClient:
    class _Auth(BaseHTTPMiddleware):
        async def dispatch(self, request: Any, call_next: Any) -> Any:
            request.state.auth_result = AuthResult(
                user_id=user_id,
                scopes=frozenset({"read", "write"}),
                token_source="test",
                permissions=frozenset(),
            )
            return await call_next(request)

    return TestClient(
        Starlette(
            routes=[
                Route("/history", list_history),
                Route("/history/pins/{ws_id}", set_pin, methods=["PUT", "DELETE"]),
            ],
            middleware=[Middleware(_Auth)],
        )
    )


def _session(backend: Any, ws_id: str, user_id: str, **kw: Any) -> None:
    backend.register_workstream(ws_id, node_id="n1", user_id=user_id, name=ws_id, **kw)
    backend.save_message(ws_id, "user", "hi")


def _ids(rows: list[dict[str, Any]]) -> list[str]:
    return [row["ws_id"] for row in rows]


@pytest.fixture
def sessions(backend: Any) -> Any:
    _session(backend, "mine-1", "u1")
    _session(backend, "mine-2", "u1")
    _session(backend, "child", "u1", parent_ws_id="mine-1")
    _session(backend, "theirs", "u2")
    return backend


def test_lists_only_the_callers_top_level_sessions(sessions: Any) -> None:
    got = _client("u1").get("/history").json()
    assert got["pinned"] == []
    assert sorted(_ids(got["recent"])) == ["mine-1", "mine-2"]
    assert got["recent"][0]["title"] == got["recent"][0]["ws_id"]
    assert got["recent"][0]["node_id"] == "n1"


def test_pin_moves_a_session_and_unpin_returns_it(sessions: Any) -> None:
    c = _client("u1")
    assert c.put("/history/pins/mine-1").status_code == 200
    assert c.put("/history/pins/mine-1").status_code == 200  # repeat is harmless
    got = c.get("/history").json()
    assert (_ids(got["pinned"]), _ids(got["recent"])) == (["mine-1"], ["mine-2"])
    assert c.delete("/history/pins/mine-1").status_code == 200
    got = c.get("/history").json()
    assert got["pinned"] == []
    assert sorted(_ids(got["recent"])) == ["mine-1", "mine-2"]


def test_pins_belong_to_one_user(sessions: Any) -> None:
    _client("u1").put("/history/pins/mine-1")
    assert _client("u2").get("/history").json()["pinned"] == []


def test_cannot_pin_what_does_not_exist(sessions: Any) -> None:
    assert _client("u1").put("/history/pins/nope").status_code == 404


def test_deleted_session_leaves_the_menu(sessions: Any) -> None:
    c = _client("u1")
    c.put("/history/pins/mine-1")
    sessions.delete_workstream("mine-1")
    got = c.get("/history").json()
    assert "mine-1" not in _ids(got["pinned"]) + _ids(got["recent"])


def test_without_a_user_there_is_no_history(sessions: Any) -> None:
    c = _client("")
    assert c.get("/history").json() == {"pinned": [], "recent": []}
    assert c.put("/history/pins/mine-1").status_code == 403
