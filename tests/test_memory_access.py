"""The memories API gives each person what they may see."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.routing import Route
from starlette.testclient import TestClient

from pebble.core.auth import AuthResult
from pebble.core.storage import get_storage
from pebble.server import delete_memory_endpoint, list_memories, save_memory, search_memories

CLOSED, OPEN = "a1" * 16, "b2" * 16
# One memory in each place, named after it.
PLACES = {
    "general": ("global", ""),
    "alices": ("user", "alice"),
    "bobs": ("user", "bob"),
    "closed_chat": ("workstream", CLOSED),
    "open_chat": ("workstream", OPEN),
    "closed_project": ("project", "p1"),
    "coordinators": ("coordinator", "alice"),
}


class _Login(BaseHTTPMiddleware):
    async def dispatch(self, request: Any, call_next: Any) -> Any:
        person = request.headers.get("x-person", "")
        scopes = {"read", "write"} | ({"service"} if person == "gateway" else set())
        request.state.auth_result = AuthResult(
            user_id=person,
            scopes=frozenset(scopes),
            token_source="test",
            permissions=frozenset({"admin.memories"} if person == "root" else ()),
        )
        return await call_next(request)


@pytest.fixture
def client(tmp_db: Any) -> TestClient:
    """alice has a private project with a chat; carol is a member, bob is not."""
    store = get_storage()
    store.create_role("reader", "reader", "reader", "project.read", False)
    for person in ("alice", "bob", "carol", "dan"):
        store.create_user(person, person, person, "x")
    for person in ("bob", "carol"):
        store.assign_role(person, "reader")
    store.create_project("p1", "Plans", "alice", visibility="private")
    store.add_project_member("p1", "carol")
    store.register_workstream(CLOSED, user_id="alice", project_id="p1")
    store.register_workstream(OPEN, user_id="alice")
    for number, (name, (scope, scope_id)) in enumerate(PLACES.items()):
        store.create_structured_memory(f"m{number}", name, "", "general", scope, scope_id, "a word")
    app = Starlette(
        routes=[
            Route("/m", list_memories),
            Route("/m", save_memory, methods=["POST"]),
            Route("/m/search", search_memories, methods=["POST"]),
            Route("/m/{name}", delete_memory_endpoint, methods=["DELETE"]),
        ],
        middleware=[Middleware(_Login)],
    )
    app.state.workstreams = MagicMock(get=lambda _ws_id: None)  # no chat is loaded
    return TestClient(app)


def _read(client: TestClient, how: str, person: str, scope: str = "", scope_id: str = "") -> Any:
    """The names found, or the status of a refusal."""
    asked = {"scope": scope, "scope_id": scope_id}
    head = {"x-person": person}
    if how == "list":
        got = client.get("/m", params=asked, headers=head)
    else:
        got = client.post("/m/search", json={"query": "word", **asked}, headers=head)
    if got.status_code != 200:
        return got.status_code
    return {row["name"] for row in got.json()["memories"]}


@pytest.mark.parametrize("how", ["list", "search"])
def test_without_a_scope_the_general_ones_and_ones_own(client: TestClient, how: str) -> None:
    assert _read(client, how, "alice") == {"general", "alices"}
    assert _read(client, how, "bob") == {"general", "bobs"}
    assert _read(client, how, "gateway") == {"general"}
    assert _read(client, how, "") == {"general"}


@pytest.mark.parametrize("how", ["list", "search"])
@pytest.mark.parametrize(
    ("scope", "scope_id", "name", "people"),
    [
        ("workstream", CLOSED, "closed_chat", {"alice", "carol"}),
        ("workstream", OPEN, "open_chat", {"alice", "bob", "carol", "gateway", ""}),
        ("project", "p1", "closed_project", {"alice", "carol"}),
    ],
)
def test_those_of_a_chat_or_project_for_whoever_may_open_it(
    client: TestClient, how: str, scope: str, scope_id: str, name: str, people: set[str]
) -> None:
    for person in ("alice", "bob", "carol", "gateway", ""):
        want = {name} if person in people else 404
        assert _read(client, how, person, scope, scope_id) == want, person


@pytest.mark.parametrize("how", ["list", "search"])
def test_a_scope_needs_its_id_and_a_known_name(client: TestClient, how: str) -> None:
    for scope in ("workstream", "project", " workstream "):
        assert _read(client, how, "alice", scope) == 400
        assert _read(client, how, "alice", scope, "  ") == 400
    assert _read(client, how, "alice", "coordinator", "alice") == 400
    assert _read(client, how, "alice", "coordinator") == 400
    assert _read(client, how, "bob", " user ", "alice") == 403
    assert _read(client, how, "", "user") == 400


def test_not_there_and_not_allowed_look_the_same(client: TestClient) -> None:
    for scope, there in (("workstream", CLOSED), ("project", "p1")):
        said = [
            client.get(f"/m?scope={scope}&scope_id={name}", headers={"x-person": "bob"})
            for name in (there, "c3" * 16)
        ]
        assert said[0].status_code == said[1].status_code == 404
        assert said[0].content == said[1].content


@pytest.mark.parametrize(
    ("person", "code"),
    # carol may read the chat, but only its owner changes what it remembers.
    [("alice", 201), ("carol", 403), ("bob", 404), ("gateway", 404), ("", 404)],
)
def test_saving_and_deleting_in_a_chat(client: TestClient, person: str, code: int) -> None:
    store = get_storage()
    may = code == 201
    head = {"x-person": person}
    body = {"name": "new", "content": "x", "scope": "workstream", "scope_id": CLOSED}
    assert client.post("/m", json=body, headers=head).status_code == code
    assert bool(store.get_structured_memory_by_name("new", "workstream", CLOSED)) is may
    path = f"/m/closed_chat?scope=workstream&scope_id={CLOSED}"
    assert client.delete(path, headers=head).status_code == (200 if may else code)
    left = store.get_structured_memory_by_name("closed_chat", "workstream", CLOSED)
    assert bool(left) is not may


def test_nobody_saves_or_deletes_for_a_project_or_another_person(client: TestClient) -> None:
    head = {"x-person": "bob"}
    for scope, scope_id, code in (("project", "p1", 400), ("user", "alice", 403)):
        body = {"name": "new", "content": "x", "scope": scope, "scope_id": scope_id}
        assert client.post("/m", json=body, headers=head).status_code == code
        path = f"/m/alices?scope={scope}&scope_id={scope_id}"
        assert client.delete(path, headers=head).status_code == code
    assert get_storage().get_structured_memory_by_name("alices", "user", "alice")


def test_what_everybody_shares_and_ones_own(client: TestClient) -> None:
    head = {"x-person": "root"}
    shared = {"name": "new", "content": "x", "scope": "global"}
    assert client.post("/m", json=shared, headers=head).status_code == 201
    assert client.delete("/m/new?scope=global", headers=head).status_code == 200
    head = {"x-person": "bob"}
    own = {"name": "mine", "content": "x", "scope": "user"}
    assert client.post("/m", json=own, headers=head).json()["scope_id"] == "bob"
    assert client.delete("/m/mine?scope=user", headers=head).status_code == 200


@pytest.mark.parametrize("look", ["get_workstream", "get_project"])
def test_if_the_database_fails_the_answer_is_no(
    client: TestClient, monkeypatch: Any, look: str
) -> None:
    monkeypatch.setattr(get_storage(), look, MagicMock(side_effect=RuntimeError("down")))
    for how in ("list", "search"):
        assert _read(client, how, "bob", "workstream", CLOSED) in (404, 503)
    assert _read(client, "list", "bob", "project", "p1") == 404
