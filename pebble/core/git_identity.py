"""Git identity and push credentials for worktrees and dispatched agents.

Two concerns that are easy to conflate, kept apart here:

**Identity** — who a commit is authored by.  Pebble commits as a bot rather
than as the operator, so ``git log`` distinguishes what an agent did from what
a person did.  Without this, work an agent produced is indistinguishable from
the operator's own commits, which is exactly the attribution you want when
something needs explaining later.

**Credentials** — what may be pushed, and where.  Which token a user's push
spends is decided here (:func:`resolve_for_user`).  Git itself never gets it:
the thing running these commands is a coding agent working from a model's plan,
so :mod:`pebble.core.git_proxy` adds the token on the way to the host, for one
repository.  The token is never written to disk, never put in a remote URL and
never logged.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

from pebble.core.env import scrubbed_env
from pebble.core.log import get_logger

log = get_logger(__name__)

#: Only this host is offered the token.  Overridable for GHE / self-hosted.
DEFAULT_HOST = "github.com"

#: Bot identity.  Deliberately not the operator's name: a commit that pebble
#: made should say so.
DEFAULT_AUTHOR_NAME = "pebble"
DEFAULT_AUTHOR_EMAIL = "pebble@users.noreply.github.com"

#: GitHub accepts any username when the password is a token; this is the
#: conventional placeholder and is what the token's own identity overrides.
DEFAULT_USER = "x-access-token"


def git_token() -> str:
    """The push token, or "" when none is configured.

    ``GITHUB_TOKEN`` is accepted as a fallback because that is the name CI
    systems and the GitHub CLI already use; an operator who exported it should
    not have to learn a second one.
    """
    return (os.environ.get("PEBBLE_GIT_TOKEN") or os.environ.get("GITHUB_TOKEN") or "").strip()


def git_host() -> str:
    return (os.environ.get("PEBBLE_GIT_HOST") or DEFAULT_HOST).strip() or DEFAULT_HOST


def has_push_credentials() -> bool:
    """Whether a push could authenticate at all.

    Callers use this to fail with "no token configured" up front rather than
    letting git fail obscurely halfway through a dispatch.
    """
    return bool(git_token())


def author_identity() -> tuple[str, str]:
    name = (os.environ.get("PEBBLE_GIT_AUTHOR_NAME") or DEFAULT_AUTHOR_NAME).strip()
    email = (os.environ.get("PEBBLE_GIT_AUTHOR_EMAIL") or DEFAULT_AUTHOR_EMAIL).strip()
    return name or DEFAULT_AUTHOR_NAME, email or DEFAULT_AUTHOR_EMAIL


@dataclass(frozen=True)
class ResolvedCredential:
    """Which token a push will use, and where it came from.

    ``source`` is carried so the caller can say so out loud: "pushing as your
    linked GitHub account" and "pushing with the instance token" are different
    enough that a user should not have to guess which happened.
    """

    token: str
    host: str
    login: str
    source: str  # "user" | "instance" | "none"
    #: Why resolution produced nothing, when the cause was a FAULT rather than
    #: an absence — a storage read that failed, a ciphertext that would not
    #: decrypt.  Empty when the user simply has not linked anything.  The two
    #: are reported apart because only one of them is the user's to fix:
    #: telling someone to link a token they already linked sends them after a
    #: configuration that was correct the whole time.
    error: str = ""

    @property
    def ok(self) -> bool:
        return bool(self.token)


def instance_credential() -> ResolvedCredential:
    """The instance's token, for work no user asked for."""
    token = git_token()
    return ResolvedCredential(
        token=token, host=git_host(), login="", source="instance" if token else "none"
    )


def git_user(cred: ResolvedCredential) -> str:
    """Username that goes with the token.  GitHub takes any."""
    configured = "" if cred.source == "user" else os.environ.get("PEBBLE_GIT_USER", "").strip()
    return cred.login or configured or DEFAULT_USER


def resolve_for_user(
    storage: Any, user_id: str, *, may_use_instance: bool = False
) -> ResolvedCredential:
    """Pick the credential a push by *user_id* should use.

    Order, and the reasoning:

    1. **The user's own token.** GitHub's permissions then bound what the push
       can reach, and the commit is attributed to the person who asked for it.
       No pebble-side grant is needed: they are spending their own access.
    2. **The instance token**, only when *may_use_instance* — the caller checks
       the ``code_push`` capability for that. This spends the OPERATOR's
       credential, which is exactly the asymmetry ``code_dispatch`` already
       encodes for agent spend.
    3. **Nothing**, and the caller reports that rather than letting git fail
       with an opaque auth error halfway through.
    """
    fault = ""
    if user_id and storage is not None:
        try:
            row = storage.get_user_git_credential(user_id)
        except Exception:
            log.warning("git.user_credential_read_failed", exc_info=True)
            row = None
            fault = "the credential store could not be read"
        if row and row.get("token_ct"):
            try:
                from pebble.core.secret_cipher import decrypt

                token = decrypt(row["token_ct"])
            except Exception:
                # A key rotated out without re-saving lands here. Fall through
                # to the instance token rather than failing the whole dispatch,
                # but say so in the log — the user's token is now unreadable.
                log.warning("git.user_credential_undecryptable", exc_info=True)
                token = ""
                fault = "the linked credential could not be decrypted (key rotated?)"
            if token:
                return ResolvedCredential(
                    token=token,
                    host=row.get("host") or DEFAULT_HOST,
                    login=row.get("login") or "",
                    source="user",
                )
    if may_use_instance:
        instance = instance_credential()
        if instance.ok:
            return instance
    return ResolvedCredential(token="", host=git_host(), login="", source="none", error=fault)


