"""Messages go out without asking only to the person whose turn it is."""

from __future__ import annotations

import json
from typing import Any

import pytest

from pebble.core.auth import CHANNEL_GATEWAY, JWT_AUD_SERVER, create_jwt
from pebble.core.storage import get_storage
from pebble.core.workstream import WorkstreamKind
from tests.test_memory_person import _open, _turn, _watch_fires, _wrote
from tests.test_memory_person import chat as _chat
from tests.test_server_authz import _TEST_JWT_SECRET, _auth, _FakeSession
from tests.test_server_authz import app_client as _app_client

chat, app_client = _chat, _app_client  # fixtures; the chat is alice's


def _people() -> None:
    for number, person in enumerate(("alice", "bob")):
        get_storage().create_user(person, f"{person}-name", person, "x")
        get_storage().create_channel_user("discord", str(number), person)  # alice 0, bob 1


def _call(session: Any, **to: str) -> dict[str, Any]:
    args = {"message": "word " * 100, **to}
    call = {"id": "c1", "function": {"name": "notify", "arguments": json.dumps(args)}}
    item: dict[str, Any] = session._prepare_guarded(call)
    assert not item.get("error")
    return item


def _asks(session: Any, **to: str) -> bool:
    return bool(_call(session, **to)["needs_approval"])


def _account(number: str) -> dict[str, str]:
    return {"channel_type": "discord", "channel_id": number}


def _reaches_unasked(session: Any) -> str:
    """Whom it writes to without asking; by name and by account it has to be the same."""
    by_name = [p for p in ("alice", "bob") if not _asks(session, username=f"{p}-name")]
    by_account = [
        p for n, p in enumerate(("alice", "bob")) if not _asks(session, **_account(str(n)))
    ]
    assert by_name == by_account
    assert _asks(session, **_account("7")) and _asks(session, username="nobody")
    return " ".join(by_name)


@pytest.mark.parametrize("kind", [WorkstreamKind.INTERACTIVE, WorkstreamKind.COORDINATOR])
def test_it_goes_by_whose_turn_it_is(chat: Any, kind: WorkstreamKind) -> None:
    _people()
    chat._kind = kind
    assert _reaches_unasked(chat) == "alice"  # nobody wrote yet, as on a schedule
    for person in ("alice", "bob"):
        _turn(chat, person)
        assert _reaches_unasked(chat) == person


def test_through_a_bot(chat: Any) -> None:
    _people()
    _turn(chat, CHANNEL_GATEWAY, typed=False)
    for writer in ("bob", ""):
        chat.memory_user = writer
        assert _reaches_unasked(chat) == writer


@pytest.mark.parametrize("others", [False, True])
def test_an_automatic_turn(chat: Any, monkeypatch: Any, others: bool) -> None:
    _people()
    _wrote("alice", *(["bob"] if others else []))
    session = _open()
    _turn(session, "bob" if others else "alice")
    _watch_fires(session, monkeypatch)
    assert _reaches_unasked(session) == ("" if others else "alice")


def test_the_card_shows_the_whole_message(chat: Any) -> None:
    _people()
    item = _call(chat, username="bob-name")
    assert item["complete"] and item["preview"].count("word") == 100
    assert "bob-name" in item["header"]


def test_unsure_means_asking(chat: Any, monkeypatch: Any) -> None:
    _people()
    monkeypatch.setattr(type(get_storage()), "get_user_by_username", lambda *_a: 1 / 0)
    assert _asks(chat, username="alice-name")


@pytest.mark.parametrize("somebody", [True, False])
def test_a_sub_agent_asks_too(chat: Any, monkeypatch: Any, somebody: bool) -> None:
    _people()
    monkeypatch.setattr(chat, "_somebody_there", lambda: somebody)
    item = _call(chat, username="bob-name")
    assert chat._agent_call_asks(item) and item["nobody_there"] is not somebody
    assert not chat._agent_call_asks(_call(chat, username="alice-name"))


MAKER = _auth("alice", permissions=frozenset({"workstreams.create", "admin.schedules"}))
SCHEDULER = _auth("scheduler", scopes=frozenset({"read", "write", "service"}))


