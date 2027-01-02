"""Copying, going on with, finding and deleting a chat: the same rule as for opening it."""

from __future__ import annotations

import queue
import threading
from typing import Any
from unittest.mock import MagicMock

import pytest
import sqlalchemy as sa
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.routing import Route
from starlette.testclient import TestClient

from pebble.core.adapters.interactive_adapter import InteractiveAdapter
from pebble.core.auth import AuthResult
from pebble.core.memory import set_workstream_alias
from pebble.core.session_manager import SessionManager
from pebble.core.session_routes import SessionEndpointConfig, make_create_handler
from pebble.core.storage._registry import get_storage
from pebble.core.trajectory import turns_from_dicts
from pebble.server import (
    WebUI,
    _interactive_create_build_kwargs,
    _interactive_create_post_install,
    _interactive_create_validate_request,
    _interactive_manager_lookup,
    _interactive_tenant_check,
    _resume_kwargs,
    command,
)
from tests._session_helpers import make_session

CHAT = "a1" * 16
MISSING = "b2" * 16
SECRET = "the surprise is on Friday"
NAMES = [CHAT, "plans", CHAT[:12]]  # its id, its alias, the start of its id


class _Auth(BaseHTTPMiddleware):
    async def dispatch(self, request: Any, call_next: Any) -> Any:
        person = request.headers.get("x-person", "")
        service = person == "gateway"
        request.state.auth_result = AuthResult(
            user_id=person,
            scopes=frozenset({"approve", "service"} if service else {"approve"}),
            token_source="config",
            permissions=frozenset({"read", "write", "approve"}),
        )
        return await call_next(request)


@pytest.fixture
def node(tmp_db: Any) -> Any:
    """A node with a chat of alice in a private project, of which carol is a member."""
    store = get_storage()
    store.create_project("p1", "Party", "alice")
    store.add_project_member("p1", "carol")
    store.register_workstream(CHAT, user_id="alice", alias="plans", project_id="p1")
    store.save_message(CHAT, "user", SECRET)
    store.save_message(CHAT, "assistant", "I keep it to myself")

    gq: queue.Queue[dict[str, Any]] = queue.Queue()
    WebUI._global_queue = gq

    def session(ui: Any, model_alias: Any = None, ws_id: Any = None, **kw: Any) -> Any:
        return make_session(ui=ui, ws_id=ws_id, persona_snapshot=kw.get("persona_snapshot"))

    adapter = InteractiveAdapter(
        global_queue=gq,
        ui_factory=lambda ws: WebUI(ws_id=ws.id, user_id=ws.user_id, kind=ws.kind),
        session_factory=session,
    )
    mgr = SessionManager(adapter, storage=store, max_active=40, event_emitter=adapter)
    create = make_create_handler(
        SessionEndpointConfig(
            permission_gate=None,
            manager_lookup=_interactive_manager_lookup,
            tenant_check=_interactive_tenant_check,
            not_found_label="Workstream not found",
            audit_action_prefix="workstream",
            create_supports_attachments=True,
            create_supports_user_id_override=True,
            create_validate_request=_interactive_create_validate_request,
            create_build_kwargs=_interactive_create_build_kwargs,
            create_post_install=_interactive_create_post_install,
        )
    )
    app = Starlette(
        routes=[
            Route("/new", create, methods=["POST"]),
            Route("/command", command, methods=["POST"]),
        ],
        middleware=[Middleware(_Auth)],
    )
    app.state.workstreams = mgr
    app.state.skip_permissions = False
    app.state.global_queue = gq
    app.state.global_listeners = []
    app.state.global_listeners_lock = threading.Lock()
    yield TestClient(app), mgr
    for ws in mgr.list_all():
        mgr.close(ws.id)
    WebUI._global_queue = None


