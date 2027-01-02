"""Whose memories an agent works with, and who may change the general ones."""

from __future__ import annotations

import json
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


def _turn(session: Any, person: str, typed: bool = True) -> None:
    session.bind_acting_user(person)
    session.person_writing = person if typed else ""
    session._text_for_this_person()


def _wrote(*people: str) -> None:
    for person in people:
        meta = f'{{"sender": "{person}"}}'
        get_storage().save_message(CHAT, "user", "the drink one likes", meta=meta)
        get_storage().save_message(CHAT, "assistant", "hello")


def _many_memories() -> None:
    for number in range(5):  # a word in every second memory would count for nothing
        save_structured_memory(f"other_{number}", "something else", scope="global")


def _watch_fires(session: Any, monkeypatch: Any) -> None:
    """A turn nobody wrote, up to the call of the model."""
    monkeypatch.setattr(session, "_refresh_model_from_registry", lambda: 1 / 0)
    session.person_writing = ""
    with pytest.raises(ZeroDivisionError):
        session.send("", from_wake=True)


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


def test_an_automatic_turn_has_the_owners_if_the_chat_is_theirs_alone(
    chat: Any, monkeypatch: Any
) -> None:
    _many_memories()
    _wrote("alice")
    _turn(chat, "alice")
    again = _open()
    assert again.resume(CHAT)
    for session in (chat, again):
        _watch_fires(session, monkeypatch)
        assert session._memory_person() == "alice"
    assert "alice-tea" in _text(again)


@pytest.mark.parametrize("last", ["alice", "bob"])
@pytest.mark.parametrize("how", ["live", "restart", "compacted", "taken back", "copied"])
def test_an_automatic_turn_has_nobodys_if_somebody_else_wrote(
    chat: Any, monkeypatch: Any, how: str, last: str
) -> None:
    _many_memories()
    _wrote("alice" if last == "bob" else "bob", last)
    session = chat
    if how == "live":
        session.resume(CHAT)
        _turn(session, last)
        assert session._memory_person() == last
    elif how == "restart":
        session = _open()
        session.resume(CHAT)
    elif how == "compacted":
        session = _open()
        session.resume(CHAT)
        session.messages = []
        session._reset_shared_state()
    elif how == "taken back":
        session.resume(CHAT)
        assert session.rewind(2) and not get_storage().list_message_senders(CHAT)
        session = _open()
        _wrote("alice")
        session.resume(CHAT)
    else:
        get_storage().register_workstream("b2" * 16, user_id="alice")
        session = _open(ws_id="b2" * 16)
        session.resume(CHAT, fork=True)
    _watch_fires(session, monkeypatch)
    assert session._memory_person() == ""
    assert "alice-tea" not in _text(session) and "bob-tea" not in _text(session)
    answer = _tool(session, action="list")
    assert "water" in answer and "-tea" not in answer
    assert "Error" in _tool(session, action="list", scope="user")
    # What it notes stays in this chat.
    assert "scope=workstream" in _tool(session, action="save", name="a", content="b")
    audit = get_storage().list_audit_events(action="memory.save", limit=1)
    assert audit[0]["user_id"] == "alice"  # in whose name the chat runs
    # A person who writes has their own again.
    _turn(session, "alice")
    assert session._memory_person() == "alice"


@pytest.mark.parametrize("pane", ["alice", ""])
def test_looking_at_a_chat_leaves_no_mark_on_it(chat: Any, pane: str) -> None:
    """bob's chat, which only bob wrote in, held by alice's pane or a terminal without a login."""
    other = "b2" * 16
    get_storage().register_workstream(other, user_id="bob")
    get_storage().save_message(other, "user", "hi", meta='{"sender": "bob"}')
    get_storage().save_message(other, "assistant", "hello")
    session = _open(user_id=pane)
    for take_back in (False, True):
        assert session.resume(other)
        session._init_system_messages()
        assert session._memory_person() == ""
        if take_back:
            assert session.rewind(1)
        assert "others_wrote" not in get_storage().load_workstream_config(other)
    get_storage().save_message(other, "user", "hi", meta='{"sender": "bob"}')
    own = _open(ws_id=other, user_id="bob")
    assert own.resume(other) and own._memory_person() == "bob"


def test_no_mark_without_an_owner_or_an_answer(chat: Any, monkeypatch: Any) -> None:
    store = get_storage()
    store.register_workstream("b2" * 16)
    store.save_message("b2" * 16, "user", "hi", meta='{"sender": "bob"}')
    nobodys = _open(ws_id="b2" * 16, user_id="")
    nobodys._note_others()
    assert "others_wrote" not in store.load_workstream_config("b2" * 16)
    _wrote("bob")
    with monkeypatch.context() as down:
        down.setattr(store, "get_workstream", lambda _id: 1 / 0)
        chat._note_others()
    assert "others_wrote" not in store.load_workstream_config(CHAT)
    chat._note_others()
    assert store.load_workstream_config(CHAT)["others_wrote"] == "1"


