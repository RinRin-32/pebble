"""Let git use a token without seeing it.

Git runs in repositories that agents can edit, next to agents' commands and as
the same user, so a token given to it can be read.  Instead the server listens
on localhost for as long as one operation takes.  Git is told to use that
address for one repository; the server adds the token and passes the request on.

While it is open, another command that finds the address can use it for the
same repository.  It never gets the token, and nothing works after the end.
"""

from __future__ import annotations

import base64
import contextlib
import itertools
import os
import re
import secrets
import tempfile
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import httpx

from pebble.core.git_identity import (
    ResolvedCredential,
    git_user,
    identity_env,
    redact_credential,
    url_has_userinfo,
    without_computers_login,
)
from pebble.core.log import get_logger

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

log = get_logger(__name__)

_FETCH = "git-upload-pack"
_PUSH = "git-receive-pack"
_CHUNK = 64 * 1024
_TIMEOUT = httpx.Timeout(300, connect=30)
#: The only headers passed on, each way.
_REQUEST_HEADERS = ("Accept", "Content-Type", "Content-Encoding", "Git-Protocol", "User-Agent")
_RESPONSE_HEADERS = ("Content-Type", "Content-Encoding", "Cache-Control")
#: Rest of the name when git asks for a repository whose name starts with ours.
_LONGER_NAME = re.compile(r"([A-Za-z0-9._~-]+)(/info/refs\?service=git-[a-z]+-pack)")
_NO_COMMIT = re.compile(rb"0+")
#: An address of this proxy.  ``git pull`` writes it into merge messages.
ADDRESS = re.compile(r"http://127\.0\.0\.1:\d+/[A-Za-z0-9_-]{43}/repo")
_REPO_PATH = re.compile(r"(?:/[A-Za-z0-9._~-]+){2,}")


@dataclass(frozen=True)
class GitAccess:
    #: Environment for git, or for a program that runs git.
    env: dict[str, str]
    #: Puts the real address back into output and removes the token.
    clean: Callable[[str], str]
    #: Whether a push went through here; None without a credential.
    pushed: Callable[[], bool | None] = lambda: None


def repo_base(url: str, host: str) -> str:
    """``https://host/owner/name`` for a repository on *host*, else ""."""
    parts = urlsplit((url or "").strip())
    path = parts.path.rstrip("/").removesuffix(".git")
    if (
        parts.scheme != "https"
        or url_has_userinfo(url)
        or parts.netloc.lower() != host.lower()
        or parts.query
        or parts.fragment
        or not _REPO_PATH.fullmatch(path)
        or {".", ".."} & set(path.split("/"))
    ):
        return ""
    return f"https://{parts.netloc}{path}"


def _client() -> httpx.Client:
    return httpx.Client(timeout=_TIMEOUT, follow_redirects=False)


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self, base: str, cred: ResolvedCredential, *, push: bool, only_branch: str = ""
    ) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.prefix = f"/{secrets.token_urlsafe(32)}/repo"
        #: ``base`` moves with a renamed repository, ``asked`` is what git was told.
        self.base = self.asked = base
        self.only_ref = f"refs/heads/{only_branch}".encode() if only_branch else b""
        self.pushed = False
        self.token_refused = False
        self.services = (_FETCH, _PUSH) if push else (_FETCH,)
        self.closed = threading.Event()
        login = f"{git_user(cred)}:{cred.token}".encode()
        self.authorization = "Basic " + base64.b64encode(login).decode()
        self.client = _client()

    def handle_error(self, request: object, client_address: object) -> None:
        """A client that went away, mostly.  The default prints a traceback."""
        log.debug("git_proxy.request_failed", exc_info=True)

    @property
    def address(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}{self.prefix}"


