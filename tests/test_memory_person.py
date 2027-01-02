"""Whose memories an agent works with, and who may change the general ones."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from pebble.core.memory import get_structured_memory_by_name as look_up
from pebble.core.memory import save_structured_memory
from pebble.core.storage import get_storage
from pebble.core.workstream import WorkstreamKind
from tests._session_helpers import make_session
from tests.test_memory_access import client as api  # noqa: F401 - a fixture

CHAT = "a1" * 16


@pytest.fixture
def chat(tmp_db: Any) -> Any:
    """A chat of alice in no project.  root may change general memories."""
    store = get_storage()
    store.create_role("keeper", "keeper", "keeper", "admin.memories", False)
    store.create_user("root", "root", "root", "x")
    store.assign_role("root", "keeper")
    store.register_workstream(CHAT, user_id="alice")
    for person in ("alice", "bob"):
        text = f"{person} likes {person}-tea"
        save_structured_memory("drink", text, scope="user", scope_id=person)
    save_structured_memory("rule", "water for everybody", scope="global")
    return _open()


def _open(**more: Any) -> Any:
    session = make_session(**{"ws_id": CHAT, "user_id": "alice", "node_id": "n1", **more})
    session.ui = MagicMock()
    session._title_generated = True
    return session


def _text(session: Any) -> str:
    return str(session.system_messages) + str(session._agent_system_messages)


def _turn(session: Any, person: str) -> None:
    session.bind_acting_user(person)
    session._text_for_this_person()


def _tool(session: Any, **args: Any) -> str:
    item = session._prepare_memory("c1", args)
    return item["error"] if "error" in item else session._exec_memory(item)[1]


@pytest.mark.parametrize(("person", "other"), [("alice", "bob"), ("bob", "alice")])
def test_the_tool_works_for_the_person_who_is_writing(chat: Any, person: str, other: str) -> None:
    _turn(chat, other)
    _turn(chat, person)
    for args in (
        {"action": "list"},
        {"action": "list", "scope": "user"},
        {"action": "search", "query": "likes"},
        {"action": "search", "query": "likes", "scope": "user"},
        {"action": "get", "name": "drink"},
        {"action": "get", "name": "drink", "scope": "user"},
    ):
        answer = _tool(chat, **args)
        assert f"{person}-tea" in answer and f"{other}-tea" not in answer, args
    assert "user" in _tool(chat, action="save", name="seat", content="window")
    assert look_up("seat", "user", person) and not look_up("seat", "user", other)
    assert chat._visible_memory_count() == 3  # drink, seat, rule
    audit = get_storage().list_audit_events(action="memory.save", limit=5)
    assert audit[0]["user_id"] == person
    assert "Deleted" in _tool(chat, action="delete", name="drink")
    assert look_up("drink", "user", other) and not look_up("drink", "user", person)


def test_a_call_keeps_the_person_it_was_made_for(chat: Any) -> None:
    _turn(chat, "bob")
    calls = [
        chat._prepare_memory("c1", args)
        for args in (
            {"action": "list"},
            {"action": "search", "query": "likes"},
            {"action": "save", "name": "seat", "content": "window"},
        )
    ]
    _turn(chat, "alice")
    assert "alice-tea" in _tool(chat, action="search", query="likes")  # the same words
    for item in calls[:2]:
        answer = chat._exec_memory(item)[1]
        assert "bob-tea" in answer and "alice-tea" not in answer
    chat._exec_memory(calls[2])
    assert look_up("seat", "user", "bob") and not look_up("seat", "user", "alice")


def test_the_system_text_goes_with_the_person(chat: Any) -> None:
    assert "alice-tea" in _text(chat)
    _turn(chat, "bob")
    assert "bob-tea" in _text(chat) and "alice-tea" not in _text(chat)
    bobs = chat.system_messages
    _turn(chat, "alice")
    assert "alice-tea" in _text(chat) and "bob-tea" not in _text(chat)
    _turn(chat, "bob")
    assert chat.system_messages is bobs  # the same bytes, for the prompt cache
    # What else changes the text leaves no old text behind.
    _turn(chat, "alice")
    chat.instructions = "Be short."
    chat._init_system_messages()
    _turn(chat, "bob")
    assert "Be short." in _text(chat) and "bob-tea" in _text(chat)


def test_sending_uses_the_text_of_the_sender(chat: Any, monkeypatch: Any) -> None:
    seen: list[str] = []

    def stop(*_: Any) -> None:
        seen.append(_text(chat))
        raise KeyError

    monkeypatch.setattr(chat, "_refresh_model_from_registry", stop)
    for person in ("bob", "alice"):
        with pytest.raises(KeyError):
            chat.send("hello", acting_user_id=person)
        assert f"{person}-tea" in seen[-1]
    chat._acting_user_id = "bob"  # bound before, as the routes do
    with pytest.raises(KeyError):
        chat.send("hello")
    assert "bob-tea" in seen[-1] and "alice-tea" not in seen[-1]


def test_a_turn_that_nobody_started(chat: Any) -> None:
    """After a restart a watch goes on for whoever wrote last; a schedule is the owner's."""
    store = get_storage()
    assert chat._memory_person() == "alice"
    for number in range(5):  # a word in every second memory would count for nothing
        save_structured_memory(f"other_{number}", "something else", scope="global")
    for person in ("alice", "bob"):
        store.save_message(CHAT, "user", "the drink one likes", meta=f'{{"sender": "{person}"}}')
        store.save_message(CHAT, "assistant", "hello")
    again = _open()
    assert again.resume(CHAT)
    assert again._memory_person() == "bob"
    assert "bob-tea" in _text(again) and "alice-tea" not in _text(again)
    _turn(again, "alice")
    assert "alice-tea" in _text(again) and "bob-tea" not in _text(again)
    store.register_workstream("b2" * 16, user_id="alice")
    copy = _open(ws_id="b2" * 16)
    assert copy.resume(CHAT, fork=True)
    assert "alice-tea" in _text(copy) and "bob-tea" not in _text(copy)
    again = _open()
    again.resume(CHAT)
    again.handle_command("/new")
    assert again._memory_person() == "alice"