def url_has_userinfo(url: str) -> bool:
    """Whether *url* carries credentials in its authority.

    ``https://user:token@host/path`` and ``https://token@host/path`` both do.
    ``ssh://git@host/path`` does not: a user name, and ssh logs in with a key.
    Parsed rather than pattern-matched on "@": a path or query can contain one
    (``https://host/a@b``), and treating that as a credential would refuse
    legitimate URLs.  Only the authority — between ``://`` and the first
    ``/``, ``?`` or ``#`` — can hold userinfo.

    Matters because git consumes in-URL credentials directly, so a URL like
    this bypasses every control in :mod:`pebble.core.git_proxy`.
    """
    text = (url or "").strip()
    if "://" not in text:
        return False
    scheme, authority = text.split("://", 1)
    for sep in ("/", "?", "#"):
        authority = authority.split(sep, 1)[0]
    login, at, _ = authority.rpartition("@")
    return bool(at) and (scheme.lower() != "ssh" or ":" in login)


#: Every env var that can hand git or gh a credential.
CREDENTIAL_VARS = (
    "GIT_ASKPASS",
    "SSH_ASKPASS",
    "GIT_CONFIG_PARAMETERS",
    "PEBBLE_GIT_TOKEN",
    "TURNSTONE_GIT_TOKEN",
    "GITHUB_TOKEN",
    "GH_TOKEN",
    "PEBBLE_GIT_HOST",
    "PEBBLE_GIT_USER",
    "GH_HOST",
)


def identity_env(cred: ResolvedCredential, base: dict[str, str] | None = None) -> dict[str, str]:
    """Environment for git: who commits, and no credential at all.

    Use :func:`pebble.core.git_proxy.git_access` for what needs the remote.
    Prompting is off, so git fails fast instead of hanging a tool call on a
    question nobody can see.
    """
    env = dict(base) if base is not None else scrubbed_env()
    for var in CREDENTIAL_VARS:
        env.pop(var, None)
    name, email = author_identity()
    if cred.source == "user" and cred.login:
        # Attribute to the user's own GitHub identity when we know it, so the
        # commit is theirs rather than the bot's.
        name = cred.login
        email = f"{cred.login}@users.noreply.github.com"
    env.update(
        {
            "GIT_AUTHOR_NAME": name,
            "GIT_AUTHOR_EMAIL": email,
            "GIT_COMMITTER_NAME": name,
            "GIT_COMMITTER_EMAIL": email,
            "GIT_TERMINAL_PROMPT": "0",
        }
    )
    return env


def without_computers_login(env: dict[str, str]) -> dict[str, str]:
    """*env*, but git finds no login of the computer itself: no helper such as a keychain
    (often named in the system's settings), no address with a token, no ``~/.netrc``."""
    nothing = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "HOME": os.devnull}
    return {**env, **nothing}


def redact_credential(text: str, cred: ResolvedCredential) -> str:
    """Scrub a specific resolved token from *text*."""
    if cred.token and len(cred.token) >= 8:
        return text.replace(cred.token, "[REDACTED:git-token]")
    return text


def token_hint(token: str) -> str:
    """A short trailing fragment, for "set, ending 1a2b" in the UI."""
    t = (token or "").strip()
    return t[-4:] if len(t) >= 8 else ""


def identify_token(
    token: str, host: str = DEFAULT_HOST, *, timeout: float = 10.0
) -> dict[str, str]:
    """Ask the forge who a token belongs to, and how far it reaches.

    Two reasons this is worth a network call at link time rather than a field
    on a form.  A commit should carry the operator's own identity, and asking
    them to retype a username they have already proved ownership of is a
    chance to get it wrong.  And the scope list is the part people misjudge:
    a classic PAT with ``repo`` and ``delete_repo`` reads the same as a
    fine-grained one in a password box, right up until an agent uses it.

    Returns ``{login, scopes, error}``; a failure is reported rather than
    raised, because a token that cannot be identified may still be a working
    push credential and refusing to store it would be worse.
    """
    import json
    import urllib.error
    import urllib.request

    api = "https://api.github.com/user" if host == DEFAULT_HOST else f"https://{host}/api/v3/user"
    req = urllib.request.Request(  # noqa: S310 - fixed https scheme, host from config
        api,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "pebble",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            data = json.load(resp)
            return {
                "login": str(data.get("login") or ""),
                # Empty for fine-grained tokens: GitHub only sends this header
                # for classic PATs, and its absence is itself informative.
                "scopes": resp.headers.get("x-oauth-scopes") or "",
                "error": "",
            }
    except urllib.error.HTTPError as exc:
        return {"login": "", "scopes": "", "error": f"{exc.code} from {host}"}
    except Exception as exc:  # network down, DNS, timeout
        # Not its text: that can quote the header, and with it the token.
        return {"login": "", "scopes": "", "error": f"{type(exc).__name__} from {host}"}


#: Classic-PAT scopes that reach far past "push this branch".  Surfaced in the
#: console so an operator sees what they just handed to a coding agent.
WIDE_SCOPES = frozenset({"delete_repo", "admin:org", "admin:enterprise", "workflow"})


def wide_scopes(scopes: str) -> list[str]:
    """Which alarming scopes a token carries, if any."""
    have = {s.strip() for s in (scopes or "").split(",") if s.strip()}
    return sorted(have & WIDE_SCOPES)


def redact(text: str) -> str:
    """Remove the token from *text*.

    Anything an agent produces can quote a command line or an error, and git
    and gh both echo URLs on failure.  Cheap insurance before output reaches a
    log, a note, or a Discord message.
    """
    token = git_token()
    if token and len(token) >= 8:
        return text.replace(token, "[REDACTED:git-token]")
    return text
