"""The GitHub token of one person: is one linked, link one, unlink it.

Shared by the admin's routes and the person's own (``own_git`` in server.py).
The token itself never leaves here: answers carry its last four characters.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

from starlette.responses import JSONResponse

from pebble.core import git_identity
from pebble.core.audit import record_audit
from pebble.core.git_identity import token_hint, wide_scopes
from pebble.core.secret_cipher import SecretCipherUnavailableError, encrypt, is_configured


def status(storage: Any, user_id: str) -> dict[str, Any]:
    row = storage.get_user_git_credential(user_id) or {}
    return {
        "linked": bool(row),
        "host": row.get("host", "github.com"),
        "login": row.get("login", ""),
        "hint": row.get("token_hint", ""),
        "updated": row.get("updated", ""),
        # So the page can say why saving is unavailable before anyone tries.
        "storage_ready": is_configured(),
    }


def unlink(storage: Any, user_id: str, actor: tuple[str, str]) -> JSONResponse:
    audit_uid, ip = actor
    removed = storage.delete_user_git_credential(user_id)
    record_audit(storage, audit_uid, "user.git.unlinked", "user", user_id, {}, ip)
    return JSONResponse({"linked": False, "removed": removed})


async def link(
    storage: Any,
    user_id: str,
    actor: tuple[str, str],
    *,
    token: str,
    host: str,
    login: str = "",
    accept_wide: bool = False,
    must_be_known: bool = False,
) -> JSONResponse:
    """Check *token* with its host, then store it encrypted.  *actor* is who did it."""
    audit_uid, ip = actor
    if not token:
        return JSONResponse({"error": "token is required"}, status_code=400)
    if not re.fullmatch(r"[!-~]+", token):
        return JSONResponse(
            {"error": "This is not a token: it has a space or an unusual character in it"},
            status_code=400,
        )
    # Ask the forge who this token belongs to, so commits carry the operator's
    # own identity rather than the bot's, and so the console can say out loud
    # what the token reaches.  Not fatal on failure: a token that cannot be
    # identified may still be a working push credential.
    ident = await asyncio.to_thread(git_identity.identify_token, token, host)
    if must_be_known and ident["error"].startswith("401 "):
        # Never put a mistyped token in the place of a working one.
        return JSONResponse({"error": f"{host} does not know this token"}, status_code=400)
    login = login or ident["login"]

    # Wide scopes are decided BEFORE the token is stored.  This check used to
    # run after encrypt() and set_user_git_credential(), purely to fill in a
    # response field — so a PAT that could delete repositories or administer
    # an org was persisted first and the operator merely told afterwards.  A
    # warning on the wrong side of the write is not a control.
    wide = wide_scopes(ident["scopes"])
    if wide and not accept_wide:
        record_audit(
            storage,
            audit_uid,
            "user.git.link_refused",
            "user",
            user_id,
            {"host": host, "login": login, "wide_scopes": wide},
            ip,
        )
        return JSONResponse(
            {
                "error": (
                    f"This token carries {', '.join(wide)}. A credential pebble spends on "
                    "your behalf should reach no further than the repositories it needs. "
                    "Issue a narrower token, or re-submit with accept_wide_scopes to "
                    "record that you accepted this."
                ),
                "wide_scopes": wide,
                "needs_acknowledgement": True,
            },
            status_code=409,
        )
    if wide:
        # Its own event, emitted before storage: a scope list on the link event
        # records what was linked, not whether anyone decided to allow it.
        # Separate rows make "the operator accepted this" and "the policy was
        # bypassed" different findings rather than one row read two ways, and
        # an acceptance with no matching link is a better failure than a link
        # with no matching acceptance.
        record_audit(
            storage,
            audit_uid,
            "user.git.wide_scope_accepted",
            "user",
            user_id,
            {"host": host, "login": login, "wide_scopes": wide},
            ip,
        )

    try:
        ct = encrypt(token)
    except SecretCipherUnavailableError as exc:
        return JSONResponse({"error": str(exc)}, status_code=503)
    storage.set_user_git_credential(
        user_id, token_ct=ct, token_hint=token_hint(token), host=host, login=login
    )
    # The token is never audited — only that one was linked, to where, and
    # what it can reach.  Scopes are not secret, and they are exactly what an
    # auditor needs later: without them the only record of a credential's
    # reach was a response body nobody kept.
    record_audit(
        storage,
        audit_uid,
        "user.git.linked",
        "user",
        user_id,
        {"host": host, "login": login, "scopes": ident["scopes"], "wide_scopes": wide},
        ip,
    )
    return JSONResponse(
        {
            "linked": True,
            "host": host,
            "login": login,
            "hint": token_hint(token),
            "identified": bool(ident["login"]),
            "identify_error": ident["error"],
            # A classic PAT that can delete repos or administer an org reads
            # exactly like a scoped one in a password box.  Say so.
            "wide_scopes": wide,
        }
    )
