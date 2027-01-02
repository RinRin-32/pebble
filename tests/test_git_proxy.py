"""Git reaches the remote with a token that it never sees.

Real git on both sides: the "host" is ``git http-backend`` behind a fake
transport that wants the right token.
"""

from __future__ import annotations

import base64
import os
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from pebble.core import git_proxy, publish, workspace
from pebble.core.git_identity import ResolvedCredential
from pebble.core.git_proxy import git_access, repo_base

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

TOKEN = "github_pat_THE_TOKEN_1234"
CRED = ResolvedCredential(TOKEN, "github.com", "rin", "user")
URL = "https://github.com/rin/private.git"


def _run(*args: str, cwd: Path) -> str:
    who = ["-c", "user.name=t", "-c", "user.email=t@t"]
    return subprocess.run(
        ["git", *who, *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


class Host:
    """github.com with one private repository."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.name = "/rin/private"
        self.repo = root / "private.git"
        self.requests: list[httpx.Request] = []
        self.public = False
        self.redirect: Callable[[httpx.Request], str] = lambda _: ""
        _run("init", "-q", "--bare", "-b", "main", str(self.repo), cwd=root)
        _run("config", "http.receivepack", "true", cwd=self.repo)
        seed = root / "seed"
        _run("clone", "-q", str(self.repo), str(seed), cwd=root)
        (seed / "a.txt").write_text("private text\n")
        _run("add", ".", cwd=seed)
        _run("commit", "-qm", "one", cwd=seed)
        _run("push", "-q", "origin", "HEAD:main", cwd=seed)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = request.read()
        self.requests.append(request)
        assert request.url.scheme == "https" and request.url.host == "github.com"
        if to := self.redirect(request):
            return httpx.Response(301, headers={"Location": to})
        login = base64.b64encode(f"rin:{TOKEN}".encode()).decode()
        given = request.headers.get("Authorization")
        reading = self.public and "receive-pack" not in str(request.url)
        if given != f"Basic {login}" and not (reading and given is None):
            return httpx.Response(401, headers={"WWW-Authenticate": 'Basic realm="x"'})
        path = request.url.path.replace(".git/", "/", 1)
        if not path.startswith(self.name + "/"):
            return httpx.Response(404)
        proc = subprocess.run(
            ["git", "http-backend"],
            input=body,
            capture_output=True,
            check=True,
            env={
                "PATH": os.environ["PATH"],
                "GIT_PROJECT_ROOT": str(self.root),
                "GIT_HTTP_EXPORT_ALL": "1",
                "PATH_INFO": "/private.git" + path.removeprefix(self.name),
                "QUERY_STRING": request.url.query.decode(),
                "REQUEST_METHOD": request.method,
                "CONTENT_TYPE": request.headers.get("Content-Type", ""),
                "CONTENT_LENGTH": str(len(body)),
                "HTTP_CONTENT_ENCODING": request.headers.get("Content-Encoding", ""),
                "GIT_PROTOCOL": request.headers.get("Git-Protocol", ""),
                "REMOTE_USER": "rin",
            },
        )
        head, _, content = proc.stdout.partition(b"\r\n\r\n")
        headers = dict(ln.split(": ", 1) for ln in head.decode().split("\r\n"))
        status = int(headers.pop("Status", "200").split()[0])
        # An iterator: a real answer is read as it arrives, too.
        return httpx.Response(status, headers=headers, content=iter([content]))


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Host:
    root = tmp_path / "host"
    root.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PEBBLE_WORKSPACE", str(tmp_path / "workspace"))
    host = Host(root)
    monkeypatch.setattr(
        git_proxy, "_client", lambda: httpx.Client(transport=httpx.MockTransport(host))
    )
    return host


@pytest.fixture
def acting(host: Host) -> Iterator[None]:
    token = workspace._git_cred.set(CRED)
    yield
    workspace._git_cred.reset(token)


def _worktree() -> Path:
    workspace.ensure_mirror("r", URL)
    return workspace.create_worktree("r", "ws1").path


def _address(env: dict[str, str]) -> str:
    text = Path(env["GIT_CONFIG_GLOBAL"]).read_text()
    return text.split('[url "')[1].split('"')[0]


def test_clone_and_push_a_private_repo(host: Host, acting: None) -> None:
    wt = _worktree()
    assert (wt / "a.txt").read_text() == "private text\n"
    # More than git sends in one piece, so this is a chunked request.
    (wt / "big.bin").write_bytes(os.urandom(3 * 1024 * 1024))
    publish.commit_all(wt, CRED, "work")
    branch = publish.current_branch(wt, CRED)
    publish.push_branch(wt, CRED, branch, URL)
    assert _run("rev-parse", branch, cwd=host.repo) == _run("rev-parse", "HEAD", cwd=wt)
    assert any(r.headers.get("Transfer-Encoding") == "chunked" for r in host.requests)
    # The next fetch goes to the real address, not to a proxy that is gone.
    assert _run("remote", "get-url", "origin", cwd=wt) == URL
    workspace.ensure_mirror("r", URL)


def test_programs_started_by_the_repo_do_not_see_the_token(
    host: Host, acting: None, tmp_path: Path
) -> None:
    wt = _worktree()
    seen = tmp_path / "seen"
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "pre-push").write_text(
        f'#!/bin/sh\nenv > "{seen}"; cat "$GIT_CONFIG_GLOBAL" >> "{seen}"\n'
    )
    (hooks / "pre-push").chmod(0o755)
    _run("config", "core.hooksPath", str(hooks), cwd=wt)
    # pebble's own push starts none of them ...
    publish.push_branch(wt, CRED, "pebble/ws1", URL)
    assert not seen.exists()
    # ... and a coding agent's push does, with nothing to find.
    _run("commit", "-qm", "more", "--allow-empty", cwd=wt)
    with git_access(CRED, URL, push=True) as access:
        subprocess.run(
            ["git", "push", "-q", "origin", "pebble/ws1"], cwd=wt, env=access.env, check=True
        )
    text = seen.read_text()
    assert "insteadOf" in text
    assert TOKEN not in text
    assert base64.b64encode(f"rin:{TOKEN}".encode()).decode() not in text


def test_the_credential_does_not_follow_an_edited_remote(host: Host, acting: None) -> None:
    wt = _worktree()
    before = len(host.requests)
    with git_access(CRED, URL, push=True) as access:
        _run("config", "remote.origin.url", "https://github.invalid/rin/private.git", cwd=wt)
        proc = subprocess.run(["git", "ls-remote"], cwd=wt, env=access.env, capture_output=True)
    assert proc.returncode != 0
    assert len(host.requests) == before


def test_own_git_config_still_counts(host: Host) -> None:
    (Path(os.environ["HOME"]) / ".gitconfig").write_text("[alias]\n\tmine = version\n")
    with git_access(CRED, URL) as access:
        out = subprocess.run(["git", "mine"], env=access.env, capture_output=True, text=True)
    assert out.stdout.startswith("git version")


class TestWhatTheAddressAllows:
    def test_only_git_for_this_repo(self, host: Host) -> None:
        info = "/info/refs?service=git-upload-pack"
        with git_access(CRED, URL) as access:
            address = _address(access.env)
            assert httpx.get(address + info).status_code == 200
            assert httpx.get(address + ".git" + info).status_code == 200
            before = len(host.requests)
            for path in (
                "",
                "/settings",
                "/../other" + info,
                "/%2e%2e/other" + info,
                info + "&x=1",
                "/info/refs?service=git-receive-pack",  # not opened for pushing
            ):
                assert httpx.get(address + path).status_code == 403, path
            assert httpx.post(address + "/git-receive-pack").status_code == 403
            root = address.split("/", 3)
            assert httpx.get(f"http://{root[2]}/guess/repo{info}").status_code == 403
            guess = address.replace(root[3], "A" * 43 + "/repo")
            assert len(guess) == len(address)
            assert httpx.get(guess + info).status_code == 403
            assert httpx.get(f"http://{root[2]}/{info}").status_code == 403
            assert len(host.requests) == before

    def test_nothing_afterwards(self, host: Host) -> None:
        with git_access(CRED, URL) as access:
            address = _address(access.env)
            config = Path(access.env["GIT_CONFIG_GLOBAL"])
        assert not config.exists()
        with pytest.raises(httpx.TransportError):
            httpx.get(address + "/info/refs?service=git-upload-pack")

    def test_a_running_transfer_ends_with_the_operation(self, host: Host) -> None:
        gate = threading.Event()

        class Slow(httpx.SyncByteStream):
            def __iter__(self) -> Iterator[bytes]:
                yield b"first"
                gate.wait(5)
                yield b"second"

        host_client = httpx.Client(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=Slow()))
        )
        with pytest.MonkeyPatch.context() as m:
            m.setattr(git_proxy, "_client", lambda: host_client)
            access_cm = git_access(CRED, URL)
            access = access_cm.__enter__()
        url = _address(access.env) + "/info/refs?service=git-upload-pack"
        with httpx.stream("GET", url) as response:
            chunks = response.iter_raw()
            assert next(chunks) == b"first"
            access_cm.__exit__(None, None, None)
            gate.set()
            with pytest.raises(httpx.TransportError):
                next(chunks)

    def test_other_hosts_get_no_proxy(self) -> None:
        with git_access(CRED, "https://example.com/rin/private.git") as access:
            assert access.env["GIT_CONFIG_GLOBAL"] == os.devnull
            assert TOKEN not in access.env.values()

    def test_only_this_computer_can_reach_it(self) -> None:
        server = git_proxy._Server("https://github.com/rin/private", CRED, push=False)
        try:
            assert server.server_address[0] == "127.0.0.1"
        finally:
            server.server_close()

    def test_a_proxy_for_the_outside_is_not_asked(self, host: Host) -> None:
        proxy = {"http_proxy": "http://127.0.0.1:9", "no_proxy": "intern.example"}
        with git_access(CRED, URL, base_env={**os.environ, **proxy}) as access:
            assert access.env["no_proxy"].split(",")[0] == "intern.example"
            subprocess.run(
                ["git", "ls-remote", URL], env=access.env, check=True, capture_output=True
            )

    def test_a_repo_whose_name_starts_the_same(self, host: Host) -> None:
        info = "/info/refs?service=git-upload-pack"
        with git_access(CRED, URL) as access:
            address = _address(access.env)
            for rest in ("-tools", "-tools.git", "2"):
                r = httpx.get(address + rest + info)
                assert r.status_code == 302
                assert r.headers["Location"] == URL.removesuffix(".git") + rest + info
                assert TOKEN not in str(r.headers)
            assert httpx.post(address + "-tools/git-upload-pack").status_code == 403
        assert not host.requests


class TestOnlyTheApprovedBranch:
    def _push(self, wt: Path, *refs: str) -> subprocess.CompletedProcess[str]:
        with git_access(CRED, URL, push=True, only_branch="pebble/ws1") as access:
            return subprocess.run(
                ["git", "push", URL, *refs], cwd=wt, env=access.env, capture_output=True, text=True
            )

    def test_others_are_refused(self, host: Host, acting: None) -> None:
        wt = _worktree()
        _run("commit", "-qm", "work", "--allow-empty", cwd=wt)
        before = _run("for-each-ref", cwd=host.repo)
        for refs in (
            ("HEAD:refs/heads/main",),
            ("HEAD:refs/heads/pebble/ws1", "HEAD:refs/heads/main"),
            ("HEAD:refs/tags/pebble/ws1",),
            (":refs/heads/main",),
        ):
            proc = self._push(wt, *refs)
            assert proc.returncode != 0, refs
            assert _run("for-each-ref", cwd=host.repo) == before
        assert self._push(wt, "HEAD:refs/heads/pebble/ws1").returncode == 0
        assert self._push(wt, ":refs/heads/pebble/ws1").returncode != 0

    @pytest.mark.parametrize("body", [b"", b"00", b"zzzz", b"0001", b"-001", b"ffff" + b"a" * 9])
    def test_broken_requests_are_refused(self, host: Host, body: bytes) -> None:
        with git_access(CRED, URL, push=True, only_branch="pebble/ws1") as access:
            r = httpx.post(_address(access.env) + "/git-receive-pack", content=body)
        assert r.status_code == 403 and not host.requests


class TestPublish:
    def test_a_pushurl_in_the_worktree_is_not_used(
        self, host: Host, acting: None, tmp_path: Path
    ) -> None:
        wt = _worktree()
        other = tmp_path / "other.git"
        _run("init", "-q", "--bare", str(other), cwd=tmp_path)
        _run("config", "remote.origin.pushurl", str(other), cwd=wt)
        _run("commit", "-qm", "work", "--allow-empty", cwd=wt)
        publish.push_branch(wt, CRED, "pebble/ws1", URL)
        assert _run("rev-parse", "pebble/ws1", cwd=host.repo) == _run("rev-parse", "HEAD", cwd=wt)
        assert not _run("for-each-ref", cwd=other)
        publish.push_branch(wt, CRED, "pebble/ws1", URL)  # nothing new is not an error

    def test_a_push_that_went_elsewhere_is_not_a_success(
        self, host: Host, acting: None, tmp_path: Path
    ) -> None:
        wt = _worktree()
        other = tmp_path / "other.git"
        _run("init", "-q", "--bare", str(other), cwd=tmp_path)
        _run("config", f"url.{other}.pushInsteadOf", URL, cwd=wt)
        with pytest.raises(publish.PublishError, match="nothing reached"):
            publish.push_branch(wt, CRED, "pebble/ws1", URL)

    def test_a_merge_message_with_our_address(self, host: Host, acting: None) -> None:
        wt = _worktree()
        _run("commit", "-qm", "work", "--allow-empty", cwd=wt)
        _run("commit", "-qm", "two", "--allow-empty", cwd=host.root / "seed")
        _run("push", "-q", "origin", "HEAD:main", cwd=host.root / "seed")

        def agent(*args: str) -> None:
            who = ["-c", "user.name=t", "-c", "user.email=t@t"]
            with git_access(CRED, URL, push=True) as access:
                subprocess.run(["git", *who, *args], cwd=wt, env=access.env, check=True)

        agent("pull", "-q", "--no-rebase", "--no-edit", "origin", "main")
        assert "127.0.0.1" in _run("log", "-1", "--format=%B", cwd=wt)
        with pytest.raises(publish.PublishError, match="git commit --amend") as err:
            publish.push_branch(wt, CRED, "pebble/ws1", URL)
        assert "127.0.0.1" not in str(err.value)
        assert not _run("branch", "--list", "pebble/ws1", cwd=host.repo)

        # The way the note to the agent describes.
        _run("reset", "-q", "--hard", "HEAD~1", cwd=wt)
        agent("fetch", "-q", "origin")
        agent("merge", "-q", "--no-edit", "origin/main")
        publish.push_branch(wt, CRED, "pebble/ws1", URL)

    def test_only_that_branch_while_it_publishes(
        self, host: Host, acting: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        wt = _worktree()
        _run("commit", "-qm", "work", "--allow-empty", cwd=wt)
        before = _run("rev-parse", "main", cwd=host.repo)
        others: list[int] = []

        def run(args: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
            if "push" in args:  # another command that found the address
                other = ["git", "push", URL, "HEAD:refs/heads/main"]
                others.append(subprocess.run(other, **kw).returncode)
            return subprocess.run(args, **kw)

        monkeypatch.setattr(publish, "subprocess", SimpleNamespace(run=run))
        publish.push_branch(wt, CRED, "pebble/ws1", URL)
        assert others and others[0] != 0
        assert _run("rev-parse", "main", cwd=host.repo) == before

    def test_tags_are_left_out(self, host: Host, acting: None) -> None:
        wt = _worktree()
        _run("config", "push.followTags", "true", cwd=wt)
        _run("commit", "-qm", "work", "--allow-empty", cwd=wt)
        _run("tag", "-a", "v1", "-m", "v1", cwd=wt)
        publish.push_branch(wt, CRED, "pebble/ws1", URL)
        assert _run("tag", cwd=host.repo) == ""

    def test_missing_older_commits_are_named(self, host: Host, acting: None) -> None:
        wt = _worktree()
        _run("commit", "-qm", "two", "--allow-empty", cwd=host.root / "seed")
        _run("push", "-q", "origin", "HEAD:main", cwd=host.root / "seed")
        with git_access(CRED, URL) as access:
            fetch = ["git", "fetch", "-q", "--depth", "1", "origin", "main"]
            subprocess.run(fetch, cwd=wt, env=access.env, check=True)
        with pytest.raises(publish.PublishError, match="--unshallow"):
            publish.push_branch(wt, CRED, "pebble/ws1", URL)


class TestExpiredToken:
    BAD = ResolvedCredential("github_pat_OLD_TOKEN_12", "github.com", "rin", "user")

    def test_public_repos_still_work(self, host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
        host.public = True
        token = workspace._git_cred.set(self.BAD)
        try:
            wt = _worktree()
        finally:
            workspace._git_cred.reset(token)
        assert (wt / "a.txt").exists()
        with pytest.raises(publish.PublishError, match="did not accept the token"):
            publish.push_branch(wt, self.BAD, "pebble/ws1", URL)

    def test_an_old_copy_is_mentioned(self, host: Host, acting: None) -> None:
        notes: list[str] = []
        workspace.ensure_mirror("r", URL, notes)
        assert notes == []
        token = workspace._git_cred.set(self.BAD)
        try:
            with pytest.raises(workspace.WorkspaceError, match="your login cannot read"):
                workspace.ensure_mirror("r", URL, notes)
            assert notes == []
            workspace.ensure_mirror("r", URL, notes, older_copy=True)
        finally:
            workspace._git_cred.reset(token)
        assert "older copy" in notes[0] and "OLD_TOKEN" not in notes[0]


class TestRedirects:
    def test_renamed_repo(self, host: Host) -> None:
        host.name = "/rin/renamed"

        def redirect(request: httpx.Request) -> str:
            url = str(request.url)
            return "" if "/renamed" in url else url.replace("/private", "/renamed")

        host.redirect = redirect
        assert workspace_clone().is_dir()

    def test_not_to_another_host(self, host: Host) -> None:
        host.redirect = lambda r: str(r.url).replace("github.com", "github.com.evil.net")
        with pytest.raises(workspace.WorkspaceError):
            workspace_clone()
        assert {r.url.host for r in host.requests} == {"github.com"}


def workspace_clone() -> Path:
    token = workspace._git_cred.set(CRED)
    try:
        return workspace.ensure_mirror("r", URL)
    finally:
        workspace._git_cred.reset(token)


def test_refused_token_fails_with_the_real_address(host: Host) -> None:
    bad = ResolvedCredential("github_pat_OLD_TOKEN_12", "github.com", "rin", "user")
    token = workspace._git_cred.set(bad)
    try:
        with pytest.raises(workspace.WorkspaceError) as err:
            workspace.ensure_mirror("r", URL)
    finally:
        workspace._git_cred.reset(token)
    assert "github.com/rin/private" in str(err.value)
    assert "127.0.0.1" not in str(err.value) and "OLD_TOKEN" not in str(err.value)


def test_the_token_is_used_in_few_places() -> None:
    """Everything else goes through ``git_access``."""
    package = Path(git_proxy.__file__).parent.parent
    users = {p.name for p in package.rglob("*.py") if "cred.token" in p.read_text("utf-8")}
    assert users == {"git_identity.py", "git_proxy.py", "publish.py"}


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://github.com/o/r.git", "https://github.com/o/r"),
        ("https://github.com/o/r/", "https://github.com/o/r"),
        ("https://GitHub.com/o/r", "https://GitHub.com/o/r"),
        ("http://github.com/o/r", ""),
        ("git://github.com/o/r", ""),
        ("git@github.com:o/r.git", ""),
        ("https://github.com.evil.net/o/r", ""),
        ("https://notgithub.com/o/r", ""),
        ("https://evil.net/github.com/r", ""),
        ("https://evil.net\\@github.com/o/r", ""),
        ("https://u:p@github.com/o/r", ""),
        ("https://github.com:444/o/r", ""),
        ("https://github.com/o", ""),
        ("https://github.com/o/../x", ""),
        ('https://github.com/o/r"]', ""),
        ("https://github.com/o/r\n[core]", ""),
        ("/local/path", ""),
        ("", ""),
    ],
)
def test_repo_base(url: str, expected: str) -> None:
    assert repo_base(url, "github.com") == expected


class TestPullRequest:
    def _open(self, handler: Callable[[httpx.Request], httpx.Response], url: str = URL) -> str:
        return publish.open_pull_request(
            CRED,
            url,
            title="T",
            body="B",
            base="main",
            head="pebble/x",
            transport=httpx.MockTransport(handler),
        )

    def test_opened(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            assert str(request.url) == "https://api.github.com/repos/rin/private/pulls"
            assert request.headers["Authorization"] == f"Bearer {TOKEN}"
            assert b'"head":"pebble/x"' in request.read().replace(b" ", b"").replace(b"\n", b"")
            return httpx.Response(201, json={"html_url": "https://github.com/rin/private/pull/1"})

        assert self._open(handler).endswith("/pull/1")

    def test_one_that_is_open_already(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                return httpx.Response(422, json={"errors": [{"message": "already exists for x"}]})
            assert request.url.params["head"] == "rin:pebble/x"
            return httpx.Response(200, json=[{"html_url": "https://github.com/rin/private/pull/7"}])

        assert self._open(handler).endswith("/pull/7")

    def test_error_does_not_show_the_token(self) -> None:
        with pytest.raises(publish.PublishError) as err:
            self._open(lambda _: httpx.Response(403, text=f"no: {TOKEN}"))
        assert "403" in str(err.value) and TOKEN not in str(err.value)

    def test_other_host_gets_nothing(self) -> None:
        def handler(_: httpx.Request) -> httpx.Response:
            raise AssertionError("must not be asked")

        with pytest.raises(publish.PublishError):
            self._open(handler, "https://evil.net/o/r.git")
