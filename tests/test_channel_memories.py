"""Discord and Slack: whose memories the agent works with."""

from __future__ import annotations

import asyncio
import re
import threading
from collections import OrderedDict
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from pebble.channels._routing import ChannelRouter
from pebble.core.auth import CHANNEL_GATEWAY, AuthResult
from pebble.core.memory import get_structured_memory_by_name as look_up
from pebble.core.memory import save_structured_memory
from pebble.core.session_routes import _make_dispatch_attempt
from pebble.core.storage import get_storage
from pebble.core.web_helpers import writes_for
from pebble.core.workstream import Workstream
from tests.test_computer_tool import _config
from tests.test_memory_access import client as api  # noqa: F401 - a fixture
from tests.test_memory_person import CHAT, _open, _text, _tool


@pytest.fixture
def chat(tmp_db: Any) -> Any:
    """A chat the bot made.  Something is still stored under the name of the bot."""
    get_storage().register_workstream(CHAT, user_id=CHANNEL_GATEWAY)
    for person in ("alice", "bob", CHANNEL_GATEWAY):
        text = f"{person} likes {person}-tea"
        save_structured_memory("drink", text, scope="user", scope_id=person)
    return _open(user_id=CHANNEL_GATEWAY)


def _turn(session: Any, writer: str | None) -> None:
    session.bind_acting_user(CHANNEL_GATEWAY)
    session.memory_user = writer
    session._text_for_this_person()


@pytest.mark.parametrize("writer", ["alice", "bob"])
def test_a_linked_person_has_their_own(chat: Any, writer: str) -> None:
    for person in ("alice", "bob", writer):
        _turn(chat, person)
    for answer in (_text(chat), _tool(chat, action="list")):
        assert set(re.findall(r"[\w-]+-tea", answer)) == {f"{writer}-tea"}
    _tool(chat, action="save", name="seat", content="window")
    assert look_up("seat", "user", writer) and not look_up("seat", "user", CHANNEL_GATEWAY)


def test_others_have_nobodys(chat: Any) -> None:
    assert "-tea" not in _text(chat)  # before the first message, or in a watch
    _turn(chat, "alice")
    _turn(chat, "")
    assert "-tea" not in _text(chat) + _tool(chat, action="list")
    assert "Error" in _tool(chat, action="list", scope="user")
    assert "scope=workstream" in _tool(chat, action="save", name="seat", content="window")
    assert not look_up("seat", "user", CHANNEL_GATEWAY)
    assert look_up("drink", "user", CHANNEL_GATEWAY)  # it stays, but nobody is told it


def _request(scopes: set[str]) -> Any:
    auth = AuthResult(
        user_id="x", scopes=frozenset(scopes), token_source="test", permissions=frozenset()
    )
    return SimpleNamespace(state=SimpleNamespace(auth_result=auth))


def test_only_a_service_says_for_whom_it_writes() -> None:
    service, person = _request({"write", "service"}), _request({"write"})
    assert writes_for(service, {"writer": " alice "}) == "alice"
    for body in ({}, {"writer": None}, {"writer": ["alice"]}, None):
        assert writes_for(service, body) == ""
    assert writes_for(person, {"writer": "alice"}) is None


@pytest.mark.parametrize(("second", "left"), [("alice", "alice"), ("bob", ""), ("", "")])
def test_a_second_person_in_a_running_turn(chat: Any, second: str, left: str) -> None:
    ws = Workstream(id=CHAT, name="x", user_id=CHANNEL_GATEWAY, ui=chat.ui, session=chat)
    started, go = threading.Event(), threading.Event()

    def turn(*_: Any, **__: Any) -> None:
        started.set()
        go.wait(5)

    chat.send = turn

    def write(writer: str) -> None:
        attempt = _make_dispatch_attempt(
            ws,
            _config(ws),
            ws.ui,
            message="hi",
            resolved_atts=[],
            ordered_taken=[],
            send_id="",
            acting_uid=CHANNEL_GATEWAY,
            person="",
            memory_user=writer,
        )
        assert attempt(chat)[0]

    write("alice")
    assert started.wait(5) and chat._memory_person() == "alice"
    write(second)
    assert chat._memory_person() == left
    go.set()
    assert ws.worker_thread is not None
    ws.worker_thread.join(5)


def test_the_next_step_has_the_text_of_who_is_left(chat: Any, monkeypatch: Any) -> None:
    _turn(chat, "alice")
    chat._system_composed_with_context = True  # or the first message makes the text again
    monkeypatch.setattr(  # a step begins: by now the text of the turn is made
        chat, "_check_cancelled", lambda *_: setattr(chat, "memory_user", "")
    )
    seen: list[str] = []

    def step(*_: Any) -> None:
        seen.append(_text(chat))
        raise KeyError

    monkeypatch.setattr(chat, "_prepare_wire_messages", step)
    assert "alice-tea" in _text(chat)
    with pytest.raises(KeyError):
        chat.send("hello")
    assert seen and "-tea" not in seen[0]


def test_a_person_in_the_web_is_not_held_for_the_last_writer(chat: Any) -> None:
    _turn(chat, "alice")
    chat.bind_acting_user("bob")
    assert chat._memory_person() == "bob"


@pytest.mark.parametrize("console", [True, False])
@pytest.mark.parametrize("writer", ["alice", None])
def test_the_bot_says_who_wrote(console: bool, writer: str | None) -> None:
    router = ChannelRouter.__new__(ChannelRouter)
    sender = AsyncMock()
    router._console, router._server = (sender, None) if console else (None, sender)
    router._coordinator_wss = set()  # type: ignore[assignment]
    router._writers = OrderedDict()
    asyncio.run(router.send_message(CHAT, "hello", writer=writer))
    call = sender.route_send if console else sender.send
    assert call.await_args.kwargs["writer"] == (writer or "")


def test_a_service_has_no_own_memories_in_the_api(api: Any) -> None:  # noqa: F811
    save_structured_memory("bots", "a word", scope="user", scope_id="gateway")
    head = {"x-person": "gateway"}
    names = {m["name"] for m in api.get("/m", headers=head).json()["memories"]}
    assert names == {"general"}
    assert api.get("/m?scope=user", headers=head).status_code == 400
    assert api.post("/m", json={"name": "a", "content": "b"}, headers=head).status_code == 400
    assert api.delete("/m/bots", headers=head).status_code == 400
