"""What the reading tools open without asking, what they ask for, and what never."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from pebble.core import file_access
from pebble.core.preview import resolve_preview_kind
from pebble.core.storage import get_storage
from tests._session_helpers import make_session
from tests.test_memory_person import _turn, _watch_fires

CHAT, OTHER = "a1" * 16, "b2" * 16
TOOLS = ["read_file", "search", "diff_file", "open_preview"]


@pytest.fixture
def space(tmp_db: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A workspace with the checkouts of two chats, and a home with logins."""
    root = Path(os.path.realpath(tmp_path)) / "workspace"
    for ws_id in (CHAT, OTHER):
        (root / "ws" / ws_id).mkdir(parents=True)
        (root / "ws" / ws_id / "notes.txt").write_text("words\n")
    for login in (".claude/.credentials.json", ".ssh/id_ed25519"):
        (root / "home" / login).parent.mkdir(parents=True)
        (root / "home" / login).write_text("words\n")
    (root / "shared.txt").write_text("words\n")
    monkeypatch.setenv("PEBBLE_WORKSPACE", str(root))
    monkeypatch.setenv("HOME", str(root / "home"))
    return root


def _chat(ws_id: str = CHAT, **more: Any) -> Any:
    get_storage().register_workstream(ws_id, user_id="alice")
    session = make_session(**{"ws_id": ws_id, "user_id": "alice", "node_id": "n1", **more})
    session.ui = MagicMock()
    return session


def _call(session: Any, tool: str, path: Any, **more: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "read_file": {"path": str(path)},
        "search": {"path": str(path), "query": "words"},
        "diff_file": {"path_a": str(path), "content_b": "other\n"},
        "open_preview": {"target": str(path)},
    }[tool]
    call = {"id": "c1", "function": {"name": tool, "arguments": json.dumps({**args, **more})}}
    item: dict[str, Any] = session._prepare_guarded(call)
    return item


def _posture(item: dict[str, Any]) -> str:
    if item.get("error"):
        return "never"
    return "asks" if item["needs_approval"] else "opens"


@pytest.mark.parametrize("tool", TOOLS)
def test_by_the_place(space: Path, tool: str) -> None:
    chat = _chat()
    own = space / "ws" / CHAT
    assert _posture(_call(chat, tool, "notes.txt")) == "opens"  # relative: the checkout
    assert _posture(_call(chat, tool, own / "notes.txt")) == "opens"
    assert _posture(_call(chat, tool, own / "not-there-yet.txt")) == "opens"
    for elsewhere in (
        space / "ws" / OTHER / "notes.txt",
        f"../{OTHER}/notes.txt",
        space / "shared.txt",
        space / "repos",
        str(own) + "-copy/notes.txt",
        space / "home" / "letter.txt",
        "/etc/hosts",
    ):
        assert _posture(_call(chat, tool, elsewhere)) == "asks", elsewhere
    for closed in (
        "~/.claude/.credentials.json",
        "~/.SSH/id_ed25519",
        space / "home" / ".ssh",
        "/proc/self/environ",
        "/proc/1/environ",
        "/dev/zero",
        "/",
    ):
        item = _call(chat, tool, closed)
        assert _posture(item) == "never", closed
        assert str(os.path.realpath(os.path.expanduser(str(closed)))) in item["error"]


@pytest.mark.parametrize("tool", TOOLS)
def test_a_link_counts_as_where_it_leads(space: Path, tool: str) -> None:
    chat, own = _chat(), space / "ws" / CHAT
    (own / "theirs").symlink_to(space / "ws" / OTHER)
    (own / "login").symlink_to(space / "home" / ".claude")
    (own / "here.txt").symlink_to(own / "notes.txt")
    assert _posture(_call(chat, tool, "here.txt")) == "opens"
    asks = _call(chat, tool, "theirs/notes.txt")
    assert _posture(asks) == "asks"
    real = str(space / "ws" / OTHER / "notes.txt")
    assert real in asks["preview"] and asks["complete"]
    judge = MagicMock(arg_budget_chars=lambda: 4000)
    judge.evaluate.return_value = [MagicMock()]
    chat._ensure_judge = lambda: judge
    chat._evaluate_intent([asks])
    assert asks["func_args"]["outside"] == [real]
    assert _posture(_call(chat, tool, "login/.credentials.json")) == "never"