def _fork(node: Any, person: str, name: str, **more: Any) -> tuple[Any, dict[str, Any], str]:
    """The answer, without what is new each time, and what the new chat then holds."""
    client, mgr = node
    got = client.post("/new", json={"resume_ws": name, **more}, headers={"x-person": person})
    data = got.json()
    if got.status_code != 200:
        assert SECRET not in got.text
        return got.status_code, data, ""
    ws_id = data.pop("ws_id", "")
    data.pop("name", None)
    held = str(mgr.get(ws_id).session.messages) + str(get_storage().load_messages(ws_id))
    return got.status_code, data, held


@pytest.mark.parametrize("name", NAMES)
def test_a_fork_needs_the_right_to_read(node: Any, name: str) -> None:
    status, answer, held = _fork(node, "bob", name)
    assert SECRET not in held
    assert (status, answer) == _fork(node, "bob", MISSING)[:2]
    for person in ("alice", "carol"):
        _, answer, held = _fork(node, person, name)
        assert SECRET in held and answer["resumed"]


def test_a_service_reads_for_the_person_it_names(node: Any) -> None:
    store = get_storage()
    missing = _fork(node, "gateway", MISSING, acting_user_id="bob")[:2]
    status, answer, held = _fork(node, "gateway", "plans", acting_user_id="bob")
    assert SECRET not in held and (status, answer) == missing
    assert SECRET in _fork(node, "gateway", "plans", acting_user_id="carol")[2]
    # A chat in Discord belongs to the gateway, which goes on with it for whoever writes there.
    store.register_workstream(MISSING, user_id="gateway")
    store.save_message(MISSING, "user", "hello")
    assert "hello" in _fork(node, "gateway", MISSING, acting_user_id="bob")[2]


def test_nothing_else_tells_that_the_chat_is_there(node: Any) -> None:
    get_storage().save_workstream_config(CHAT, {"persona": "scribe"})  # broken: a 400 for a reader
    client, _ = node
    alice = client.post("/new", json={"resume_ws": "plans"}, headers={"x-person": "alice"})
    assert alice.status_code == 400
    missing = _fork(node, "bob", MISSING)[:2]
    assert _fork(node, "bob", "plans")[:2] == missing
    # Nor can the checked id be sent along.
    _, _, held = _fork(node, "bob", "", _resume_target=CHAT)
    assert SECRET not in held
    assert SECRET not in _fork(node, "bob", MISSING, _resume_target=CHAT)[2]


def test_no_answer_from_the_database_counts_as_no(node: Any, monkeypatch: Any) -> None:
    def down(*_a: Any) -> Any:
        raise RuntimeError("down")

    monkeypatch.setattr(get_storage(), "get_project", down)
    assert SECRET not in _fork(node, "bob", "plans")[2]


def test_a_chat_outside_a_private_project_is_forked_as_before(node: Any) -> None:
    store = get_storage()
    store.create_project("p2", "Open", "alice", visibility="public")
    for ws_id, project in (("c3" * 16, None), ("d4" * 16, "p2")):
        store.register_workstream(ws_id, user_id="alice", project_id=project)
        store.save_message(ws_id, "user", "hello")
        assert "hello" in _fork(node, "bob", ws_id)[2]


def test_a_copy_stays_in_the_project(node: Any) -> None:
    client, _ = node
    store = get_storage()
    store.create_project("p2", "Open", "carol", visibility="public")

    def project(name: str, **more: Any) -> Any:
        got = client.post("/new", json={"resume_ws": name, **more}, headers={"x-person": "carol"})
        return store.get_workstream(got.json()["ws_id"])["project_id"]

    assert project("plans") == "p1"
    assert project("plans", project_id="p2") == "p1"
    store.register_workstream("c3" * 16, user_id="alice")
    store.save_message("c3" * 16, "user", "hello")
    assert project("c3" * 16) is None and project("c3" * 16, project_id="p1") == "p1"


