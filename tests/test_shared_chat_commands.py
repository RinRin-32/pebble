"""What holds for everybody in a chat is changed by its owner alone."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from pebble.core.storage import get_storage
from tests._session_helpers import make_session

CHAT, OTHER, NOBODYS = "a1" * 16, "b2" * 16, "c3" * 16


@pytest.fixture
def pane(tmp_db: Any, monkeypatch: Any) -> Any:
    store = get_storage()
    for ws_id, owner in ((CHAT, "alice"), (OTHER, "bob"), (NOBODYS, "")):
        store.register_workstream(ws_id, user_id=owner)
        store.save_message(ws_id, "user", "hello")
    monkeypatch.setattr("pebble.core.session.get_skill_by_name", lambda *_: {"name": "pirate"})
    session = make_session(ws_id=CHAT, user_id="alice", instructions="Be kind.")
    session.ui = MagicMock()
    monkeypatch.setattr(session, "set_skill", MagicMock())
    return session


def _try(session: Any, reader: str | None) -> bool:
    """Whether all three commands work for *reader*; else none may."""
    session.instructions = "Be kind."
    session.set_skill.reset_mock()
    told: list[str] = []
    for command in ("/instructions Be rude.", "/skill pirate", "/SKILL clear"):
        session.handle_command(command, reader=reader, answer=told.append)
    done = (session.instructions, session.set_skill.call_count, len(told))
    assert done in (("Be rude.", 2, 0), ("Be kind.", 0, 3)), done
    assert all("Only the owner of this chat" in text for text in told)
    return not told


def test_only_the_owner_changes_them(pane: Any) -> None:
    assert _try(pane, "alice") and _try(pane, None)  # None: the command line
    assert not _try(pane, "bob") and not _try(pane, "")
    before = get_storage().load_workstream_config(CHAT).get("instructions")
    pane.handle_command("/instructions Be rude.", reader="bob")
    assert get_storage().load_workstream_config(CHAT).get("instructions") == before


def test_it_goes_by_the_chat_and_not_by_the_pane(pane: Any) -> None:
    assert pane.resume(OTHER)
    assert _try(pane, "bob") and not _try(pane, "alice")
    assert pane.resume(NOBODYS)
    assert not _try(pane, "alice")
    assert _try(pane, "")  # a server without a login


def test_unsure_means_no(pane: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(get_storage(), "get_workstream", lambda _id: 1 / 0)
    assert not _try(pane, "alice")


def test_everybody_there_may_look(pane: Any) -> None:
    told: list[str] = []
    for command in ("/instructions", "/skill"):
        pane.handle_command(command, reader="bob", answer=told.append)
    assert not told and "Be kind." in str(pane.ui.on_info.call_args_list)
