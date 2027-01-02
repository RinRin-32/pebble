"""Who may copy or continue a chat: whoever may read it, and nobody else learns that it is there."""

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
from pebble.core.session_manager import SessionManager
from pebble.core.session_routes import SessionEndpointConfig, make_create_handler
from pebble.core.storage._registry import get_storage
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


@pytest.mark.parametrize("name", NAMES)
def test_the_delete_command_needs_it_too(node: Any, name: str) -> None:
    _, told, _ = _command(node, "bob", f"/delete {name}")
    assert len(get_storage().load_messages(CHAT)) == 2
    _, other, _ = _command(node, "bob", f"/delete {MISSING}")
    assert told == [other[0].replace(MISSING, name)]
    _command(node, "carol", f"/delete {name}")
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
    _, (told,), _ = _command(node, "bob", "/workstreams")
    assert "mine" in told and "coordinator" not in told
    assert CHAT not in told and "plans" not in told and f"{3:032x}" not in told
    assert _command(node, "carol", "/workstreams")[1][0].count("msgs") == 20