def test_both_files_of_a_comparison_count(space: Path) -> None:
    chat = _chat()
    for path_b, posture in (
        ("notes.txt", "opens"),
        (str(space / "shared.txt"), "asks"),
        ("~/.ssh/id_ed25519", "never"),
    ):
        item = _call(chat, "diff_file", "notes.txt", content_b=None, path_b=path_b)
        assert _posture(item) == posture


@pytest.mark.parametrize("tool", TOOLS)
def test_a_link_changed_while_the_card_waited(space: Path, tool: str) -> None:
    chat, link = _chat(), space / "ws" / CHAT / "link.txt"
    link.symlink_to(space / "ws" / CHAT / "notes.txt")
    item = _call(chat, tool, "link.txt")
    link.unlink()
    link.symlink_to(space / "ws" / OTHER / "notes.txt")
    assert "not where it was" in item["execute"](item)[1]
    again = _call(chat, tool, "notes.txt")
    assert "not where it was" not in again["execute"](again)[1]


def test_what_the_chat_wrote_it_reads_again(space: Path) -> None:
    chat, there = _chat(), space / "new.txt"
    args = {"path": str(there), "content": "one\n"}
    call = {"id": "c1", "function": {"name": "write_file", "arguments": json.dumps(args)}}
    item = chat._prepare_guarded(call)
    assert item["needs_approval"] and _posture(_call(chat, "read_file", there)) == "asks"
    item["execute"](item)
    assert _posture(_call(chat, "read_file", there)) == "opens"
    assert _posture(_call(_chat(OTHER), "read_file", there)) == "asks"
    # Adding to somebody else's file does not make it one's own.
    args = {"path": str(space / "shared.txt"), "content": "two\n", "mode": "append"}
    call["function"]["arguments"] = json.dumps(args)
    item = chat._prepare_guarded(call)
    item["execute"](item)
    assert _posture(_call(chat, "read_file", space / "shared.txt")) == "asks"