def test_no_copy_where_the_person_may_not_create_chats(node: Any) -> None:
    """Carol made the chat and can open it, but is no member any more."""
    store = get_storage()
    store.register_workstream("c3" * 16, user_id="carol", project_id="p1")
    store.save_message("c3" * 16, "user", "hello")
    store.remove_project_member("p1", "carol")
    status, answer, _ = _fork(node, "carol", "c3" * 16)
    assert status == 403 and "may not create chats" in answer["error"]
    store.register_workstream("d4" * 16, user_id="alice", project_id="gone")
    store.save_message("d4" * 16, "user", "hello")
    assert "hello" in _fork(node, "carol", "d4" * 16)[2]


@pytest.mark.parametrize("more", [{"kind": "coordinator"}, {"state": "deleted"}])
def test_what_cannot_be_opened_here_is_not_copied(node: Any, more: dict[str, Any]) -> None:
    store = get_storage()
    store.register_workstream("c3" * 16, user_id="alice", **more)
    store.save_message("c3" * 16, "user", "hello")
    assert _fork(node, "bob", "c3" * 16)[:2] == _fork(node, "bob", MISSING)[:2]


@pytest.mark.parametrize("person", ["bob", "alice"])
def test_a_new_chat_does_not_take_the_id_of_another(node: Any, person: str) -> None:
    client, mgr = node
    got = client.post("/new", json={"ws_id": CHAT}, headers={"x-person": person})
    assert got.status_code == 409 and mgr.get(CHAT) is None
    got = client.post("/new", json={"ws_id": MISSING}, headers={"x-person": person})
    assert got.status_code == 200 and mgr.get(MISSING) is not None


def test_a_shell_for_a_chat_is_in_its_project(node: Any, monkeypatch: Any) -> None:
    """For a watch, and for a node that starts with a chat."""
    assert _resume_kwargs(CHAT)["project_id"] == "p1"
    assert _resume_kwargs(MISSING)["project_id"] is None
    down = MagicMock(side_effect=RuntimeError("down"))
    monkeypatch.setattr(get_storage(), "get_workstream", down)
    with pytest.raises(RuntimeError):
        _resume_kwargs(CHAT)


def _command(node: Any, person: str, line: str, **new: Any) -> tuple[Any, list[str], Any]:
    client, mgr = node
    data = client.post("/new", json=new, headers={"x-person": person}).json()
    ws = mgr.get(data["ws_id"])
    told: list[str] = []
    ws.ui.on_info = told.append
    got = client.post(
        "/command",
        json={"ws_id": ws.id, "command": line},
        headers={"x-person": person},
    )
    return got.status_code, told, ws.session


@pytest.mark.parametrize("name", NAMES)
def test_the_resume_command_needs_it_too(node: Any, name: str) -> None:
    status, told, session = _command(node, "bob", f"/resume {name}")
    assert session.ws_id != CHAT and SECRET not in str(session.messages)
    _, other, _ = _command(node, "bob", f"/resume {MISSING}")
    assert status == 200 and told == [other[0].replace(MISSING, name)]
    for person in ("alice", "carol"):
        _, _, session = _command(node, person, f"/resume {name}", project_id="p1")
        assert session.ws_id == CHAT and SECRET in str(session.messages)


def test_a_private_chat_does_not_go_on_in_an_open_one(node: Any) -> None:
    """Others can open the chat in which the command was given."""
    _, told, session = _command(node, "alice", "/resume plans")
    assert session.ws_id != CHAT and "in a private project" in told[0]
    store = get_storage()
    store.create_project("p2", "Open", "alice", visibility="public")
    for ws_id, project in (("c3" * 16, None), ("d4" * 16, "p2")):
        store.register_workstream(ws_id, user_id="alice", project_id=project)
        store.save_message(ws_id, "user", "hello")
        assert _command(node, "bob", f"/resume {ws_id}")[2].ws_id == ws_id


def _asked(node: Any, person: str, line: str, pane: str = "") -> str:
    """The answer, which is for this person alone: no event may have it."""
    client, mgr = node
    head = {"x-person": person}
    pane = pane or client.post("/new", json={}, headers=head).json()["ws_id"]
    events = mgr.get(pane).ui.on_info = MagicMock()
    got = client.post("/command", json={"ws_id": pane, "command": line}, headers=head)
    assert got.status_code == 200
    events.assert_not_called()
    return str(got.json()["info"])


