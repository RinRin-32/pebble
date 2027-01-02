"""What the owner of a chat allowed beforehand counts only in their own turns."""

from __future__ import annotations

import json
import threading
import time
from typing import Any

import pytest

from pebble.core import full_access
from pebble.core.auth import CHANNEL_GATEWAY
from pebble.core.session_ui_base import SessionUIBase
from pebble.core.storage import get_storage
from pebble.core.workstream import WorkstreamKind
from tests.test_memory_person import CHAT, _open, _turn, _watch_fires, _wrote
from tests.test_memory_person import chat as _chat
from tests.test_server_authz import _auth
from tests.test_server_authz import app_client as _app_client

chat, app_client = _chat, _app_client  # fixtures; the chat is alice's

ALLOWED = ["blanket", "always", "full access"]


@pytest.fixture(autouse=True)
def _fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(SessionUIBase, "_APPROVAL_WAIT_TIMEOUT", 0.3)
    monkeypatch.setattr(SessionUIBase, "_FULL_ACCESS_POLL_SECONDS", 0.05)
    monkeypatch.setattr("pebble.core.access.can_grant_full_access", lambda *a, **k: True)


def _allow(how: str, ws_id: str = CHAT) -> SessionUIBase:
    ui = SessionUIBase(ws_id=ws_id, user_id="alice")
    if how == "blanket":
        ui.auto_approve = True
    elif how == "always":
        ui.auto_approve_tools = {"bash"}
    else:
        config = {full_access.KEY_ARMED: "1", full_access.KEY_BY: "alice"}
        get_storage().save_workstream_config(ws_id, config)
    return ui


def _call(session: Any) -> dict[str, Any]:
    call = {"id": "c1", "function": {"name": "bash", "arguments": '{"command": "touch x"}'}}
    item: dict[str, Any] = session._prepare_guarded(call)
    assert item["needs_approval"]
    return item


def _asks(session: Any, ui: SessionUIBase) -> bool:
    """Whether a command waits for a person; the judge has to know it too."""
    session.ui = ui
    item = _call(session)
    if not ui.auto_approve_tools:
        assert session._batch_auto_approved([item]) is not bool(item.get("others_turn"))
    return not ui.approve_tools([item])[0]


@pytest.mark.parametrize("how", ALLOWED)
def test_it_counts_for_the_owner_alone(chat: Any, how: str) -> None:
    ui = _allow(how)
    assert not _asks(chat, ui)  # before anybody wrote, as on a schedule
    for person, asks in (("alice", False), ("bob", True), ("alice", False)):
        _turn(chat, person)
        assert _asks(chat, ui) is asks, person


@pytest.mark.parametrize("how", ALLOWED)
@pytest.mark.parametrize("others", [False, True])
def test_an_automatic_turn(chat: Any, monkeypatch: Any, how: str, others: bool) -> None:
    _wrote("alice", *(["bob"] if others else []), "alice")
    session = _open()
    _turn(session, "alice")
    _watch_fires(session, monkeypatch)
    assert _asks(session, _allow(how)) is others


def test_an_automatic_turn_after_their_messages_are_gone(chat: Any, monkeypatch: Any) -> None:
    get_storage().save_workstream_config(CHAT, {"others_wrote": "1"})  # as rewind keeps it
    session = _open()
    _turn(session, "alice")
    assert not _asks(session, _allow("blanket"))
    _watch_fires(session, monkeypatch)
    assert _asks(session, _allow("blanket"))


@pytest.mark.parametrize("others", [False, True])
def test_a_chat_reopened_for_a_watch(chat: Any, monkeypatch: Any, others: bool) -> None:
    _wrote("alice", *(["bob"] if others else []))
    shell = _open(ws_id="b2" * 16, user_id="")
    assert shell.resume(CHAT)
    _watch_fires(shell, monkeypatch)
    assert _asks(shell, _allow("blanket")) is others