def test_a_coordinator_keeps_its_own(chat: Any) -> None:
    coord = _open(ws_id="c3" * 16, kind=WorkstreamKind.COORDINATOR)
    _turn(coord, "bob")
    assert coord._visible_scopes() == [("coordinator", "alice")]
    assert coord._memory_person() == "alice"


def test_general_memories_need_the_right(chat: Any) -> None:
    _turn(chat, "bob")
    answer = _tool(chat, action="save", name="rule", content="beer", scope="global")
    assert "scope='user'" in answer
    for args in ({"scope": "global"}, {}):
        assert "administrator" in _tool(chat, action="delete", name="rule", **args)
    assert "not found" in _tool(chat, action="delete", name="nothing")
    assert look_up("rule")["content"] == "water for everybody"  # type: ignore[index]
    assert "water" in _tool(chat, action="get", name="rule")
    _turn(chat, "root")  # in alice's chat: it goes by who is writing
    assert "Updated" in _tool(chat, action="save", name="rule", content="tea", scope="global")
    [entry] = get_storage().list_audit_events(action="memory.update", limit=5)
    assert entry["user_id"] == "root"
    assert "Deleted" in _tool(chat, action="delete", name="rule")


def test_without_a_login_only_the_command_line_changes_general_ones(tmp_db: Any) -> None:
    args = {"action": "save", "name": "a", "content": "b"}
    assert "scope=global" in _tool(_open(user_id="", node_id=None), **args)
    assert "Error" in _tool(_open(user_id=""), **args)


def test_the_card_says_whose_chats(chat: Any, monkeypatch: Any) -> None:
    call = {
        "id": "c1",
        "function": {
            "name": "memory",
            "arguments": '{"action": "save", "name": "home", "content": "35.68124, 139.76712"}',
        },
    }
    monkeypatch.setattr(chat, "_known_positions", lambda: [(35.68124, 139.76712)])
    for person, words in (("alice", "all your chats"), ("bob", "the person who is writing")):
        _turn(chat, person)
        assert words in chat._safe_prepare_tool(call)["preview"]


def test_the_api_asks_for_the_right_too(api: Any, monkeypatch: Any) -> None:  # noqa: F811
    store = get_storage()
    bob = {"x-person": "bob"}
    general = {"name": "general", "content": "x", "scope": "global"}
    for person in ("bob", "gateway", ""):
        head = {"x-person": person}
        refused = api.post("/m", json=general, headers=head)
        assert refused.status_code == 403 and "scope 'user'" in refused.json()["error"]
        assert api.delete("/m/general?scope=global", headers=head).status_code == 403
    assert look_up("general")["content"] == "a word"  # type: ignore[index]
    # Without a scope it is one's own.
    assert api.post("/m", json={"name": "general", "content": "x"}, headers=bob).status_code == 201
    assert look_up("general", "user", "bob") and look_up("general")["content"] == "a word"  # type: ignore[index]
    assert api.delete("/m/general", headers=bob).status_code == 200
    assert look_up("general") and not look_up("general", "user", "bob")
    root = {"x-person": "root"}
    assert api.post("/m", json=general, headers=root).status_code == 200
    assert api.delete("/m/general?scope=global", headers=root).status_code == 200
    log = store.list_audit_events(limit=10)
    assert {(e["user_id"], e["action"]) for e in log} == {
        ("bob", "memory.save"),
        ("bob", "memory.delete"),
        ("root", "memory.update"),
        ("root", "memory.delete"),
    }
    assert "a word" not in str(log)