@pytest.mark.parametrize("line", ["/history", "/history surprise"])
def test_the_history_is_that_of_the_person_who_asks(node: Any, line: str) -> None:
    client, mgr = node
    made = client.post("/new", json={}, headers={"x-person": "alice"}).json()["ws_id"]
    mgr.get(made).session.bind_acting_user("alice")
    for person in ("alice", "carol"):
        assert SECRET in _asked(node, person, line, made)
    for person in ("bob", "gateway", ""):
        assert SECRET not in _asked(node, person, line, made)
    assert mgr.get(made).session._history_scope_user_id() == "alice"  # as before, for the next turn


def test_a_second_look_at_the_database_is_not_needed(node: Any, monkeypatch: Any) -> None:
    """If it failed, the chat would count as one without a project."""
    store = get_storage()
    look = store.get_workstream
    seen: list[str] = []

    def once(ws_id: str) -> Any:
        if ws_id == CHAT:
            seen.append(ws_id)
            if len(seen) > 1:
                raise RuntimeError("down")
        return look(ws_id)

    client, _ = node
    monkeypatch.setattr(store, "get_workstream", once)
    got = client.post("/new", json={"resume_ws": "plans"}, headers={"x-person": "carol"})
    assert look(got.json()["ws_id"])["project_id"] == "p1"
    seen.clear()
    assert _command(node, "alice", "/resume plans")[2].ws_id != CHAT


def test_an_id_is_never_the_name_of_another_chat(node: Any) -> None:
    store = get_storage()
    store.register_workstream("c3" * 16, user_id="bob")
    store.save_message("c3" * 16, "user", "not yours")
    for name in (CHAT, CHAT.upper(), f" {CHAT} "):
        assert not set_workstream_alias("c3" * 16, name)
    assert set_workstream_alias("c3" * 16, "mine")
    store.set_workstream_alias("c3" * 16, CHAT)  # from before
    assert SECRET in _fork(node, "alice", CHAT)[2]


@pytest.mark.parametrize("name", NAMES)
def test_the_delete_command_needs_it_too(node: Any, name: str) -> None:
    _, told, _ = _command(node, "bob", f"/delete {name}")
    assert len(get_storage().load_messages(CHAT)) == 2
    _, other, _ = _command(node, "bob", f"/delete {MISSING}")
    assert told == [other[0].replace(MISSING, name)]
    # A member may read it, but only its owner deletes it.
    _command(node, "carol", f"/delete {name}")
    assert len(get_storage().load_messages(CHAT)) == 2
    _command(node, "alice", f"/delete {name}")
    assert get_storage().get_workstream(CHAT) is None


def test_the_list_has_only_what_the_person_may_read(node: Any) -> None:
    store = get_storage()
    for i in range(60):  # newer, and more than one page
        store.register_workstream(f"{i:032x}", user_id="alice", project_id="p1")
        store.save_message(f"{i:032x}", "user", "hello")
    store.register_workstream("c3" * 16, user_id="alice", alias="coordinator", kind="coordinator")
    store.save_message("c3" * 16, "user", "hello")
    store.register_workstream("d4" * 16, user_id="bob", alias="mine")
    store.save_message("d4" * 16, "user", "hello")
    with store._conn() as conn:
        conn.execute(sa.text("UPDATE workstreams SET updated = '2001' WHERE alias = 'mine'"))
        conn.commit()
    told = _asked(node, "bob", "/workstreams")
    assert "mine" in told and "coordinator" not in told
    assert CHAT not in told and "plans" not in told and f"{3:032x}" not in told
    assert _asked(node, "carol", "/workstreams").count("msgs") == 20