def test_unsure_who_wrote_counts_as_shared(chat: Any, monkeypatch: Any) -> None:
    session = _open()
    monkeypatch.setattr(get_storage(), "list_message_senders", lambda _id: 1 / 0)
    session.resume(CHAT)
    session._reset_shared_state()
    assert session._memory_person() == ""


def test_the_next_chat_is_the_owners_again(chat: Any) -> None:
    _wrote("bob")
    session = _open()
    session.resume(CHAT)
    assert session._memory_person() == ""
    session.handle_command("/new")
    assert session._memory_person() == "alice"


def test_a_text_made_while_the_person_changed_is_nobodys(chat: Any, monkeypatch: Any) -> None:
    pick = chat._select_memory_candidates

    def and_bob_writes(context: Any) -> Any:
        chat.bind_acting_user("bob")
        return pick(context)

    with monkeypatch.context() as during:
        during.setattr(chat, "_select_memory_candidates", and_bob_writes)
        chat._init_system_messages()
    _turn(chat, "alice")
    assert "alice-tea" in _text(chat) and "bob-tea" not in _text(chat)


def test_a_coordinator_keeps_its_own(chat: Any) -> None:
    coord = _open(ws_id="c3" * 16, kind=WorkstreamKind.COORDINATOR)
    _turn(coord, "bob")
    assert coord._visible_scopes() == [("coordinator", "alice")]
    assert coord._memory_person() == "alice"


def test_general_memories_need_the_right(chat: Any) -> None:
    general = {"action": "save", "name": "rule", "content": "beer", "scope": "global"}
    for person, typed in (("bob", True), ("root", False)):  # root, but not in their own words
        _turn(chat, person, typed)
        assert "scope='user'" in _tool(chat, **general)
        for args in ({"scope": "global"}, {}):
            assert "administrator" in _tool(chat, action="delete", name="rule", **args)
        assert "not found" in _tool(chat, action="delete", name="nothing")
        assert "water" in _tool(chat, action="get", name="rule")
    assert look_up("rule")["content"] == "water for everybody"  # type: ignore[index]
    _turn(chat, "root")  # in alice's chat: it goes by who is writing
    assert "Updated" in _tool(chat, **general)
    [entry] = get_storage().list_audit_events(action="memory.update", limit=5)
    assert entry["user_id"] == "root"
    assert "Deleted" in _tool(chat, action="delete", name="rule")


def test_a_watch_changes_no_general_memory(chat: Any, monkeypatch: Any) -> None:
    _wrote("root")
    chat.resume(CHAT)
    _turn(chat, "root")
    _watch_fires(chat, monkeypatch)
    answer = _tool(chat, action="save", name="rule", content="beer", scope="global")
    assert "scope='workstream'" in answer
    assert "administrator" in _tool(chat, action="delete", name="rule", scope="global")


def _asks(item: dict[str, Any]) -> bool:
    flags = [item.get(k) for k in ("needs_approval", "human_only", "every_time")]
    assert flags in ([True] * 3, [False, None, None])
    return flags[0] is True


def test_a_general_memory_asks_its_person_each_time(chat: Any) -> None:
    from pebble.core import approval_mode

    _turn(chat, "root")
    save = {"action": "save", "name": "rule", "content": "one\ntwo"}
    item = chat._prepare_memory("c1", {**save, "scope": "global"})
    assert _asks(item) and item["approver"] == "root"
    assert "for everybody" in item["header"] and "everybody on this" in item["preview"]
    assert not approval_mode.may_run_in_auto(item) and not approval_mode.full_access_covers(item)
    chat.ui.auto_approve = True
    assert not chat._batch_auto_approved([item])
    assert chat._agent_call_asks(item) and not item["nobody_there"]  # from a sub-agent
    assert _asks(
        chat._prepare_memory("c1", {"action": "delete", "name": "rule", "scope": "global"})
    )
    # Without a scope: only if it is the general one that goes.
    remove = {"action": "delete", "name": "rule"}
    assert _asks(chat._prepare_memory("c1", remove))
    own = chat._prepare_memory("c1", save)
    assert not _asks(own)
    chat._exec_memory(own)
    item = chat._prepare_memory("c1", remove)
    assert not _asks(item)
    save_structured_memory("rule", "water", scope="global")
    chat._exec_memory(item)
    chat._exec_memory(item)  # its own is gone: the general one stays
    assert look_up("rule") and not look_up("rule", "user", "root")


