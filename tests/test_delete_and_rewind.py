"""Who deletes a chat for good, and who takes messages back."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from pebble.core.access import NOT_YOURS_TO_DELETE
from pebble.core.auth import JWT_AUD_SERVER, create_jwt
from pebble.core.storage import get_storage
from tests._session_helpers import make_session
from tests.test_server_authz import _TEST_JWT_SECRET, _auth
from tests.test_server_authz import app_client as _app_client

app_client = _app_client  # the fixture

CHAT, OTHER, NOBODYS = "a1" * 16, "b2" * 16, "c3" * 16


def _login(person: str, source: str = "test", scopes: str = "read write", may: str = "") -> Any:
    token = create_jwt(
        user_id=person,
        scopes=frozenset(scopes.split()),
        source=source,
        secret=_TEST_JWT_SECRET,
        audience=JWT_AUD_SERVER,
        permissions=frozenset(may.split()),
    )
    return {"Authorization": f"Bearer {token}"}


def _there(ws_id: str = CHAT) -> bool:
    return get_storage().get_workstream(ws_id) is not None


@pytest.mark.parametrize(
    ("who", "may"),
    [
        (_login("alice"), True),
        (_login("alice", source="coordinator"), True),  # a coordinator tidies up its chats
        (_login("root", may="admin.users"), True),
        (_login("machine", scopes="read write service"), True),
        (_login("bob"), False),
        (_login("bob", source="coordinator"), False),
        (_login("bob", may="workstreams.close conversation.modify tools.approve"), False),
    ],
)
@pytest.mark.parametrize("loaded", [False, True])
def test_only_its_owner_or_an_administrator_deletes_a_chat(
    app_client: Any, who: Any, may: bool, loaded: bool
) -> None:
    client, mgr = app_client
    if loaded:
        ws_id = mgr.create(user_id="alice", name="x").id
    else:
        ws_id = CHAT
        get_storage().register_workstream(CHAT, user_id="alice")
    got = client.post(f"/v1/api/workstreams/{ws_id}/delete", headers=who)
    assert got.status_code == (200 if may else 403)
    assert _there(ws_id) is not may
    if not may:
        assert got.json()["error"] == NOT_YOURS_TO_DELETE


def test_a_chat_of_nobody_is_for_administrators(app_client: Any) -> None:
    client, _mgr = app_client
    get_storage().register_workstream(NOBODYS, user_id="")
    url = f"/v1/api/workstreams/{NOBODYS}/delete"
    assert client.post(url, headers=_login("bob")).status_code == 403
    assert client.post(url, headers=_login("root", may="admin.users")).status_code == 200


def test_no_deletion_while_the_owner_is_unknown(app_client: Any, monkeypatch: Any) -> None:
    client, _mgr = app_client
    get_storage().register_workstream(CHAT, user_id="alice")
    rows = [get_storage().get_workstream(CHAT)] * 2  # for the look at the chat itself
    monkeypatch.setattr(get_storage(), "get_workstream", lambda _id: rows.pop())
    got = client.post(f"/v1/api/workstreams/{CHAT}/delete", headers=_login("alice"))
    monkeypatch.undo()
    assert got.status_code == 500 and _there()


@pytest.fixture
def pane(tmp_db: Any) -> Any:
    for ws_id, owner in ((CHAT, "alice"), (OTHER, "bob")):
        get_storage().register_workstream(ws_id, user_id=owner)
        get_storage().save_message(ws_id, "user", "hello")
    session = make_session(ws_id=CHAT, user_id="alice")
    session.ui = MagicMock()
    return session


@pytest.mark.parametrize("may", [True, False, None])
def test_the_command_asks_too(pane: Any, may: bool | None) -> None:
    asked: list[str] = []
    told: list[str] = []

    def may_delete(ws_id: str) -> bool:
        asked.append(ws_id)
        return bool(may)

    check = None if may is None else may_delete  # None: the command line
    pane.handle_command(f"/delete {OTHER}", may_delete=check, answer=told.append)
    assert _there(OTHER) is (may is False)
    assert asked == ([] if may is None else [OTHER])
    assert told == ([NOT_YOURS_TO_DELETE] if may is False else [])


def test_the_server_gives_the_command_that_check(app_client: Any, monkeypatch: Any) -> None:
    client, mgr = app_client
    ws = mgr.create(user_id="alice", name="x")
    for ws_id, owner in ((CHAT, "alice"), (OTHER, "bob")):
        get_storage().register_workstream(ws_id, user_id=owner)
    got: dict[str, bool] = {}

    def handle(_cmd: str, *, may_delete: Any, **_more: Any) -> bool:
        got.update({ws_id: may_delete(ws_id) for ws_id in (CHAT, OTHER)})
        return False

    monkeypatch.setattr(ws.session, "handle_command", handle)
    body = {"command": "/delete x", "ws_id": ws.id}
    assert client.post("/v1/api/command", json=body, headers=_login("bob")).status_code == 200
    assert got == {CHAT: False, OTHER: True}


def _talk(session: Any, *people: str) -> None:
    for person in people:
        session.bind_acting_user(person)
        session._append_user_turn(f"from {person}", ())


@pytest.mark.parametrize(
    ("talk", "turns", "bob_may"),
    [
        ("alice bob", 1, True),
        ("alice bob", 2, False),
        ("alice bob bob", 2, True),
        ("bob alice", 1, False),
        ("bob alice bob", 2, False),
        ("bob bob", 9, True),
        ("bob alice", 9, False),
        ("", 1, True),  # nothing there to take back
    ],
)
def test_others_take_back_only_their_own(pane: Any, talk: str, turns: int, bob_may: bool) -> None:
    _talk(pane, *talk.split())
    assert pane.may_rewind(turns, "bob") is bob_may
    assert pane.may_rewind(turns, "alice")


def test_a_message_without_a_name_is_not_ones_own(pane: Any) -> None:
    _talk(pane, "bob")
    pane.messages[-1].meta.extra.pop("sender")
    for person in ("bob", ""):
        assert not pane.may_rewind(1, person)


def test_it_goes_by_the_chat_and_not_by_the_pane(pane: Any) -> None:
    assert pane.resume(OTHER)
    assert pane.may_rewind(1, "bob") and not pane.may_rewind(1, "alice")


@pytest.mark.parametrize(("person", "status"), [("alice", 200), ("bob", 403)])
def test_the_route_asks(app_client: Any, person: str, status: int) -> None:
    client, mgr = app_client
    ws = mgr.create(user_id="alice", name="x")
    session = make_session(ws_id=ws.id, user_id="alice")
    session.ui = ws.ui
    _talk(session, "alice", "bob")
    ws.session = session
    url = f"/v1/api/workstreams/{ws.id}/rewind"
    assert client.post(url, json={"turns": 2}, headers=_auth(person)).status_code == status
    assert len(session.messages) == (0 if status == 200 else 2)
    assert client.post(url, json={"turns": 1}, headers=_auth(person)).status_code == 200


@pytest.mark.parametrize(
    ("writer", "person", "status"),
    [("bob", "alice", 200), ("bob", "bob", 200), ("bob", "carol", 403), ("alice", "bob", 403)],
)
def test_sending_the_last_message_again(
    app_client: Any, writer: str, person: str, status: int
) -> None:
    client, mgr = app_client
    ws = mgr.create(user_id="alice", name="x")
    session = make_session(ws_id=ws.id, user_id="alice")
    session.ui, session.send = ws.ui, lambda *_a, **_k: None
    _talk(session, writer)
    ws.session = session
    got = client.post(f"/v1/api/workstreams/{ws.id}/retry", headers=_auth(person))
    assert got.status_code == status, got.text
    assert len(session.messages) == (0 if status == 200 else 1)