def test_unsure_who_wrote_asks(chat: Any, monkeypatch: Any) -> None:
    def down(*_a: Any) -> Any:
        raise OSError

    ui, chat = _allow("blanket"), _open()
    with monkeypatch.context() as broken:
        broken.setattr(type(get_storage()), "list_message_senders", down)
        chat._reset_shared_state()
        assert _asks(chat, ui)
    assert not _asks(chat, ui)
    shell = _open(user_id="")
    monkeypatch.setattr(type(get_storage()), "get_workstream", down)
    assert _asks(shell, ui)


@pytest.mark.parametrize(("passed_on_for", "asks"), [("alice", False), ("bob", True), ("", True)])
def test_a_service_writes_for_somebody(chat: Any, passed_on_for: str, asks: bool) -> None:
    _turn(chat, CHANNEL_GATEWAY, typed=False)
    chat.memory_user = passed_on_for
    assert _asks(chat, _allow("always")) is asks


@pytest.mark.parametrize("writer", ["", "bob"])
def test_the_bots_own_chat_keeps_the_bots_list(tmp_db: Any, writer: str) -> None:
    get_storage().register_workstream(CHAT, user_id=CHANNEL_GATEWAY)
    session = _open(user_id=CHANNEL_GATEWAY)
    _turn(session, CHANNEL_GATEWAY, typed=False)
    session.memory_user = writer
    assert not _asks(session, _allow("always"))
    _turn(session, "bob")  # in pebble itself
    assert _asks(session, _allow("always"))


