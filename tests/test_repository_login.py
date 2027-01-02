"""A chat gets a repository only if the login of whoever asks can fetch it."""

from __future__ import annotations

import base64
import contextlib
import http.server
import json
import os
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest

from pebble.core import git_identity, git_proxy, publish, workspace
from pebble.core.env import scrubbed_env
from pebble.core.git_identity import ResolvedCredential
from pebble.core.git_proxy import GitAccess
from pebble.core.storage import get_storage
from tests._session_helpers import make_session

if TYPE_CHECKING:
    from collections.abc import Iterator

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
            more["remote"] = str(there)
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
    "ssh://git@git.example:2222/o/r.git",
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
    "https://github.com:443/o/r",
    "https://github.com:0443/o/r.git",
    "https:///workspace/ws/a1",
    "https://-x/o/r",
    "ssh://-oProxyCommand=id/r",
    "ssh://git@-oProxyCommand=id/r",
    "ssh://git:pw@git.example/o/r.git",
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


@pytest.mark.parametrize("url", ["git@git.example:o/r.git", "ssh://git@git.example/o/r.git"])
@pytest.mark.parametrize(
    ("person", "node_id", "goes"),
    [("bob", "n1", False), ("", "n1", False), ("root", "n1", True), ("", "", True)],
)
def test_the_ssh_key_of_the_computer(
    remote: dict[str, bool],
    monkeypatch: pytest.MonkeyPatch,
    url: str,
    person: str,
    node_id: str,
    goes: bool,
) -> None:
    used: list[str] = []

    def git(*args: str, **more: Any) -> str:
        used.append(more.get("remote") or "")
        raise workspace.WorkspaceError("stop here")

    monkeypatch.setattr(workspace, "_git", git)
    chat = make_session(user_id=person, node_id=node_id)
    call = {"id": "c1", "function": {"name": "bind_repo", "arguments": json.dumps({"url": url})}}
    item = chat._prepare_tool(call)
    assert ("execute" in item) is goes and ("administrators" in item.get("error", "")) is not goes
    # Registered by somebody who may.
    row = {"repo_id": "s1", "name": "by-ssh", "git_url": url, "created_by": "root"}
    get_storage().create_repo(row)
    said, _ = _bind(person, node_id, repo="by-ssh")
    assert (url in used) is goes and ("key of the computer" in said) is not goes


@pytest.fixture
def asked_for_a_login(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """A server that wants a login, on a computer that knows one in every place git looks."""
    came: set[str] = set()

    class Server(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if login := self.headers.get("Authorization"):
                came.add(base64.b64decode(login.split()[1]).decode().split(":")[0])
            self.send_response(401)
            self.send_header("WWW-Authenticate", "Basic realm=x")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_args: Any) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
    thread.start()
    home, url = tmp_path / "home", f"http://127.0.0.1:{server.server_port}/o/r"
    home.mkdir()

    def helper(file: Path, name: str) -> None:
        text = f"!f() {{ echo username={name}; echo password=x; }}; f"
        subprocess.run(["git", "config", "-f", str(file), "credential.helper", text], check=True)

    def knows(where: str) -> None:
        if where == "netrc":
            (home / ".netrc").write_text("machine 127.0.0.1 login netrc password x\n")
        elif where == "askpass":
            script = home / "ask"
            script.write_text("#!/bin/sh\necho askpass\n")
            script.chmod(0o755)
            settings = ["git", "config", "-f", str(home / ".gitconfig"), "core.askPass"]
            subprocess.run([*settings, str(script)], check=True)
        else:
            file = home / {"global": ".gitconfig", "xdg": "xdg/git/config"}.get(where, where)
            file.parent.mkdir(parents=True, exist_ok=True)
            helper(file, where)

    (home / "system").write_text("")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "xdg"))
    # Instead of the real one, after pebble has cleaned the environment.
    system = {"GIT_CONFIG_SYSTEM": str(home / "system")}
    monkeypatch.setattr(git_identity, "scrubbed_env", lambda: scrubbed_env(extra=system))
    yield SimpleNamespace(url=url, came=came, knows=knows)
    server.shutdown()
    thread.join()
    server.server_close()