def test_the_new_command_keeps_project_and_owner(node: Any) -> None:
    store = get_storage()
    _, _, session = _command(node, "alice", "/new", project_id="p1")
    row = store.get_workstream(session.ws_id)
    assert (row["project_id"], row["user_id"]) == ("p1", "alice") and session.ws_id != CHAT
    store.save_message(session.ws_id, "user", SECRET)
    assert SECRET not in _fork(node, "bob", session.ws_id)[2]
    _, _, session = _command(node, "bob", "/new")
    row = store.get_workstream(session.ws_id)
    assert (row["project_id"], row["user_id"]) == (None, "bob")


def test_the_new_command_after_resume_stays_in_the_pane(node: Any) -> None:
    client, mgr = node
    store = get_storage()
    store.register_workstream("c3" * 16, user_id="bob")
    store.create_project("p2", "Open", "bob", visibility="public")
    store.register_workstream("d4" * 16, user_id="bob", project_id="p2")
    for chat in ("c3", "d4"):
        store.save_message(chat * 16, "user", "hello")
    for pane, chat, want in (("p1", "c3", "p1"), ("p1", "d4", "p1"), ("", "d4", "p2")):
        _, _, session = _command(node, "alice", f"/resume {chat * 16}", project_id=pane)
        assert session.ws_id == chat * 16
        made = next(ws.id for ws in mgr.list_all() if ws.session is session)
        body = {"ws_id": made, "command": "/new"}
        client.post("/command", json=body, headers={"x-person": "alice"})
        row = store.get_workstream(session.ws_id)
        assert (row["project_id"], row["user_id"]) == (want, "alice")
        assert session.ws_id not in (made, chat * 16)


def test_the_next_chat_is_not_that_of_somebody_who_was_removed(node: Any) -> None:
    client, mgr = node
    for member in (True, False):
        head = {"x-person": "carol"}
        made = client.post("/new", json={"project_id": "p1"}, headers=head).json()["ws_id"]
        if not member:
            get_storage().remove_project_member("p1", "carol")
        body = {"ws_id": made, "command": "/new"}
        client.post("/command", json=body, headers={"x-person": "alice"})
        new = mgr.get(made).session.ws_id
        row = get_storage().get_workstream(new)
        assert new != made and row["project_id"] == "p1"
        assert row["user_id"] == ("carol" if member else "alice")


def _in_carols_chat(node: Any, line: str) -> tuple[list[str], list[str], bool]:
    """What she is told, the errors, and whether the chat is still the same with its messages."""
    client, mgr = node
    head = {"x-person": "carol"}
    made = client.post("/new", json={"project_id": "p1"}, headers=head).json()["ws_id"]
    get_storage().remove_project_member("p1", "carol")
    ws, told, errors = mgr.get(made), [], []
    ws.ui.on_info, ws.ui.on_error = told.append, errors.append
    ws.session.messages = turns_from_dicts([{"role": "user", "content": "hello"}])
    got = client.post("/command", json={"ws_id": made, "command": line}, headers=head)
    assert got.status_code == 200
    return told, errors, ws.session.ws_id == made and "hello" in str(ws.session.messages)


def test_no_new_chat_where_the_person_may_not_create_one(node: Any) -> None:
    told, _, same = _in_carols_chat(node, "/new")
    assert same and "may not create chats" in told[0]


def test_no_new_chat_if_the_project_cannot_be_looked_up(node: Any, monkeypatch: Any) -> None:
    store = get_storage()
    look = store.get_workstream
    session = make_session(ws_id=CHAT, user_id="alice")
    session.ui = MagicMock()
    monkeypatch.setattr(store, "get_workstream", MagicMock(side_effect=RuntimeError("down")))
    session.handle_command("/new")
    assert session.ws_id == CHAT and "No new chat" in session.ui.on_error.call_args.args[0]
    monkeypatch.setattr(store, "get_workstream", look)
    store.delete_project("p1")  # a deleted project is no project
    session.handle_command("/new")
    assert look(session.ws_id)["project_id"] is None and session.ws_id != CHAT