class _Handler(BaseHTTPRequestHandler):
    server: _Server
    protocol_version = "HTTP/1.1"
    timeout = 300

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        """Nothing: the path holds the secret address."""

    def do_GET(self) -> None:  # noqa: N802
        self._pass_on()

    def do_POST(self) -> None:  # noqa: N802
        self._pass_on()

    def _refuse(self, status: int, why: str) -> None:
        body = f"{why}\n".encode()
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _target(self) -> str:
        """What git asks for inside the repository, "" if not allowed."""
        prefix = self.server.prefix.encode()
        path = self.path.encode()
        if not secrets.compare_digest(path[: len(prefix)], prefix):
            return ""
        rest = path[len(prefix) :].decode()
        for service in self.server.services:
            wanted = f"/info/refs?service={service}" if self.command == "GET" else f"/{service}"
            if rest in (wanted, f".git{wanted}"):
                return rest
        return ""

    def _longer_name(self) -> str:
        """Real address if git wants a repository whose name starts with ours.

        ``insteadOf`` compares beginnings, so ``owner/name-tools`` ends up here
        when ``owner/name`` is the repository.  It is none of our business.
        """
        prefix = self.server.prefix
        if self.command != "GET" or not self.path.startswith(prefix):
            return ""
        found = _LONGER_NAME.fullmatch(self.path[len(prefix) :])
        if not found:
            return ""
        host = urlsplit(self.server.asked).netloc
        other = self.server.asked + found[1]
        return other + found[2] if repo_base(other, host) else ""

    def _allowed_push(self, body: Iterator[bytes]) -> bytes:
        """The start of a push that changes the approved branch only.

        Raises PermissionError for any other.  See gitprotocol-pack(5): lines
        of "old new ref", each with its length in front, up to "0000".
        """
        data = b""
        at = 0
        while True:
            while len(data) < at + 4 or len(data) < at + int(data[at : at + 4], 16):
                more = next(body, b"")
                if not more or at > _CHUNK:
                    raise PermissionError
                data += more
            size = int(data[at : at + 4], 16)
            if size == 0:  # git first sends nothing but this, to try the login
                return data
            line = data[at + 4 : at + size].split(b"\0")[0].rstrip(b"\n").split(b" ")
            if len(line) != 3 or line[2] != self.server.only_ref or _NO_COMMIT.fullmatch(line[1]):
                raise PermissionError
            at += size

    def _body(self) -> Iterator[bytes]:
        if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
            while size := int(self.rfile.readline(100).split(b";")[0], 16):
                yield from self._read(size)
                self.rfile.readline(10)
            self.rfile.readline(10)
        else:
            yield from self._read(int(self.headers.get("Content-Length") or 0))

    def _read(self, size: int) -> Iterator[bytes]:
        while size > 0:
            data = self.rfile.read(min(size, _CHUNK))
            if not data or self.server.closed.is_set():
                raise ConnectionError("request ended early")
            size -= len(data)
            yield data

    def _send(
        self, target: str, body: Iterator[bytes] | None = None
    ) -> contextlib.AbstractContextManager[httpx.Response]:
        headers = {n: v for n in _REQUEST_HEADERS if (v := self.headers.get(n))}
        # A public repository can be read without a token that has expired.
        if not self.server.token_refused or _PUSH in target:
            headers["Authorization"] = self.server.authorization
        # Passed through as it comes, so do not ask for more than git did.
        headers["Accept-Encoding"] = self.headers.get("Accept-Encoding") or "identity"
        return self.server.client.stream(
            self.command,
            self.server.base + target,
            headers=headers,
            content=body,
        )

    def _moved(self, response: httpx.Response, target: str) -> str:
        """New base of a renamed repository, if it is on the same host."""
        to = response.headers.get("Location", "")
        path = target.removeprefix(".git")
        if self.command != "GET" or not response.is_redirect or not to.endswith(path):
            return ""
        return repo_base(to.removesuffix(path), urlsplit(self.server.base).netloc)

    def _pass_on(self) -> None:
        target = self._target()
        if not target and (other := self._longer_name()):
            self.close_connection = True
            self.send_response(302)
            self.send_header("Location", other)
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "close")
            self.end_headers()
            return
        if not target or self.server.closed.is_set():
            self._refuse(403, "pebble: only the repository of this operation is available")
            return
        started = False
        try:
            body = self._body() if self.command == "POST" else None
            pushing = body is not None and _PUSH in target
            changes = pushing
            if body is not None and pushing and self.server.only_ref:
                try:
                    start = self._allowed_push(body)
                except (PermissionError, ValueError):
                    self._refuse(403, "pebble: only the approved branch can be pushed")
                    return
                changes = start != b"0000"
                body = itertools.chain([start], body)
            with self._send(target, body) as response:
                moved = self._moved(response, target)
                again = (
                    response.status_code == 401
                    and self.command == "GET"
                    and _PUSH not in target
                    and not self.server.token_refused
                )
                if not moved and not again:
                    started = True
                    if changes and response.is_success:
                        self.server.pushed = True
                    self._answer(response)
            if again:
                self.server.token_refused = True
                log.info("git_proxy.token_refused", repo=self.server.base)
                with self._send(target) as response:
                    moved = self._moved(response, target)
                    if not moved:
                        started = True
                        self._answer(response)
            if moved:
                self.server.base = moved
                with self._send(target) as response:
                    started = True
                    self._answer(response)
        except (httpx.HTTPError, OSError, ValueError) as exc:
            self.close_connection = True
            log.debug("git_proxy.failed", error=type(exc).__name__)
            if not started:
                with contextlib.suppress(OSError):
                    self._refuse(502, "pebble: the git host could not be reached")

    def _answer(self, response: httpx.Response) -> None:
        if response.status_code == 401:
            # Git would ask for a password for this address.
            self._refuse(403, "pebble: the git host did not accept the token")
            return
        if response.is_redirect:
            self._refuse(502, "pebble: the git host sent a redirect")
            return
        self.close_connection = True
        self.send_response(response.status_code)
        for name in _RESPONSE_HEADERS:
            if value := response.headers.get(name):
                self.send_header(name, value)
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("Connection", "close")
        self.end_headers()
        for data in response.iter_raw():
            if self.server.closed.is_set():
                raise ConnectionError("operation is over")
            self.wfile.write(b"%x\r\n%b\r\n" % (len(data), data))
        self.wfile.write(b"0\r\n\r\n")