def test_a_chat_without_a_checkout(space: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(space)
    chat = _chat("c3" * 16)
    assert _posture(_call(chat, "read_file", "shared.txt")) == "asks"
    chat._skill_resources_dir = str(space / "ws" / OTHER)  # the files of its skill
    assert _posture(_call(chat, "read_file", f"ws/{OTHER}/notes.txt")) == "opens"
    terminal = make_session(ws_id="", user_id="", node_id="")
    assert _posture(_call(terminal, "read_file", "shared.txt")) == "opens"
    assert _posture(_call(terminal, "read_file", "/etc/hosts")) == "opens"
    assert _posture(_call(terminal, "read_file", "home/.ssh/id_ed25519")) == "never"


@pytest.mark.parametrize("somebody", [True, False])
def test_a_sub_agent_asks_too(space: Path, monkeypatch: Any, somebody: bool) -> None:
    chat = _chat()
    monkeypatch.setattr(chat, "_somebody_there", lambda: somebody)
    item = _call(chat, "read_file", space / "shared.txt")
    assert chat._agent_call_asks(item)
    assert item["nobody_there"] is not somebody  # then it is refused
    assert not chat._agent_call_asks(_call(chat, "read_file", "notes.txt"))


def test_addresses_and_attachments_are_no_files(space: Path) -> None:
    chat = _chat()
    assert "outside" not in _call(chat, "open_preview", "https://example.com/")
    assert _posture(_call(chat, "open_preview", "attachment:abc")) == "opens"


def test_own_folders_go_by_whole_names() -> None:
    assert file_access.own("/w/ws/a/x", ["", "/w/ws/a"])
    assert not file_access.own("/w/ws/ab", ["/w/ws/a"]) and not file_access.own("/w", [""])


@pytest.mark.parametrize("kind", ["web", None])
def test_a_binary_file_is_no_web_page(kind: str | None) -> None:
    assert resolve_preview_kind("", "page.html", b"<p>\0</p>", kind) is None
    assert resolve_preview_kind("", "page.html", b"<p></p>", kind)


def _administrator(person: str) -> None:
    store = get_storage()
    store.create_user(person, person, person, "x")
    store.create_role("keeper", "keeper", "keeper", "admin.users", False)
    store.assign_role(person, "keeper")


def _may_read(session: Any, space: Path) -> bool:
    """Outside the chat's folder without asking; logins stay closed for everybody."""
    assert _posture(_call(session, "read_file", space / "home" / ".ssh" / "id_ed25519")) == "never"
    return _posture(_call(session, "read_file", space / "shared.txt")) == "opens"


def _said(ws_id: str, person: str) -> None:
    get_storage().save_message(ws_id, "user", "hi", meta=json.dumps({"sender": person}))


@pytest.mark.parametrize("administrator", ["alice", "bob"])
def test_the_turn_of_an_administrator(space: Path, administrator: str) -> None:
    _administrator(administrator)
    chat = _chat()
    alone = administrator == "alice"  # whose chat it is
    assert _may_read(chat, space) is alone  # nobody wrote: the owner's
    _turn(chat, "alice")
    assert _may_read(chat, space) is alone
    _turn(chat, "bob")
    assert not _may_read(chat, space)


@pytest.mark.parametrize("taken_back", [False, True])
def test_an_administrator_where_somebody_else_wrote(space: Path, taken_back: bool) -> None:
    """Their words may ask for the file, and they would read the answer."""
    _administrator("alice")
    if taken_back:
        get_storage().save_workstream_config(CHAT, {"others_wrote": "1"})
    else:
        _said(CHAT, "bob")
    chat = _chat()
    _turn(chat, "alice")
    assert not _may_read(chat, space)


def test_an_administrator_in_a_chat_of_somebody_else(space: Path) -> None:
    """Also brought into their own pane, and with only their own words in it."""
    _administrator("alice")
    get_storage().register_workstream(OTHER, user_id="bob")
    _said(OTHER, "alice")
    chat = _chat()
    _turn(chat, "alice")
    assert _may_read(chat, space) and chat.resume(OTHER)
    _turn(chat, "alice")
    assert not _may_read(chat, space)


@pytest.mark.parametrize("others", [False, True])
@pytest.mark.parametrize("reopened", [False, True])
def test_a_watch_of_an_administrator(
    space: Path, monkeypatch: Any, others: bool, reopened: bool
) -> None:
    _administrator("alice")
    chat = _chat()
    for person in ("alice", "bob") if others else ("alice",):
        get_storage().save_message(CHAT, "user", "hi", meta=json.dumps({"sender": person}))
    if reopened:
        chat = make_session(ws_id=OTHER, user_id="", node_id="n1")
        chat.ui = MagicMock()
        assert chat.resume(CHAT)
    else:
        chat._reset_shared_state()
    _watch_fires(chat, monkeypatch)
    assert _may_read(chat, space) is not others


def _write(chat: Any, path: Path) -> None:
    args = {"path": str(path), "content": "one\n"}
    call = {"id": "c1", "function": {"name": "write_file", "arguments": json.dumps(args)}}
    item = chat._prepare_guarded(call)
    item["execute"](item)


@pytest.mark.parametrize("tool", TOOLS)
def test_a_link_in_the_place_of_a_written_file(space: Path, tool: str) -> None:
    chat, note = _chat(), space / "note.txt"
    theirs = space / "ws" / OTHER
    for target in (theirs / "notes.txt", theirs):
        _write(chat, note)
        assert _posture(_call(chat, tool, note)) == "opens"
        note.unlink()
        note.symlink_to(target)
        for path in (note, target, theirs / "notes.txt"):
            assert _posture(_call(chat, tool, path)) == "asks", path
        note.unlink()
    note.mkdir()  # nor a folder in its place
    (note / "more.txt").write_text("words\n")
    assert _posture(_call(chat, tool, note / "more.txt")) == "asks"


def test_a_link_in_the_place_of_the_checkout(space: Path) -> None:
    chat, own = _chat(), space / "ws" / CHAT
    assert _posture(_call(chat, "read_file", own / "notes.txt")) == "opens"
    own.rename(space / "gone")
    own.symlink_to(space / "ws" / OTHER)
    assert _posture(_call(chat, "read_file", own / "notes.txt")) == "asks"


@pytest.mark.parametrize("tool", TOOLS)
def test_the_settings_of_pebble(space: Path, monkeypatch: pytest.MonkeyPatch, tool: str) -> None:
    """Not for an administrator either; the file named for this start counts too."""
    named = space / "elsewhere" / "my.toml"
    named.parent.mkdir()
    (named.parent / "link.toml").symlink_to(named)
    monkeypatch.setattr("pebble.core.config._config_path", None)
    _administrator("alice")
    chat = _chat()
    assert _posture(_call(chat, tool, named)) == "opens"
    monkeypatch.setenv("PEBBLE_CONFIG", str(named.parent / "link.toml"))
    for file in (
        "~/.config/pebble/config.toml",
        "~/.config/turnstone/client.toml",
        "/etc/pebble/config.toml",
        "/etc/turnstone",
        named,
        named.parent / "link.toml",
    ):
        assert _posture(_call(chat, tool, file)) == "never", file