def test_the_gate_asks_whatever_was_allowed_before(chat: Any, monkeypatch: Any) -> None:
    import threading

    from pebble.core.session_ui_base import SessionUIBase

    _turn(chat, "root")
    args = {"action": "save", "name": "rule", "content": "x", "scope": "global"}
    for allowed in ("auto_approve", "auto_approve_tools"):
        ui = SessionUIBase(ws_id=CHAT, user_id="alice")
        setattr(ui, allowed, True if allowed == "auto_approve" else {"memory"})
        asked: list[Any] = []
        monkeypatch.setattr(
            ui,
            "_enqueue",
            lambda e, asked=asked: asked.append(e) if "approv" in e["type"] else None,
        )
        answer: list[Any] = []
        item = chat._prepare_memory("c1", args)
        gate = threading.Thread(
            target=lambda ui=ui, item=item, answer=answer: answer.append(ui.approve_tools([item])),
            daemon=True,
        )
        gate.start()
        gate.join(0.5)
        assert gate.is_alive() and asked, allowed  # it waits for a person
        ui.resolve_approval(False, None)
        gate.join(5)
        assert answer and answer[0][0] is False


def test_the_terminal_asks_each_time_too(tmp_db: Any, monkeypatch: Any, capsys: Any) -> None:
    from pebble.cli import TerminalUI

    item = {"func_name": "memory", "header": "h", "needs_approval": True}
    ui = TerminalUI()
    monkeypatch.setattr("builtins.input", lambda *_: "n")
    for setting in ({"auto_approve": True}, {"auto_approve_tools": {"memory"}}):
        ui.auto_approve, ui.auto_approve_tools = False, set()
        vars(ui).update(setting)
        assert ui.approve_tools([dict(item)])[0]
        assert not ui.approve_tools([{**item, "every_time": True}])[0]
    ui.auto_approve_tools = set()
    monkeypatch.setattr(
        "pebble.core.policy.evaluate_tool_policies_batch", lambda *_: {"memory": "allow"}
    )
    assert ui.approve_tools([dict(item)])[0]
    assert not ui.approve_tools([{**item, "every_time": True}])[0]


def test_without_a_login_only_the_command_line_changes_general_ones(tmp_db: Any) -> None:
    args = {"action": "save", "name": "a", "content": "b"}
    item = _open(user_id="", node_id=None)._prepare_memory("c1", args)
    assert item["scope"] == "global" and _asks(item) and not item["approver"]
    assert "Error" in _tool(_open(user_id=""), **args, scope="global")
    assert "scope=workstream" in _tool(_open(user_id=""), **args)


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


@pytest.mark.parametrize(
    ("person", "scope"), [("root", "global"), ("root", "user"), ("bob", "user"), ("alice", "user")]
)
def test_with_a_position_in_it_the_writer_is_asked_too(
    chat: Any, monkeypatch: Any, person: str, scope: str
) -> None:
    monkeypatch.setattr(chat, "_known_positions", lambda: [(35.68124, 139.76712)])
    args = {"action": "save", "name": "a", "content": "35.68124, 139.76712", "scope": scope}
    call = {"id": "c1", "function": {"name": "memory", "arguments": json.dumps(args)}}
    _turn(chat, person)
    item = chat._safe_prepare_tool(call)
    assert item["carries_position"] and item["approver"] == person
    args = {"url": "https://example.org/?at=35.68124,139.76712", "question": "x"}
    call = {"id": "c1", "function": {"name": "web_fetch", "arguments": json.dumps(args)}}
    assert chat._safe_prepare_tool(call)["approver"] == "alice"  # whose position it is
    item = {"func_name": "web_fetch", "execute": print, "approver": "root"}
    assert chat._guard_position(item, call)["approver"] == "root"  # the tool knew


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


def test_through_the_api_a_chats_memories_are_its_owners(api: Any) -> None:  # noqa: F811
    from tests.test_memory_access import OPEN

    store = get_storage()
    owner = store.get_workstream(OPEN)["user_id"]  # type: ignore[index]
    note = {"name": "note", "content": "x", "scope": "workstream", "scope_id": OPEN}
    where = f"/m/note?scope=workstream&scope_id={OPEN}"
    for person, code in (("bob", 403), ("gateway", 403), (owner, 201), ("root", 200)):
        head = {"x-person": person}
        assert api.post("/m", json=note, headers=head).status_code == code, person
    assert api.delete(where, headers={"x-person": "bob"}).status_code == 403
    assert api.delete(where, headers={"x-person": owner}).status_code == 200
