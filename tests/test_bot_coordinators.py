"""The coordinators of the Discord and Slack bots, and a coordinator while the database is away."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
import sqlalchemy as sa

from pebble.console.server import _coordinator_tenant_check, _resolve_coordinator_or_404
from pebble.core.auth import CHANNEL_GATEWAY, bots_coordinator_scope
from pebble.core.memory import get_structured_memory_by_name as look_up
from pebble.core.memory import save_structured_memory
from pebble.core.storage import get_storage
from pebble.core.storage._schema import workstreams
from pebble.core.workstream import WorkstreamKind
from tests._session_helpers import make_session
from tests.test_memory_person import _text, _tool
from tests.test_open_connections import _request

ONE, OTHER = "a1" * 16, "b2" * 16


def _coordinator(ws_id: str, owner: str = CHANNEL_GATEWAY) -> Any:
    get_storage().register_workstream(ws_id, kind="coordinator", user_id=owner)
    session = make_session(ws_id=ws_id, user_id=owner, kind=WorkstreamKind.COORDINATOR)
    session.ui = MagicMock()
    return session


def test_each_coordinator_of_the_bots_has_its_own_memories(tmp_db: Any) -> None:
    save_structured_memory("old", "old-tea", scope="coordinator", scope_id=CHANNEL_GATEWAY)
    _tool(_coordinator(ONE), action="save", name="drink", content="one-tea")
    for ws_id, known in ((ONE, True), (OTHER, False)):
        session = _coordinator(ws_id)  # opened again, or another one
        session._init_system_messages()
        for answer in (_text(session), _tool(session, action="list")):
            assert ("one-tea" in answer) is known and "old-tea" not in answer
        assert session._visible_memory_count() == int(known)
    assert look_up("old", "coordinator", CHANNEL_GATEWAY)


def test_those_of_a_person_share_them_as_before(tmp_db: Any) -> None:
    _tool(_coordinator(ONE, "alice"), action="save", name="drink", content="one-tea")
    assert "one-tea" in _tool(_coordinator(OTHER, "alice"), action="list")
    assert look_up("drink", "coordinator", "alice")


@pytest.mark.parametrize("how", ["deleted", "empty", "old"])
def test_they_go_with_the_coordinator(storage: Any, how: str) -> None:
    kept = [("coordinator", CHANNEL_GATEWAY), ("coordinator", bots_coordinator_scope(OTHER))]
    gone = ("coordinator", bots_coordinator_scope(ONE))
    for number, (scope, scope_id) in enumerate([*kept, gone]):
        storage.create_structured_memory(f"m{number}", "a", "", "general", scope, scope_id, "x")
    for ws_id in (ONE, OTHER):
        storage.register_workstream(ws_id, kind="coordinator", user_id=CHANNEL_GATEWAY)
    storage.save_message(OTHER, "user", "hello")
    if how == "deleted":
        assert storage.delete_workstream(ONE)
    elif how == "empty":
        assert storage.prune_workstreams() == (1, 0)
    else:
        storage.save_message(ONE, "user", "hello")
        storage.set_workstream_alias(OTHER, "kept")
        with storage._conn() as conn:
            conn.execute(sa.update(workstreams).values(updated="2001-01-01T00:00:00"))
            conn.commit()
        assert storage.prune_workstreams(retention_days=30) == (0, 1)
    left = {(m["scope"], m["scope_id"]) for m in storage.list_structured_memories()}
    assert left == set(kept)


@pytest.mark.parametrize("who", ["coordinator", "its children"])
@pytest.mark.parametrize("loaded", [True, False])
def test_unsure_is_not_a_refusal(tmp_db: Any, monkeypatch: Any, loaded: bool, who: str) -> None:
    store = get_storage()
    store.create_project("p1", "Plans", "alice", visibility="private")
    store.add_project_member("p1", "carol")
    store.register_workstream(ONE, kind="coordinator", user_id="alice", project_id="p1")
    pane = SimpleNamespace(id=ONE, user_id="alice", project_id="p1")
    mgr = SimpleNamespace(get=lambda _id: pane if loaded else None)

    def opened(person: str, ws_id: str = ONE) -> int:
        request = _request(person)
        request.app.state.auth_storage = store
        if who == "coordinator":
            err = _coordinator_tenant_check(request, ws_id, mgr)
        else:
            err = asyncio.run(_resolve_coordinator_or_404(request, mgr, store, ws_id, person))[1]
        return err.status_code if err else 200

    people = ("alice", "carol", "bob")
    assert [opened(p) for p in people] == [200, 200, 404]
    with monkeypatch.context() as down:
        down.setattr(store, "get_project", lambda _id: 1 / 0)
        assert [opened(p) for p in people] == [200, 503, 503]
    with monkeypatch.context() as down:
        down.setattr(store, "get_workstream", lambda _id: 1 / 0)
        assert opened("carol") == (200 if loaded else 503)
    if not loaded:
        assert opened("alice", OTHER) == 404