@pytest.mark.parametrize("where", ["global", "xdg", "system", "netrc", "askpass"])
@pytest.mark.parametrize("login", ["", "elsewhere"])
def test_the_login_of_the_computer(
    tmp_db: Any, asked_for_a_login: Any, monkeypatch: pytest.MonkeyPatch, where: str, login: str
) -> None:
    """Nobody gets it but an administrator, also not with an own login for another place."""
    asked_for_a_login.knows(where)
    own = ResolvedCredential(login, "github.com", login, "user" if login else "none")
    monkeypatch.setattr("pebble.core.git_identity.resolve_for_user", lambda *_a, **_k: own)
    url, came = asked_for_a_login.url, asked_for_a_login.came
    for allowed in (False, True):
        with (
            workspace.acting_user("bob", get_storage(), computers_login=allowed),
            pytest.raises(workspace.WorkspaceError),
        ):
            workspace._git("ls-remote", url, remote=url)
        assert came == ({where} if allowed else set())


def test_nobody_is_not_the_instance(tmp_db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The token of the instance is not for somebody of whom pebble is not sure."""
    used: list[Any] = []

    @contextlib.contextmanager
    def access(cred: Any, *_args: Any, **_more: Any) -> Iterator[GitAccess]:
        used.append(cred.token)
        yield GitAccess(dict(os.environ), str)

    monkeypatch.setenv("PEBBLE_GIT_TOKEN", "instance")
    monkeypatch.setattr(workspace, "git_access", access)
    for allowed in (False, True):
        with workspace.acting_user("", get_storage(), computers_login=allowed):
            workspace._git("--version")
    assert used == ["", "instance"]


ELSEWHERE = [
    "https://git.example/o/r.git",
    "git@github.com:o/r.git",
    "ssh://git@github.com/o/r.git",
    "https://github.com:443/o/r",  # bound before this was refused
]


@pytest.mark.parametrize("url", ["https://github.com/o/r.git", *ELSEWHERE])
@pytest.mark.parametrize("person", ["bob", "root"])
def test_publishing_with_the_login_of_the_computer(
    remote: dict[str, bool], monkeypatch: pytest.MonkeyPatch, url: str, person: str
) -> None:
    """Only an administrator pushes to where their own login does not count."""
    get_storage().create_repo({"repo_id": "p1", "name": "p", "git_url": url, "created_by": "root"})
    said, ws_id = _bind("root", repo="plans")
    get_storage().save_workstream_config(ws_id, {"repo_id": "p1"})
    chat = make_session(user_id=person, node_id="n1", ws_id=ws_id)
    chat.ui = MagicMock()
    own = ResolvedCredential("token", "github.com", person, "user")
    monkeypatch.setattr(chat, "_publish_credential", lambda: own)
    monkeypatch.setattr(workspace, "check_worktree", lambda *_args: None)
    pushed: list[tuple[str, bool]] = []
    real = git_proxy.git_access

    @contextlib.contextmanager
    def access(cred: Any, repo_url: str, **more: Any) -> Iterator[GitAccess]:
        if repo_url:
            pushed.append((repo_url, more["computers_login"]))
            raise publish.PublishError("stop here")
        with real(cred, repo_url, **more) as given:
            yield given

    monkeypatch.setattr(publish, "git_access", access)
    call = {"id": "c1", "function": {"name": "publish_work", "arguments": '{"action": "push"}'}}
    item = chat._prepare_tool(call)
    said = item["execute"](item)[1]
    goes = person == "root" or url not in ELSEWHERE
    assert pushed == ([(url, person == "root")] if goes else []), said
    assert ("stop here" if goes else "Only an administrator") in said


@pytest.mark.parametrize("where", ["global", "xdg", "system", "netrc", "askpass"])
def test_whoever_forgets_to_say_gets_none(tmp_db: Any, asked_for_a_login: Any, where: str) -> None:
    asked_for_a_login.knows(where)
    own = ResolvedCredential("token", "github.com", "bob", "user")
    with git_proxy.git_access(own, asked_for_a_login.url, push=True) as access:
        subprocess.run(
            ["git", "ls-remote", asked_for_a_login.url], env=access.env, capture_output=True
        )
    assert not asked_for_a_login.came


def test_committing_keeps_the_settings_of_the_computer(monkeypatch: pytest.MonkeyPatch) -> None:
    """A filter for big files is one of them."""
    seen: list[dict[str, Any]] = []

    @contextlib.contextmanager
    def access(_cred: Any, _url: str, **more: Any) -> Iterator[GitAccess]:
        seen.append(more)
        yield GitAccess(dict(os.environ), str)

    monkeypatch.setattr(publish, "git_access", access)
    publish._run(["git", "--version"], cwd=Path("."), cred=ResolvedCredential("", "", "", "none"))
    assert seen[0]["computers_login"] is True


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A checkout on a computer that signs every commit."""
    home, here = tmp_path / "home", tmp_path / "here"
    home.mkdir()
    gpg = home / "gpg"
    gpg.write_text('#!/bin/sh\ntouch "$HOME/signed"\necho "[GNUPG:] SIG_CREATED " >&2\necho sig\n')
    gpg.chmod(0o755)
    (home / ".gitconfig").write_text(f"[commit]\ngpgSign = true\n[gpg]\nprogram = {gpg}\n")
    monkeypatch.setenv("HOME", str(home))
    subprocess.run(["git", "init", "-qb", "main", str(here)], check=True)
    (here / "a.txt").write_text("one\n")
    return here


@pytest.mark.parametrize("person", ["bob", "root"])
def test_the_signature_of_the_computer(
    remote: dict[str, bool], checkout: Path, monkeypatch: pytest.MonkeyPatch, person: str
) -> None:
    _, ws_id = _bind("root", repo="plans")
    chat = make_session(user_id=person, node_id="n1", ws_id=ws_id)
    chat.ui = MagicMock()
    own = ResolvedCredential("token", "github.com", person, "user")
    monkeypatch.setattr(chat, "_publish_credential", lambda: own)
    monkeypatch.setattr(chat, "_workspace_cwd", lambda: str(checkout))
    monkeypatch.setattr(workspace, "check_worktree", lambda *_args: None)
    monkeypatch.setattr(publish, "push_branch", lambda *_args, **_more: "")
    subprocess.run(["git", "-C", str(checkout), "checkout", "-qb", "work"], check=True)
    who = ["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgSign=false"]
    new = ["git", "-C", str(checkout), *who, "commit", "-qm", "zero", "--allow-empty"]
    subprocess.run(new, check=True)
    args = json.dumps({"action": "push", "message": "one"})
    item = chat._prepare_tool({"id": "c1", "function": {"name": "publish_work", "arguments": args}})
    said = item["execute"](item)[1]
    assert said.startswith("Pushed work ("), said
    assert (checkout.parent / "home" / "signed").exists() is (person == "root")


@pytest.mark.parametrize("way", ["publish", "workspace"])
def test_local_steps_ask_no_other_repository(
    tmp_db: Any, tmp_path: Path, asked_for_a_login: Any, way: str
) -> None:
    """Something is missing here, and the settings say where it could come from."""
    asked_for_a_login.knows("global")
    here = tmp_path / "here"
    subprocess.run(["git", "init", "-qb", "main", str(here)], check=True)
    for key, value in (
        ("core.repositoryFormatVersion", "1"),
        ("extensions.partialClone", "origin"),
        ("remote.origin.promisor", "true"),
        ("remote.origin.url", asked_for_a_login.url),
    ):
        subprocess.run(["git", "-C", str(here), "config", key, value], check=True)
    ask = ["cat-file", "-p", "1" * 40]
    with pytest.raises((publish.PublishError, workspace.WorkspaceError)):
        if way == "publish":
            publish._run(["git", *ask], cwd=here, cred=ResolvedCredential("", "", "", "none"))
        else:
            workspace._git(*ask, cwd=here)
    assert not asked_for_a_login.came
    # It would have asked, with the login of the computer.
    env = git_identity.scrubbed_env()
    subprocess.run(["git", *ask], cwd=here, env=env, capture_output=True)
    assert asked_for_a_login.came == {"global"}