@pytest.mark.parametrize("key", ["channel_id", "user_id"])
@pytest.mark.parametrize(
    ("who", "accounts", "status"),
    [
        (_auth("alice"), "0", 200),
        (_auth("alice"), "1", 403),
        (_auth("alice"), "07", 403),
        (_auth("alice"), "", 200),
        (MAKER, "7", 200),
        (SCHEDULER, "7", 200),
    ],
)
def test_whom_a_new_chat_reports_to(
    app_client: Any, who: dict[str, str], accounts: str, status: int, key: str
) -> None:
    client, _mgr = app_client
    _people()
    targets = [{"channel_type": "discord", key: account} for account in accounts]
    body = {"name": "x", "notify_targets": targets}
    got = client.post("/v1/api/workstreams/new", json=body, headers=who)
    assert got.status_code == status, got.text


def test_a_target_set_by_a_person(app_client: Any, monkeypatch: Any) -> None:
    """The channel of a schedule does not ask, one that the agent picks does."""
    client, _mgr = app_client
    _people()
    targets = [
        {"channel_type": "discord", "channel_id": "7"},
        {"channel_type": "discord", "user_id": "8"},
    ]
    body = {"name": "x", "user_id": "alice", "notify_targets": targets}
    token = create_jwt(  # as the console's scheduler
        "scheduler",
        frozenset({"read", "write", "service"}),
        "console",
        _TEST_JWT_SECRET,
        audience=JWT_AUD_SERVER,
    )
    headers = {"Authorization": f"Bearer {token}"}
    made = client.post("/v1/api/workstreams/new", json=body, headers=headers).json()["ws_id"]
    session = _open(ws_id=made)
    assert not _asks(session, **_account("7")) and not _asks(session, **_account("8"))
    assert _asks(session, **_account("9"))
    assert _asks(session, channel_type="slack", channel_id="7")
    assert _asks(session, username="bob-name")
    _turn(session, "bob")  # it was not set by them
    assert _asks(session, **_account("7"))
    _wrote_in(made, "alice")
    reopened = _open(ws_id="b2" * 16, user_id="")
    assert reopened.resume(made)
    _watch_fires(reopened, monkeypatch)
    assert not _asks(reopened, **_account("7")) and not _asks(reopened, username="alice-name")
    _wrote_in(made, "bob")
    reopened._reset_shared_state()
    assert _asks(reopened, **_account("7")) and _asks(reopened, username="alice-name")


def _wrote_in(ws_id: str, person: str) -> None:
    get_storage().save_message(ws_id, "user", "hi", meta=json.dumps({"sender": person}))


def test_a_target_of_a_skill_asks(app_client: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(_FakeSession, "_save_config", lambda _self: None, raising=False)
    client, mgr = app_client
    _people()
    told = '[{"channel_type": "discord", "channel_id": "7"}]'
    get_storage().create_prompt_template(
        "t1", "s", "general", "text", "[]", False, "", "alice", notify_on_complete=told
    )
    body = {"name": "x", "skill": "s"}
    made = client.post("/v1/api/workstreams/new", json=body, headers=MAKER).json()["ws_id"]
    assert mgr.get(made).notify_targets == told  # told when it is done, as before
    assert _asks(_open(ws_id=made), **_account("7"))


def test_the_card_says_that_a_position_is_in_it(chat: Any) -> None:
    _people()
    chat._positions = [(35.68124, 139.76712)]
    for to in ({"username": "bob-name"}, {"username": "alice-name"}):
        args = {"message": "word " * 100 + "35.68, 139.77", **to}
        call = {"id": "c1", "function": {"name": "notify", "arguments": json.dumps(args)}}
        item = chat._prepare_guarded(call)
        assert item["needs_approval"] and item["every_time"]
        rows = item["preview"].split("\n")
        assert "contains a position from this chat" in rows[0]
        assert item["preview"].count("35.68, 139.77") == 1
        assert item["complete"] and item["preview"].count("word") >= 100
