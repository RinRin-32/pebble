"""Subprocess environment scrubbing.

Builds a sanitized copy of ``os.environ`` that strips secrets
(API keys, tokens, passwords) while preserving variables needed
for normal tool operation (PATH, HOME, locale, etc.).
"""

from __future__ import annotations

import os
import re

# Env var names that are always preserved regardless of pattern matching.
_SAFE_NAMES: frozenset[str] = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "SHELL",
        "LANG",
        "TERM",
        "TMPDIR",
        "TMP",
        "TEMP",
        "EDITOR",
        "VISUAL",
        "COLORTERM",
        "COLUMNS",
        "LINES",
        "PWD",
        "OLDPWD",
        "HOSTNAME",
        "LOGNAME",
        "DISPLAY",
        "WAYLAND_DISPLAY",
        "SSH_AUTH_SOCK",
        "GPG_AGENT_INFO",
        "SHLVL",
        "MANWIDTH",
        "MAN_KEEP_FORMATTING",
        "LESS",
        "LESSOPEN",
        "LESSCLOSE",
        "LESSPIPE",
        "LESSCHARSET",
    }
)

# Prefixes that are always preserved (locale, XDG, etc.).
_SAFE_PREFIXES: tuple[str, ...] = ("LC_", "XDG_")

# Suffixes that cause a variable to be scrubbed (e.g. *_KEY, *_TOKEN).
# Suffix matching avoids false positives on MONKEYTYPE, KEYBOARD_LAYOUT, etc.
_SECRET_SUFFIXES: tuple[str, ...] = (
    "_KEY",
    "_KEYS",
    "_SECRET",
    "_SECRETS",
    "_TOKEN",
    "_TOKENS",
    "_PASSWORD",
    "_PASSWORDS",
    "_CREDENTIAL",
    "_CREDENTIALS",
    "_DB_URL",
    "_DB_LISTEN_URL",
)

# Exact names that are always scrubbed (even if they don't match patterns).
_EXPLICIT_SCRUB: frozenset[str] = frozenset(
    {
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "PEBBLE_JWT_SECRET",
        "PEBBLE_DISCORD_TOKEN",
        "PEBBLE_GITHUB_TOKEN",
        "PEBBLE_OIDC_CLIENT_SECRET",
        "AWS_SECRET_ACCESS_KEY",
        "AZURE_CLIENT_SECRET",
        "GCP_SERVICE_ACCOUNT_KEY",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "PGPASSWORD",
        "DATABASE_URL",  # conventional name (Heroku, Railway, etc.) — kept for defence-in-depth
        "PEBBLE_DB_URL",
        # Tool-config env vars whose target files can directly load
        # executable directives (preprocessor commands, pagers, etc.).
        # Defence-in-depth alongside the on-CLI ``--no-config`` we pass
        # to ripgrep — if a future caller forgets that flag, an attacker
        # who can set one of these can plant a config that runs commands.
        "RIPGREP_CONFIG_PATH",
        "GIT_CONFIG",
        "GIT_CONFIG_GLOBAL",
        "GIT_CONFIG_SYSTEM",
    }
)


#: Keys the coding-agent CLIs log in with.  They get these and no other secret;
#: ``PEBBLE_AGENT_ENV`` (comma-separated names) adds more.
_AGENT_LOGIN_VARS: tuple[str, ...] = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "CODEX_API_KEY",
    "GEMINI_API_KEY",
    "OPENAI_API_KEY",
    "OPENROUTER_API_KEY",
)

_URLS_FOR_COMMANDS = ("_PROXY", "_INDEX_URL", "GOPROXY", "_REGISTRY")

# scheme://user:password@host
_URL_WITH_PASSWORD = re.compile(r"://[^/?#\s@]*:[^/?#\s]+@")


def _has_url_password(name: str, value: str) -> bool:
    """A URL with a password in it, e.g. a database URL under any name.

    Proxies and package indexes are left alone: commands need them as they are.
    """
    return not name.upper().endswith(_URLS_FOR_COMMANDS) and bool(_URL_WITH_PASSWORD.search(value))


def _is_secret(name: str) -> bool:
    """Return True if *name* looks like a secret variable."""
    if name in _EXPLICIT_SCRUB:
        return True
    upper = name.upper()
    return any(upper.endswith(sfx) for sfx in _SECRET_SUFFIXES)


def has_secrets(env: dict[str, str]) -> bool:
    """Whether *env* holds a secret with a value."""
    return any(
        value and not _is_safe(name) and (_is_secret(name) or _has_url_password(name, value))
        for name, value in env.items()
    )


def _is_safe(name: str) -> bool:
    """Return True if *name* should always be preserved."""
    if name in _SAFE_NAMES:
        return True
    return any(name.startswith(pfx) for pfx in _SAFE_PREFIXES)


def scrubbed_env(
    extra: dict[str, str] | None = None,
    passthrough: list[str] | None = None,
) -> dict[str, str]:
    """Return a copy of ``os.environ`` with secrets removed.

    Args:
        extra: Additional variables to merge on top (e.g. ``MANWIDTH``).
        passthrough: Explicit variable names to preserve even if they
            match secret patterns (operator override).
    """
    passthrough_set = frozenset(passthrough) if passthrough else frozenset()
    env: dict[str, str] = {}
    for name, value in os.environ.items():
        if name in passthrough_set or _is_safe(name):
            env[name] = value
        elif _is_secret(name) or _has_url_password(name, value):
            continue
        else:
            env[name] = value
    if extra:
        env.update(extra)
    return env


def command_env(
    extra: dict[str, str] | None = None,
    passthrough: list[str] | None = None,
) -> dict[str, str]:
    """:func:`scrubbed_env` for commands of an agent.

    Puts ``PEBBLE_COMMAND_PATH`` in front of ``PATH``.  The image sets it to the
    Nix profile, which agents can write to, so the server itself must not look
    for programs there first.
    """
    env = scrubbed_env(extra, passthrough)
    first = os.environ.get("PEBBLE_COMMAND_PATH", "").split(os.pathsep)
    path = dict.fromkeys(p for p in [*first, *env.get("PATH", "").split(os.pathsep)] if p)
    if path:
        env["PATH"] = os.pathsep.join(path)
    return env


def agent_cli_env() -> dict[str, str]:
    """:func:`command_env` plus the keys a coding-agent CLI logs in with."""
    more = [n.strip() for n in os.environ.get("PEBBLE_AGENT_ENV", "").split(",")]
    # pebble's own settings are never a login of an agent.
    more = [n for n in more if n and not n.startswith(("PEBBLE_", "TURNSTONE_"))]
    return command_env(passthrough=[*_AGENT_LOGIN_VARS, *more])
