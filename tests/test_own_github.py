"""A person links their own GitHub token, and nobody else's."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from cryptography.fernet import Fernet
from starlette.routing import Mount, Route
from starlette.testclient import TestClient

import pebble.core.git_identity as gi
from pebble.console import server as console
from pebble.core.auth import JWT_AUD_CONSOLE, create_jwt
from pebble.core.secret_cipher import decrypt
from pebble.core.storage._sqlite import SQLiteBackend

_SECRET = "own-github-test-secret-0123456789abcdef"
_URL = "/v1/api/github"
_GOOD = "ghp_good_token_1234"


@pytest.fixture
def storage(tmp_path: Any) -> SQLiteBackend:
    backend = SQLiteBackend(str(tmp_path / "test.db"))
    for name in ("ann", "ben"):
        backend.create_user(f"u-{name}", name, name.title(), "hash")
    return backend


@pytest.fixture
def app(storage: SQLiteBackend, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("PEBBLE_SECRET_KEY", Fernet.generate_key().decode())
    asked: list[str] = []

    def identify(token: str, host: str) -> dict[str, str]:
        asked.append(host)
        if "bad" in token:
            return {"login": "", "scopes": "", "error": f"401 from {host}"}
        if "down" in token:
            return {"login": "", "scopes": "", "error": "timed out"}
        scopes = "repo,delete_repo" if "wide" in token else "repo"
        return {"login": "octo", "scopes": scopes, "error": ""}

    monkeypatch.setattr(gi, "identify_token", identify)
    app = console.create_app(collector=MagicMock(), jwt_secret=_SECRET, auth_storage=storage)
    app.state.asked_hosts = asked
    return app


def _client(
    app: Any,
    user: str = "u-ben",
    source: str = "password",
    scopes: tuple[str, ...] = ("read", "write"),
) -> TestClient:
    token = create_jwt(
        user,
        frozenset(scopes),
        source,
        _SECRET,
        audience=JWT_AUD_CONSOLE,
        permissions=frozenset(scopes),
    )
    return TestClient(app, headers={"Authorization": f"Bearer {token}"})


def test_link_look_and_unlink(app: Any, storage: SQLiteBackend) -> None:
    ben = _client(app)
    assert ben.get(_URL).json()["linked"] is False

    saved = ben.put(_URL, json={"token": _GOOD})
    assert saved.status_code == 200
    seen = ben.get(_URL)
    assert seen.json()["linked"] and seen.json()["login"] == "octo"
    assert seen.json()["hint"] == "1234"
    assert _GOOD not in saved.text + seen.text
    assert decrypt(storage.get_user_git_credential("u-ben")["token_ct"]) == _GOOD

    assert ben.delete(_URL).json() == {"linked": False, "removed": True}
    assert storage.get_user_git_credential("u-ben") is None
    events = storage.list_audit_events(limit=10)
    assert {e["action"] for e in events} == {"user.git.linked", "user.git.unlinked"}
    assert all(e["user_id"] == e["resource_id"] == "u-ben" for e in events)
    assert _GOOD not in str(events)


def test_only_ever_the_callers_own(app: Any, storage: SQLiteBackend) -> None:
    _client(app, "u-ann").put(_URL, json={"token": _GOOD})
    ben = _client(app)
    assert ben.get(_URL, params={"user_id": "u-ann"}).json()["linked"] is False
    ben.put(_URL, json={"token": "ghp_of_ben_5678", "user_id": "u-ann"})
    ben.request("DELETE", _URL, json={"user_id": "u-ann"})
    assert storage.get_user_git_credential("u-ben") is None
    assert decrypt(storage.get_user_git_credential("u-ann")["token_ct"]) == _GOOD


def test_the_caller_chooses_neither_host_nor_name(app: Any, storage: SQLiteBackend) -> None:
    ben = _client(app)
    ben.put(_URL, json={"token": _GOOD, "host": "inside.example", "login": "somebody"})
    assert app.state.asked_hosts == ["github.com"]
    row = storage.get_user_git_credential("u-ben")
    assert (row["host"], row["login"]) == ("github.com", "octo")


def test_a_host_an_admin_set_is_kept(app: Any, storage: SQLiteBackend) -> None:
    storage.set_user_git_credential("u-ben", token_ct=b"x", host="git.example", login="b")
    _client(app).put(_URL, json={"token": _GOOD})
    assert app.state.asked_hosts == ["git.example"]


@pytest.mark.parametrize(
    "token",
    [
        "",
        "ghp_bad_9999",
        "ghp_wide_9999",
        "ghp_a b",
        "ghp_a\nb",
        "ghp_a\x00b",
        "ghp_\u201cab",
        "ghp_\u200bab",
    ],
)
def test_a_refused_token_leaves_the_old_one(app: Any, storage: SQLiteBackend, token: str) -> None:
    ben = _client(app)
    ben.put(_URL, json={"token": _GOOD})
    assert ben.put(_URL, json={"token": token}).status_code in (400, 409)
    assert decrypt(storage.get_user_git_credential("u-ben")["token_ct"]) == _GOOD


def test_a_far_reaching_token_after_a_yes(app: Any, storage: SQLiteBackend) -> None:
    ben = _client(app)
    refused = ben.put(_URL, json={"token": "ghp_wide_9999"})
    assert refused.json()["wide_scopes"] == ["delete_repo"]
    body = {"token": "ghp_wide_9999", "accept_wide_scopes": True}
    assert ben.put(_URL, json=body).status_code == 200


def test_github_out_of_reach_still_saves(app: Any) -> None:
    saved = _client(app).put(_URL, json={"token": "ghp_down_9999"}).json()
    assert saved["linked"] and not saved["identified"]


@pytest.mark.parametrize("method", ["GET", "PUT", "DELETE"])
@pytest.mark.parametrize(
    ("source", "scopes"),
    [
        ("database", ("read", "write")),  # an API token
        ("coordinator", ("read", "write")),
        ("console", ("read", "write", "service")),
        ("password", ("read", "write", "service")),
        ("", ("read", "write")),
    ],
)
def test_only_for_a_person_who_signed_in(
    app: Any, storage: SQLiteBackend, method: str, source: str, scopes: tuple[str, ...]
) -> None:
    _client(app).put(_URL, json={"token": _GOOD})
    other = _client(app, source=source, scopes=scopes)
    assert other.request(method, _URL, json={"token": "ghp_new_0000"}).status_code == 403
    assert decrypt(storage.get_user_git_credential("u-ben")["token_ct"]) == _GOOD


def test_reading_rights_are_not_enough_to_change_it(app: Any) -> None:
    reader = _client(app, scopes=("read",))
    assert reader.get(_URL).status_code == 200
    assert reader.put(_URL, json={"token": _GOOD}).status_code == 403
    assert reader.delete(_URL).status_code == 403


def test_nobody_without_a_login(app: Any) -> None:
    assert TestClient(app).get(_URL).status_code == 401


def _routes(routes: Any, prefix: str = "") -> Any:
    for route in routes:
        if isinstance(route, Mount):
            yield from _routes(route.routes or [], prefix + route.path)
        elif isinstance(route, Route):
            for method in sorted((route.methods or {"GET"}) - {"HEAD"}):
                yield method, prefix + route.path


def test_every_admin_route_refuses_a_person_without_admin_rights(app: Any) -> None:
    """The settings page hides the administration; this is what protects it."""
    person = _client(app, scopes=("read", "write", "approve"))
    person = TestClient(app, headers=person.headers, raise_server_exceptions=False)
    admin = [(m, p) for m, p in _routes(app.routes) if "/admin/" in p]
    assert len(admin) > 100
    let_in = []
    for method, path in admin:
        url = "/".join("x" if part.startswith("{") else part for part in path.split("/"))
        status = person.request(method, url, json=None if method == "GET" else {}).status_code
        if status != 403:
            let_in.append((method, path, status))
    assert let_in == []
