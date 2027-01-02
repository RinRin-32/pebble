"""A chat gets a repository only if the login of whoever asks can fetch it."""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest

from pebble.core import workspace
from pebble.core.storage import get_storage
from tests._session_helpers import make_session

if TYPE_CHECKING:
    from pathlib import Path

URL = "https://example.com/team/plans.git"


@pytest.fixture
def remote(tmp_db: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, bool]:
    """A repository of alice, which was fetched here before; root is an administrator."""
    there = tmp_path / "there"
    who = ("-c", "user.name=t", "-c", "user.email=t@t")
    subprocess.run(["git", "init", "-qb", "main", str(there)], check=True)
    new = ["git", "-C", str(there), *who, "commit", "-qm", "one", "--allow-empty"]
    subprocess.run(new, check=True)
    monkeypatch.setenv("PEBBLE_WORKSPACE", str(tmp_path / "workspace"))
    store = get_storage()
    for person in ("alice", "bob", "root"):
        store.create_user(person, person, person, "x")
    store.create_role("keeper", "keeper", "keeper", "admin.users", False)
    store.assign_role("root", "keeper")
    store.create_repo({"repo_id": "r1", "name": "plans", "git_url": URL, "created_by": "alice"})

    state, real = {"answers": True}, workspace._git

    def git(*args: str, **more: Any) -> str:
        if more.get("remote"):
            if not state["answers"]:
                raise workspace.WorkspaceError(f"git fetch failed: no access to {URL}")
            more["remote"] = ""
        return real(*(str(there) if a == URL else a for a in args), **more)

    monkeypatch.setattr(workspace, "_git", git)
    workspace.ensure_mirror("r1", URL)
    return state


def _bind(person: str, node_id: str = "n1", **args: str) -> tuple[str, str]:
    """What the tool says, and the id of the chat."""
    chat = make_session(user_id=person, node_id=node_id)
    chat.ui = MagicMock()
    call = {"id": "c1", "function": {"name": "bind_repo", "arguments": json.dumps(args)}}
    item = chat._prepare_tool(call)
    return item["execute"](item)[1], chat._ws_id


@pytest.mark.parametrize("person", ["alice", "bob", "root"])
def test_with_a_login_that_can_fetch(remote: dict[str, bool], person: str) -> None:
    said, ws_id = _bind(person, repo="plans")
    assert not said.startswith("Error") and workspace.worktree_path(ws_id).exists()


@pytest.mark.parametrize(
    ("person", "node_id", "gets_it"),
    [
        ("alice", "n1", False),  # also who registered it: they may have lost the access
        ("bob", "n1", False),
        ("", "n1", False),  # not sure who
        ("root", "n1", True),
        ("", "", True),  # at the command line
    ],
)
def test_the_copy_here_is_not_for_everybody(
    remote: dict[str, bool], person: str, node_id: str, gets_it: bool
) -> None:
    remote["answers"] = False
    said, ws_id = _bind(person, node_id, repo="plans")
    assert said.startswith("Error") is not gets_it
    assert workspace.worktree_path(ws_id).exists() is gets_it
    assert ("older copy" in said) is gets_it
    assert gets_it or ("your login cannot read" in said and URL not in said)


@pytest.mark.parametrize(("person", "listed"), [("alice", True), ("bob", False), ("root", True)])
def test_the_list(remote: dict[str, bool], person: str, listed: bool) -> None:
    said, _ = _bind(person)
    assert ("plans" in said) is listed
    other = "https://example.com/other/plans.git"
    said, _ = _bind(person, url=other)
    assert "already registered" in said and (URL in said) is listed


def test_the_list_has_what_the_chat_is_bound_to(remote: dict[str, bool]) -> None:
    chat = make_session(user_id="bob", node_id="n1")
    chat.ui = MagicMock()
    get_storage().save_workstream_config(chat._ws_id, {"repo_id": "r1"})
    call = {"id": "c1", "function": {"name": "bind_repo", "arguments": "{}"}}
    item = chat._prepare_tool(call)
    assert "Available repos: plans" in item["execute"](item)[1]


ADDRESSES = [
    "https://github.com/o/r.git",
    "https://git.example:8443/o/r",
    "ssh://git.example/o/r.git",
    "git@github.com:o/r.git",
]
NO_ADDRESSES = [
    "/workspace/ws/a1",
    "../ws/a1",
    "ws/a1",
    "~/plans",
    "file:///workspace/ws/a1",
    "FILE:///workspace/ws/a1",
    "http://github.com/o/r.git",
    "git://github.com/o/r.git",
    "ext::sh -c id",
    "ext::https://github.com/o/r.git",
    "--upload-pack=id",
    "https://",
    "https:///workspace/ws/a1",
    "https://-x/o/r",
    "ssh://-oProxyCommand=id/r",
    "git@-oProxyCommand=id:r",
    "git@github.com:-x",
    "https://github.com/o/r --upload-pack=id",
    "https://github.com/o/r\n/workspace/ws/a1",
    "host:r.git",
]


@pytest.mark.parametrize("url", ADDRESSES)
def test_an_address(url: str) -> None:
    assert workspace.is_repo_address(url)


@pytest.mark.parametrize("url", NO_ADDRESSES)
def test_anything_else_is_refused_before_asking(remote: dict[str, bool], url: str) -> None:
    chat = make_session(user_id="root", node_id="n1")
    call = {"id": "c1", "function": {"name": "bind_repo", "arguments": json.dumps({"url": url})}}
    item = chat._prepare_tool(call)
    assert item["error"] and not item["needs_approval"] and "execute" not in item


def test_a_folder_registered_before(remote: dict[str, bool], tmp_path: Path) -> None:
    for number, url in enumerate((str(tmp_path / "there"), f"file://{tmp_path}/there")):
        row = {"repo_id": f"old{number}", "name": f"old{number}", "git_url": url}
        get_storage().create_repo({**row, "created_by": "root"})
        said, ws_id = _bind("root", repo=f"old{number}")
        assert said.startswith("Error") and "only https:// and ssh" in said
        assert not workspace.worktree_path(ws_id).exists()