def test_somebody_elses_message_sent_again(chat: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(chat, "_persist_truncation", lambda _n: None)
    for writer, asks in (("alice", False), ("bob", True)):
        _turn(chat, writer)
        chat._append_user_turn("do it", ())
        _turn(chat, "alice")
        assert chat.retry() == "do it"
        assert _asks(chat, _allow("always")) is asks, writer


def test_a_server_that_never_asks(chat: Any) -> None:
    _turn(chat, "bob")
    ui = _allow("blanket")
    ui.never_asks = True
    chat.ui = ui
    item = _call(chat)
    assert chat._batch_auto_approved([item])
    assert ui.approve_tools([item])[0]


def test_switching_full_access_on_answers_no_card_of_others(chat: Any) -> None:
    for person, cleared in (("bob", False), ("alice", True)):
        get_storage().save_workstream_config(CHAT, {full_access.KEY_ARMED: "0"})
        ui = SessionUIBase(ws_id=CHAT, user_id="alice")
        _turn(chat, person)
        item, answer = _call(chat), []
        gate = threading.Thread(
            target=lambda ui=ui, item=item, answer=answer: answer.append(ui.approve_tools([item]))
        )
        gate.start()
        while not ui._approval_cycles and gate.is_alive():
            pass
        _allow("full access")
        gate.join(5)
        assert answer[0][0] is cleared, person


def test_without_users_nothing_changes(tmp_db: Any) -> None:
    session = _open(user_id="", node_id="")
    assert not _asks(session, _allow("blanket"))


def _click_always(client: Any, ws: Any, session: Any, clicker: str) -> None:
    """Answer one card of the turn with "Always"."""
    session.ui = ws.ui
    item = _call(session)
    gate = threading.Thread(target=ws.ui.approve_tools, args=([item],))
    gate.start()
    while not ws.ui._approval_cycles and gate.is_alive():
        pass
    got = client.post(
        f"/v1/api/workstreams/{ws.id}/approve",
        json={"approved": True, "always": True, "call_id": "c1"},
        headers=_auth(clicker, permissions=frozenset({"tools.approve"})),
    )
    assert got.status_code == 200, got.text
    gate.join(5)


@pytest.mark.parametrize("card_of", ["alice", "bob"])
@pytest.mark.parametrize("clicker", ["alice", "bob"])
def test_always_counts_for_the_turns_of_who_clicked_it(
    app_client: Any, monkeypatch: Any, clicker: str, card_of: str
) -> None:
    client, mgr = app_client
    ws = mgr.create(user_id="alice", name="x")
    ws.ui, ws.session = SessionUIBase(ws_id=ws.id, user_id="alice"), _open(ws_id=ws.id)
    monkeypatch.setattr(SessionUIBase, "_APPROVAL_WAIT_TIMEOUT", 5)
    _turn(ws.session, card_of)
    _click_always(client, ws, ws.session, clicker)
    monkeypatch.setattr(SessionUIBase, "_APPROVAL_WAIT_TIMEOUT", 0.3)
    for person in ("alice", "bob", "carol"):
        _turn(ws.session, person)
        assert _call_waits(ws) is not (person == clicker), person
    _turn(ws.session, "bob")
    ws.session.memory_user = ""  # a second person has joined in
    assert _call_waits(ws)
    _watch_fires(ws.session, monkeypatch)  # the owner's, as nothing of the others is stored
    assert _call_waits(ws) is (clicker == "bob")


def _call_waits(ws: Any) -> bool:
    item = _call(ws.session)
    yes = ws.ui.approve_tools([item])[0]
    assert not yes or item["auto_approve_reason"] == "always"
    return not yes


def test_always_of_others_is_not_for_automatic_turns(chat: Any, monkeypatch: Any) -> None:
    """Somebody who only clicked and never wrote."""
    ui = SessionUIBase(ws_id=CHAT, user_id="alice")
    ui.always_by = {"bob": {"bash"}, "": {"bash"}}
    _turn(chat, "alice")
    _watch_fires(chat, monkeypatch)
    assert not ui.approve_tools([_call(chat)])[0]
    _turn(chat, CHANNEL_GATEWAY, typed=False)
    chat.memory_user = ""
    ui.always_by = {"bob": {"bash"}}
    assert not ui.approve_tools([_call(chat)])[0]


def test_whose_pane_it_is(chat: Any, monkeypatch: Any) -> None:
    for session in (chat, _open(user_id="")):  # the second as reopened for a watch
        assert session.owns_pane("alice") and not session.owns_pane("bob")
        assert not session.owns_pane("")
    shell = _open(user_id="")
    monkeypatch.setattr(type(get_storage()), "get_workstream", lambda *_a: 1 / 0)
    assert not shell.owns_pane("alice") and not shell.owns_pane("")


@pytest.mark.parametrize("how", ALLOWED)
def test_through_a_coordinator_to_its_child(app_client: Any, monkeypatch: Any, how: str) -> None:
    """Trust sends the owner's words on without asking, and the child takes them for theirs."""
    client, mgr = app_client
    child = mgr.create(user_id="alice", name="child")
    child.ui, child.session = _allow(how, child.id), _open(ws_id=child.id)
    child.session.ui = child.ui
    ran: list[bool] = []

    def send(_message: str, **_more: Any) -> None:
        ran.append(child.ui.approve_tools([_call(child.session)])[0])

    child.session.send = send

    class Client:
        def _is_own_subtree(self, ws_id: str) -> bool:
            return ws_id == child.id

        def emit_audit(self, *_a: Any) -> None:
            pass

        def send(self, ws_id: str, message: str) -> dict[str, Any]:
            url, count = f"/v1/api/workstreams/{ws_id}/send", len(ran)
            got = client.post(url, json={"message": message}, headers=_auth("alice"))
            assert got.status_code == 200, got.text
            until = time.monotonic() + 5
            while len(ran) == count and time.monotonic() < until:
                time.sleep(0.01)
            return {"status": "ok"}

    coordinator = _open(ws_id="c0" * 16, kind=WorkstreamKind.COORDINATOR, coord_client=Client())
    coordinator.ui = SessionUIBase(ws_id="c0" * 16, user_id="alice")
    coordinator.set_trust_send(True)
    args = json.dumps({"ws_id": child.id, "message": "go on"})
    call = {"id": "c9", "function": {"name": "send_to_workstream", "arguments": args}}
    for person, ran_then in (("alice", [True]), ("bob", [True]), ("alice", [True, True])):
        _turn(coordinator, person)
        item = coordinator._prepare_guarded(call)
        if coordinator.ui.approve_tools([item])[0]:
            item["execute"](item)
        assert ran == ran_then, person
