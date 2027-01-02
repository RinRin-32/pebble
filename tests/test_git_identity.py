"""Git identity and push credentials for dispatched coding work.

The interesting tests here are the negative ones. The thing running these git
commands is a coding agent acting on a model's plan, so "which host gets the
operator's token" is not a theoretical question: if the agent adds a remote
pointing somewhere else, the token must not follow it there.
"""

from __future__ import annotations

import pytest

import pebble.core.git_identity as gi

_TOKEN = "SECRET-TOKEN-VALUE-123456"


def _env(monkeypatch: pytest.MonkeyPatch, **over: str) -> dict[str, str]:
    monkeypatch.setenv("PEBBLE_GIT_TOKEN", over.pop("token", _TOKEN))
    monkeypatch.setenv("PEBBLE_GIT_HOST", over.pop("host", "github.com"))
    for k, v in over.items():
        monkeypatch.setenv(k, v)
    return gi.identity_env(gi.instance_credential())


class TestIdentity:
    def test_commits_are_authored_as_a_bot(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Not the operator: `git log` should distinguish agent work from a
        # person's, which is the whole point of a separate identity.
        monkeypatch.delenv("PEBBLE_GIT_AUTHOR_NAME", raising=False)
        monkeypatch.delenv("PEBBLE_GIT_AUTHOR_EMAIL", raising=False)
        env = _env(monkeypatch)
        assert env["GIT_AUTHOR_NAME"] == gi.DEFAULT_AUTHOR_NAME
        assert env["GIT_COMMITTER_NAME"] == gi.DEFAULT_AUTHOR_NAME
        assert env["GIT_AUTHOR_EMAIL"] == env["GIT_COMMITTER_EMAIL"]

    def test_identity_is_overridable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        env = _env(
            monkeypatch,
            PEBBLE_GIT_AUTHOR_NAME="fleet-bot",
            PEBBLE_GIT_AUTHOR_EMAIL="bot@example.com",
        )
        assert env["GIT_AUTHOR_NAME"] == "fleet-bot"
        assert env["GIT_AUTHOR_EMAIL"] == "bot@example.com"


class TestCredentials:
    def test_git_never_gets_a_token(self, monkeypatch: pytest.MonkeyPatch) -> None:
        env = _env(monkeypatch, GH_TOKEN=_TOKEN, GITHUB_TOKEN=_TOKEN)
        assert _TOKEN not in env.values()
        assert not set(gi.CREDENTIAL_VARS) & env.keys()
        # git must fail rather than hang a tool call on a prompt nobody can answer.
        assert env["GIT_TERMINAL_PROMPT"] == "0"

    def test_username_that_goes_with_the_token(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _env(monkeypatch)
        monkeypatch.delenv("PEBBLE_GIT_USER", raising=False)
        assert gi.git_user(gi.instance_credential()) == gi.DEFAULT_USER
        monkeypatch.setenv("PEBBLE_GIT_USER", "oauth2")
        assert gi.git_user(gi.instance_credential()) == "oauth2"
        assert gi.git_user(gi.ResolvedCredential("t", "h", "rin", "user")) == "rin"

    def test_github_token_is_accepted_as_a_fallback(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("PEBBLE_GIT_TOKEN", raising=False)
        monkeypatch.setenv("GITHUB_TOKEN", _TOKEN)
        assert gi.git_token() == _TOKEN


class TestUrlUserinfo:
    """A URL carrying credentials bypasses the proxy entirely.

    Git uses them directly, and bind_repo would have stored them in
    repos.git_url.
    """

    @pytest.mark.parametrize(  # type: ignore[misc]
        "url",
        [
            "https://x-access-token:ghp_abc@github.com/o/r.git",
            "https://ghp_abc@github.com/o/r.git",
            "http://user:pw@example.com/r.git",
            "ssh://git:pw@github.com/o/r.git",
        ],
    )
    def test_credential_bearing_urls_are_detected(self, url: str) -> None:
        assert gi.url_has_userinfo(url) is True

    @pytest.mark.parametrize(  # type: ignore[misc]
        "url",
        [
            "https://github.com/o/r.git",
            "https://github.com/o/r@v2.git",  # @ in the PATH, not the authority
            "https://github.com/search?q=a@b",  # @ in the QUERY
            "https://github.com/o/r.git#frag@ment",
            "",
            "ssh://git@github.com/o/r.git",  # a user name, no secret
            "git@github.com:o/r.git",  # scp syntax carries no userinfo to strip
        ],
    )
    def test_ordinary_urls_are_not_refused(self, url: str) -> None:
        # Over-refusing would block legitimate binds, so the authority is
        # parsed rather than the whole string searched for "@".
        assert gi.url_has_userinfo(url) is False


class TestCredentialFreeEnv:
    """A credential that did not resolve must REMOVE the ambient one."""

    def test_instance_vars_are_stripped(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _env(monkeypatch)
        base = {
            "PATH": "/usr/bin",
            "PEBBLE_GIT_TOKEN": "instance",
            "GH_TOKEN": "instance",
            "GITHUB_TOKEN": "instance",
            "GIT_ASKPASS": "/x/askpass",
        }
        env = gi.identity_env(
            gi.ResolvedCredential(token="", host="github.com", login="", source="none"), base
        )
        for var in gi.CREDENTIAL_VARS:
            assert var not in env
        assert env["PATH"] == "/usr/bin"  # the rest of the environment survives
        assert env["GIT_TERMINAL_PROMPT"] == "0"

    def test_a_resolved_credential_gives_the_name_but_not_the_token(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _env(monkeypatch)
        env = gi.identity_env(
            gi.ResolvedCredential(token="tok", host="github.com", login="rin", source="user"),
            {"PATH": "/usr/bin"},
        )
        assert "tok" not in env.values()
        assert env["GIT_AUTHOR_NAME"] == "rin"  # attributed to the person, not the bot


class TestRedaction:
    def test_token_is_scrubbed_from_output(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _env(monkeypatch)
        assert _TOKEN not in gi.redact(f"remote rejected: {_TOKEN} is invalid")

    def test_no_token_configured_is_a_no_op(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("PEBBLE_GIT_TOKEN", raising=False)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        assert gi.redact("nothing to hide") == "nothing to hide"


class TestTokenIdentification:
    """Who does this token belong to, and how far does it reach?

    Asked at link time so a commit carries the operator's own identity, and so
    the console can say out loud what it was just handed — a classic PAT with
    ``delete_repo`` looks exactly like a scoped one in a password box.
    """

    def test_wide_scopes_are_surfaced(self) -> None:
        scopes = "repo, delete_repo, admin:org, gist, workflow"
        assert gi.wide_scopes(scopes) == [
            "admin:org",
            "delete_repo",
            "workflow",
        ]

    def test_ordinary_scopes_raise_nothing(self) -> None:
        assert gi.wide_scopes("repo, read:user") == []

    def test_fine_grained_tokens_report_no_scopes(self) -> None:
        # GitHub sends the x-oauth-scopes header only for classic PATs, so an
        # empty value is the normal case for the token we recommend.
        assert gi.wide_scopes("") == []

    def test_identification_failure_is_reported_not_raised(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A token that cannot be identified may still push fine; refusing to
        # store it would be worse than not knowing the login.
        def boom(*a: object, **k: object) -> None:
            raise OSError("network down")

        monkeypatch.setattr("urllib.request.urlopen", boom)
        out = gi.identify_token("ghp_whatever")
        assert out["login"] == "" and out["error"]

    def test_the_error_never_quotes_the_token(self) -> None:
        # http.client refuses this header and puts the whole of it into its text.
        out = gi.identify_token("ghp_what\never")
        assert out["error"] == "ValueError from github.com"
