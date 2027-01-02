"""What stays open asks again and again whether the person may still read the chat."""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from starlette.requests import Request

from pebble.core import browser_view, web_helpers
from pebble.core.auth import AuthResult
from pebble.core.session_routes import SessionEndpointConfig, make_events_handler
from pebble.core.session_ui_base import SessionUIBase
from pebble.core.storage import get_storage
from tests._session_helpers import make_session
from tests.test_voice_mode import _PATH, _bearer
from tests.test_voice_mode import node as voice_node  # noqa: F401 - a fixture

CHAT = "a1" * 16


class _UI(SessionUIBase):
    pass


@pytest.fixture
def chat(tmp_db: Any, monkeypatch: Any) -> Any:
    """A chat of alice in her private project, open on this node; carol is a member."""
    store = get_storage()
    store.create_project("p1", "Plans", "alice", visibility="private")
    store.add_project_member("p1", "carol")
    store.register_workstream(CHAT, user_id="alice", project_id="p1")
    monkeypatch.setattr(web_helpers, "RECHECK_SECONDS", 0.05)
    monkeypatch.setattr(web_helpers, "ASK_AGAIN_SECONDS", 0.05)
    return SimpleNamespace(
        id=CHAT,
        user_id="alice",
        project_id="p1",
        session=SimpleNamespace(ws_id=CHAT),
        state=SimpleNamespace(value="idle"),
        ui=_UI(ws_id=CHAT, user_id="alice"),
    )


def _request(person: str, scopes: tuple[str, ...] = ("read",)) -> Request:
    async def receive() -> Any:
        await asyncio.sleep(3600)

    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": [],
        "query_string": b"",
        "path_params": {"ws_id": CHAT},
        "app": SimpleNamespace(state=SimpleNamespace()),
        "state": {
            "auth_result": AuthResult(
                user_id=person,
                scopes=frozenset(scopes),
                token_source="test",
                permissions=frozenset(),
            )
        },
    }
    return Request(scope, receive)


def _watch(chat: Any, person: str, then: Any, seconds: float = 0.6, **who: Any) -> tuple[Any, bool]:
    """What one sees while *then* happens, and whether the stream had ended by itself."""
    mgr = SimpleNamespace(get=lambda ws_id: chat if ws_id == CHAT else None)
    handler = make_events_handler(
        SessionEndpointConfig(
            permission_gate=None,
            manager_lookup=lambda _r: (mgr, None),
            tenant_check=None,
            not_found_label="Workstream not found",
            audit_action_prefix="workstream",
        )
    )

    async def run() -> tuple[list[dict[str, Any]], bool]:
        stream = (await handler(_request(person, **who))).body_iterator
        seen: list[dict[str, Any]] = []

        async def read() -> None:
            async for part in stream:
                if "data" in part:
                    seen.append(json.loads(part["data"]))

        reading = asyncio.create_task(read())
        await asyncio.sleep(0.02)
        then()
        end = time.monotonic() + seconds
        while time.monotonic() < end and not reading.done():
            chat.ui._enqueue({"type": "info", "message": "said later"})
            await asyncio.sleep(0.02)
        ended = reading.done()
        reading.cancel()
        chat.ui._enqueue({"type": "info", "message": ""})  # lets go of the thread that waits
        await asyncio.wait({reading})
        await stream.aclose()
        others = asyncio.all_tasks() - {asyncio.current_task()}
        await asyncio.sleep(0)
        assert not [t for t in others if "until_no_access" in str(t) and not t.done()]
        return seen, ended

    return asyncio.run(run())


def test_the_stream_ends_for_somebody_who_was_removed(chat: Any) -> None:
    store = get_storage()

    def remove() -> None:
        store.remove_project_member("p1", "carol")

    seen, ended = _watch(chat, "carol", remove)
    assert ended and seen[-1] == {"type": "no_access", "ws_id": CHAT}
    for person, who in (("alice", {}), ("gateway", {"scopes": ("read", "service")})):
        seen, ended = _watch(chat, person, lambda: None, **who)
        assert not ended and "no_access" not in str(seen)


def test_the_stream_ends_when_the_project_becomes_private(chat: Any) -> None:
    store = get_storage()
    store.update_project("p1", visibility="public")
    seen, ended = _watch(chat, "bob", lambda: None)
    assert not ended and seen[-1]["message"] == "said later"
    seen, ended = _watch(chat, "bob", lambda: store.update_project("p1", visibility="private"))
    assert ended and seen[-1]["type"] == "no_access"


def test_one_failed_look_ends_nothing_and_two_do(chat: Any, monkeypatch: Any) -> None:
    store = get_storage()
    look = store.get_project
    for failures in (1, 2):
        left = [failures]

        def shaky(project_id: str, left: list[int] = left) -> Any:
            if left[0]:
                left[0] -= 1
                raise RuntimeError("down")
            return look(project_id)

        monkeypatch.setattr(store, "get_project", shaky)
        seen, ended = _watch(chat, "carol", lambda: None)
        assert ended is (failures == 2)
        assert "no_access" not in str(seen)  # or the page would not come back


def test_a_chat_that_is_not_loaded_is_looked_up(chat: Any) -> None:
    mgr = SimpleNamespace(get=lambda ws_id: None)

    def may(person: str, ws_id: str = CHAT) -> bool | None:
        return web_helpers.may_still_read(_request(person), ws_id, mgr)

    assert (may("alice"), may("carol"), may("bob")) == (True, True, False)
    assert may("alice", "b2" * 16) is False