def _config_file(address: str, base: str) -> str:
    """Git config that sends *base* to *address*, after the person's own config.

    A file, because agent CLIs may drop variables with KEY in their name, which
    git's other way (``GIT_CONFIG_KEY_0``) needs.
    """
    fd, path = tempfile.mkstemp(prefix="pebble-git-", suffix=".config")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(
            "[include]\n\tpath = ~/.config/git/config\n\tpath = ~/.gitconfig\n"
            f'[url "{address}"]\n\tinsteadOf = {base}\n'
        )
    return path


@contextlib.contextmanager
def git_access(
    cred: ResolvedCredential,
    repo_url: str,
    *,
    push: bool = False,
    only_branch: str = "",
    base_env: dict[str, str] | None = None,
    computers_login: bool = False,
    local: bool = False,
) -> Iterator[GitAccess]:
    """Environment in which git can reach *repo_url* as *cred*.

    With *push* it may also push, with *only_branch* nothing but that branch.

    Without a credential, or for a repository on another host, git runs without
    one: public repositories work, private ones fail.  Only with *computers_login* may it
    then find a login of the computer itself, for an administrator or whoever is at it.

    *local* is for work that needs no other repository.  Git then does not fetch what is
    missing from the address in the repository's settings, which agents can edit.
    """
    env = identity_env(cred, base_env)
    if local:
        env["GIT_ALLOW_PROTOCOL"] = "none"
    base = repo_base(repo_url, cred.host) if cred.ok else ""
    if not base:
        if not computers_login:
            env = without_computers_login(env)
        yield GitAccess(env, lambda text: redact_credential(text, cred))
        return

    server = _Server(base, cred, push=push, only_branch=only_branch)
    config = ""
    try:
        config = _config_file(server.address, base)
        env["GIT_CONFIG_GLOBAL"] = config
        # A proxy for the outside must not be asked for localhost.
        for name in ("no_proxy", "NO_PROXY"):
            env[name] = ",".join(filter(None, (env.get(name), "127.0.0.1")))
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        thread.start()
        address = server.address
        try:
            yield GitAccess(
                env,
                lambda text: redact_credential(text.replace(address, base), cred),
                lambda: server.pushed,
            )
        finally:
            server.closed.set()
            server.shutdown()
            thread.join()
    finally:
        server.server_close()
        server.client.close()
        if config:
            with contextlib.suppress(OSError):
                os.unlink(config)