def test_a_pane_that_goes_on_with_another_chat(chat: Any, monkeypatch: Any) -> None:
    """Bob went on with a chat of an open project in his pane; then it becomes private."""
    store = get_storage()
    held = "b2" * 16
    store.register_workstream(held, user_id="alice", project_id="p1")
    store.update_project("p1", visibility="public")
    chat.user_id, chat.project_id = "bob", ""
    chat.session.ws_id = held
    mgr = SimpleNamespace(get=lambda ws_id: chat, list_all=lambda: [chat])

    def may(person: str, *more: str) -> tuple[bool | None, bool]:
        request = _request(person, ("read", *more))
        _, refused = web_helpers.resolve_workstream_owner(
            request, CHAT, mgr=mgr, not_found_label="no"
        )
        return web_helpers.may_still_read(request, CHAT, mgr), refused is None

    assert may("bob") == may("alice") == (True, True)
    seen, ended = _watch(chat, "bob", lambda: store.update_project("p1", visibility="private"))
    assert ended and seen[-1]["type"] == "no_access"
    assert may("bob") == (False, False)
    assert may("alice") == may("carol") == may("gateway", "service") == (True, True)
    # The pane's own project counts as before, whatever the pane holds.
    store.create_project("p2", "Other", "bob", visibility="private")
    chat.project_id = "p2"
    assert may("carol") == (False, False)
    chat.project_id = ""
    look = store.get_workstream
    monkeypatch.setattr(store, "get_workstream", lambda ws_id: 1 / 0)
    assert may("alice") == (None, False)
    monkeypatch.setattr(store, "get_workstream", look)
    store.delete_workstream(held)
    assert may("alice") == (False, False) and may("gateway", "service") == (True, True)
    chat.session.ws_id = CHAT
    assert may("bob") == (True, True)


@pytest.mark.parametrize("answer", [False, None])
def test_voice_ends_too(
    voice_node: Any,  # noqa: F811
    monkeypatch: Any,
    answer: bool | None,
) -> None:
    from starlette.websockets import WebSocketDisconnect

    monkeypatch.setattr(web_helpers, "RECHECK_SECONDS", 0.05)
    monkeypatch.setattr(web_helpers, "ASK_AGAIN_SECONDS", 0.05)
    answers = [True, answer, answer]
    asked: list[str] = []

    def may(request: Any, ws_id: str, mgr: Any) -> bool | None:
        asked.append(ws_id)
        return answers.pop(0)

    monkeypatch.setattr(web_helpers, "may_still_read", may)
    headers = {"Authorization": f"Bearer {_bearer()}"}
    with voice_node.http.websocket_connect(_PATH, headers=headers) as sock:
        assert sock.receive_json()["type"] == "ready"
        if answer is False:
            last = sock.receive_json()
            assert last["fatal"] and "no longer open to you" in last["message"]
        with pytest.raises(WebSocketDisconnect):
            sock.receive_json()
    assert asked == ["ws-A"] * (2 if answer is False else 3)
    deadline = time.monotonic() + 5
    while voice_node.session.voice_connections and time.monotonic() < deadline:
        time.sleep(0.01)
    assert voice_node.session.voice_connections == 0 and voice_node.ui.listeners == []


def test_how_often_they_ask() -> None:
    """The view of the browser ends by itself and the page connects again."""
    assert web_helpers.RECHECK_SECONDS == browser_view.WATCH_SECONDS == 60


def test_the_pages_stop_there() -> None:
    from pathlib import Path

    root = Path(__file__).parent.parent / "pebble"
    for page in ("shared_static/interactive.js", "console/static/coordinator/coordinator.js"):
        arm = (root / page).read_text().split('case "no_access":')[1].split("break;")[0]
        assert "disconnectSSE()" in arm or "closeStreamTransport()" in arm
        assert "no longer open to you" in arm


@pytest.mark.parametrize("loaded", [True, False])
def test_unsure_is_not_a_refusal(chat: Any, monkeypatch: Any, loaded: bool) -> None:
    """A page and the Mac app come back after a 503; a 403 and a 404 end it for good."""
    store = get_storage()
    mgr = SimpleNamespace(get=lambda _id: chat if loaded else None)

    def opened(person: str) -> int:
        _owner, err = web_helpers.resolve_workstream_owner(_request(person), CHAT, mgr=mgr)
        return err.status_code if err else 200

    assert [opened(p) for p in ("alice", "carol", "bob")] == [200, 200, 403]
    with monkeypatch.context() as down:
        down.setattr(store, "get_project", lambda _id: 1 / 0)
        assert [opened(p) for p in ("alice", "carol", "bob")] == [200, 503, 503]
    with monkeypatch.context() as down:
        down.setattr(store, "get_workstream", lambda _id: 1 / 0)
        assert opened("bob") == (403 if loaded else 503)
    store.delete_workstream(CHAT)
    assert opened("bob") == (403 if loaded else 404)


def test_a_new_chat_has_its_row_before_the_pane_holds_it(tmp_db: Any, monkeypatch: Any) -> None:
    store = get_storage()
    store.register_workstream(CHAT, user_id="alice")
    store.save_message(CHAT, "user", "hello")
    session = make_session(ws_id=CHAT, user_id="alice")
    assert session.resume(CHAT)
    session.ui = MagicMock()
    before = list(session.messages)
    make, held = store.register_workstream, []

    def look(*args: Any, **kwargs: Any) -> None:
        held.append(session.ws_id)
        make(*args, **kwargs)

    with monkeypatch.context() as down:
        down.setattr(store, "register_workstream", lambda *_a, **_k: 1 / 0)
        session.handle_command("/new")
    assert session.ws_id == CHAT and session.messages == before and before
    assert "No new chat was started" in session.ui.on_error.call_args[0][0]

    monkeypatch.setattr(store, "register_workstream", look)
    session.handle_command("/new")
    assert held == [CHAT] and session.ws_id != CHAT and not session.messages
    assert store.get_workstream(session.ws_id)["user_id"] == "alice"
