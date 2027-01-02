"""How a chat approves its tool calls: Ask, Auto or Full access.

- **ask**: a person decides.
- **auto**: the judge decides.  What it finds risky, is unsure about, cannot
  see whole or does not answer in time is asked.
- **full_access**: nobody is asked (:mod:`pebble.core.full_access`, which keeps
  its own keys and its own rules).

A chat without a choice of its own behaves as before this module existed: the
server's Smart Approvals setting (``judge.smart_approvals``) applies.

Like full access, the choice lives only in ``workstream_config``.  The gate
reads it for every batch and again right before it approves, so switching to
Ask counts at once.  See docs/auto-approve.md.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from pebble.core import auto_floor
from pebble.core import full_access as fa
from pebble.core.log import get_logger

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from starlette.requests import Request
    from starlette.responses import JSONResponse

log = get_logger(__name__)

ASK = "ask"
AUTO = "auto"
FULL_ACCESS = "full_access"
MODES = (ASK, AUTO, FULL_ACCESS)

KEY_MODE = "approval_mode"
KEY_BY = "approval_mode_by"
KEY_AT = "approval_mode_at"

#: The person's own default for new chats, in ``user_settings``.
DEFAULT_SETTING = "approval_mode"

AUDIT_SET = "workstream.approval_mode.set"
AUDIT_DEFAULT = "user.approval_mode_default.set"


# ---------------------------------------------------------------------------
# What may run in Auto
# ---------------------------------------------------------------------------

#: These change what is asked later on, so a person decides.
_ALWAYS_ASKED = frozenset({"skills", "__budget_override__"})

#: What ``judge.honest_truncate`` leaves behind.
_CUT = re.compile(r"…\[[\d,]+ of [\d,]+ chars omitted\]")


def may_run_in_auto(item: dict[str, Any]) -> bool:
    """Whether the judge may decide about this call at all.

    **The place for a tool to say "routine".**  ``human_only`` and
    ``every_time`` items are for a person.  A tool that knows one of its calls
    to be harmless sets ``routine=True`` next to them when it prepares the
    call.  It must decide that by itself, never from what the model or a page
    says.  The judge still has to agree, and :mod:`pebble.core.auto_floor`
    (asked only in Auto) comes before both.
    """
    if item.get("func_name") in _ALWAYS_ASKED:
        return False
    return item.get("routine") is True or not (item.get("human_only") or item.get("every_time"))


def full_access_covers(item: dict[str, Any]) -> bool:
    """Whether full access may answer for this call.

    Not for an ``every_time`` one, except on a Mac that asks for what is not
    routine itself (``mac_guards``), or if the tool says so (``unless_full_access``).
    And only in the owner's own turn.
    """
    return not item.get("others_turn") and bool(
        not item.get("every_time") or item.get("mac_guards") or item.get("unless_full_access")
    )


def judge_sees_whole_call(item: dict[str, Any]) -> bool:
    """Whether the judge was shown everything the call does.

    Asked right before the call is approved: a script must still be the one
    the judge read.
    """
    files = item.get("_files_it_runs")
    if "func_args" not in item or files is None or _is_cut(item["func_args"]):
        return False
    return auto_floor.still_the_same(files)


def _is_cut(value: Any) -> bool:
    if isinstance(value, dict):
        return "omitted_edits" in value or any(_is_cut(v) for v in value.values())
    if isinstance(value, list):
        return any(_is_cut(v) for v in value)
    return isinstance(value, str) and _CUT.search(value) is not None


def rules_risk(heuristic: dict[str, Any]) -> Any:
    """How risky the fixed rules find a step: the highest of all that fit, not
    only of the one whose advice is shown."""
    return heuristic.get("highest_risk") or heuristic.get("risk_level")


def judge_finds_harmless(llm: dict[str, Any], heuristic: dict[str, Any]) -> bool:
    """The part of Auto that is stricter than Smart Approvals.

    The fixed rules come from the call alone, so no text can argue with them.
    """
    risky = ("high", "critical")
    return llm.get("risk_level") not in risky and rules_risk(heuristic) not in risky


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def chosen(storage: Any, ws_id: str) -> str:
    """The chat's own choice: ``ask``, ``auto`` or ``""`` for none.

    What cannot be read counts as ``ask``.
    """
    if storage is None or not ws_id:
        return ""
    try:
        config = storage.load_workstream_config(ws_id)
    except Exception:
        return ASK
    if not isinstance(config, dict):
        return ASK
    mode = config.get(KEY_MODE) or ""
    return mode if mode in ("", ASK, AUTO) else ASK


def read_status(storage: Any, ws_id: str, *, smart_approvals: bool = False) -> dict[str, Any]:
    """The state for a person.  Raises when it cannot be read."""
    status = fa.read_status(storage, ws_id)
    config = storage.load_workstream_config(ws_id)
    own = config.get(KEY_MODE) or ""
    status["from_server"] = not status["armed"] and not own
    if status["armed"]:
        status["mode"] = FULL_ACCESS
    elif own:
        status["mode"] = AUTO if own == AUTO else ASK
    else:
        status["mode"] = AUTO if smart_approvals else ASK
    return status


# ---------------------------------------------------------------------------
# Switching
# ---------------------------------------------------------------------------


def _person(auth: Any) -> str:
    """The user's id if they are at it themselves (see ``web_helpers.person_id``)."""
    scopes = getattr(auth, "scopes", None) or ()
    if getattr(auth, "token_source", "") == "coordinator" or "service" in scopes:
        return ""
    return str(getattr(auth, "user_id", "") or "")


def authorize(storage: Any, auth: Any, ws_id: str, mode: str) -> str:
    """Check that *auth* may switch the chat to *mode*; return the user's id.

    The rules of full access: only the owner in person, never a model, a
    coordinator or a service.  Auto needs no capability.  A holder of the
    ``full_access`` capability may set anyone's chat back to Ask.
    """
    if auth is None or not getattr(auth, "user_id", ""):
        raise fa.FullAccessRefusedError(401, "sign in to change how this chat approves")
    if "write" not in (getattr(auth, "scopes", None) or ()):
        raise fa.FullAccessRefusedError(
            403, "this token lacks the 'write' scope", missing_scope="write"
        )
    person = _person(auth)
    if not person:
        raise fa.FullAccessRefusedError(403, "only a person can change how a chat approves")
    if mode == FULL_ACCESS:
        return fa.authorize(storage, auth, ws_id, "arm")
    if fa.workstream_owner(storage, ws_id) == person:
        return person
    if mode == ASK:
        return fa.authorize(storage, auth, ws_id, "disarm")
    raise fa.FullAccessRefusedError(403, "only the owner of this chat can switch it to Auto")


def set_mode(
    storage: Any, *, ws_id: str, actor: str, mode: str, surface: str, ip_address: str = ""
) -> None:
    """Store ``ask`` or ``auto`` and end full access, in one write.  Then audit."""
    from pebble.core.audit import record_audit

    before = storage.load_workstream_config(ws_id)
    before = before if isinstance(before, dict) else {}
    now = datetime.now(UTC).isoformat(timespec="seconds")
    storage.save_workstream_config(
        ws_id,
        {
            KEY_MODE: mode,
            KEY_BY: actor,
            KEY_AT: now,
            fa.KEY_ARMED: "0",
            fa.KEY_BY: actor,
            fa.KEY_AT: now,
        },
    )
    was_armed = before.get(fa.KEY_ARMED) == "1"
    detail = {"mode": mode, "before": before.get(KEY_MODE) or "", "surface": surface}
    record_audit(storage, actor, AUDIT_SET, "workstream", ws_id, detail, ip_address)
    if was_armed:
        detail = {"surface": surface, "was_armed": True}
        record_audit(storage, actor, fa.AUDIT_DISARM, "workstream", ws_id, detail, ip_address)
    log.info("approval_mode.set", ws_id=ws_id, mode=mode, user_id=actor, surface=surface)


def perform(
    storage: Any, auth: Any, ws_id: str, mode: str, *, surface: str, ip_address: str = ""
) -> None:
    """Check and switch."""
    actor = authorize(storage, auth, ws_id, mode)
    if mode == FULL_ACCESS:
        fa.perform(storage, auth, ws_id, "arm", surface=surface, ip_address=ip_address)
        return
    try:
        set_mode(
            storage, ws_id=ws_id, actor=actor, mode=mode, surface=surface, ip_address=ip_address
        )
    except Exception as exc:
        log.warning("approval_mode.write_failed", ws_id=ws_id, exc_info=True)
        raise fa.FullAccessRefusedError(
            503, "the change was NOT saved; the chat approves as before"
        ) from exc


def _allowed(storage: Any, auth: Any, ws_id: str) -> list[str]:
    """The modes this person can switch to, by the real rule."""
    out = []
    for mode in MODES:
        try:
            authorize(storage, auth, ws_id, mode)
        except fa.FullAccessRefusedError:
            continue
        out.append(mode)
    return out


# ---------------------------------------------------------------------------
# The person's default for new chats
# ---------------------------------------------------------------------------


def get_default(storage: Any, user_id: str) -> str:
    """``ask``, ``auto`` or ``""`` (as the server is set)."""
    mode = storage.get_user_setting(user_id, DEFAULT_SETTING) if user_id else ""
    return mode if mode in (ASK, AUTO) else ""


def apply_default(storage: Any, auth: Any, ws_id: str) -> None:
    """Give a chat that a person just created their default.

    Call it once the session exists: a session saves its own settings only
    while its config is still empty.  A failure leaves the chat asking.
    """
    person = _person(auth)
    if storage is None or not person:
        return
    try:
        if fa.workstream_owner(storage, ws_id) != person:
            return
        mode = get_default(storage, person)
        if mode:
            now = datetime.now(UTC).isoformat(timespec="seconds")
            storage.save_workstream_config(ws_id, {KEY_MODE: mode, KEY_BY: person, KEY_AT: now})
    except Exception:
        log.warning("approval_mode.default_failed", ws_id=ws_id, exc_info=True)


# ---------------------------------------------------------------------------
# HTTP (node and console)
# ---------------------------------------------------------------------------


def _setting(request: Request, key: str) -> bool:
    store = getattr(request.app.state, "config_store", None)
    return bool(store.get(key)) if store is not None else False


def _ip(request: Request) -> str:
    return request.client.host if request.client else ""


async def _requested_mode(request: Request, modes: tuple[str, ...]) -> str | JSONResponse:
    from starlette.responses import JSONResponse

    from pebble.core.web_helpers import read_json_or_400

    body = await read_json_or_400(request)
    if isinstance(body, JSONResponse):
        return body
    mode = body.get("mode") if isinstance(body, dict) else None
    if not isinstance(mode, str) or mode not in modes:
        error = "'mode' must be one of: " + ", ".join(modes)
        return JSONResponse({"ok": False, "error": error}, status_code=400)
    return mode


def make_http_handler(
    *,
    surface: str,
    ws_access: Callable[[Request, str], JSONResponse | None] | None = None,
    never_asks: Callable[[Request, str], bool] | None = None,
) -> Callable[[Request], Awaitable[JSONResponse]]:
    """``GET`` / ``POST {"mode": ...}`` on ``…/{ws_id}/approval-mode``.

    ``never_asks`` tells whether the chat was created to approve everything
    (``blanket``), which no choice here changes.
    """
    from starlette.responses import JSONResponse

    async def handler(request: Request) -> JSONResponse:
        storage = getattr(request.app.state, "auth_storage", None)
        if storage is None:
            return JSONResponse({"ok": False, "error": "Storage not available"}, status_code=503)
        ws_id = request.path_params["ws_id"]
        auth = getattr(getattr(request, "state", None), "auth_result", None)
        mode = ""
        if request.method == "POST":
            wanted = await _requested_mode(request, MODES)
            if isinstance(wanted, JSONResponse):
                return wanted
            mode = wanted
        if ws_access is not None and auth is not None:
            denied = await asyncio.to_thread(ws_access, request, ws_id)
            if denied is not None:
                return denied

        def _run() -> dict[str, Any]:
            if mode:
                perform(storage, auth, ws_id, mode, surface=surface, ip_address=_ip(request))
            else:
                fa.authorize(storage, auth, ws_id, "status")
            try:
                smart = _setting(request, "judge.enabled") and _setting(
                    request, "judge.smart_approvals"
                )
                out = read_status(storage, ws_id, smart_approvals=smart)
            except Exception as exc:
                raise fa.FullAccessRefusedError(
                    503, "could not read how this chat approves; treat it as unknown"
                ) from exc
            out["allowed"] = _allowed(storage, auth, ws_id)
            out["can_arm"] = FULL_ACCESS in out["allowed"]
            out["judge"] = _setting(request, "judge.enabled")
            out["never_asks"] = bool(never_asks and never_asks(request, ws_id))
            return out

        try:
            out = await asyncio.to_thread(_run)
        except fa.FullAccessRefusedError as exc:
            return JSONResponse(
                {"ok": False, "error": exc.message, **exc.extra}, status_code=exc.status
            )
        return JSONResponse({"ok": True, **out})

    return handler


async def default_handler(request: Request) -> JSONResponse:
    """``GET`` / ``PUT {"mode": "ask"|"auto"}``: the person's default for new chats."""
    from starlette.responses import JSONResponse

    from pebble.core.audit import record_audit

    storage = getattr(request.app.state, "auth_storage", None)
    auth = getattr(getattr(request, "state", None), "auth_result", None)
    person = _person(auth)
    if storage is None:
        return JSONResponse({"ok": False, "error": "Storage not available"}, status_code=503)
    if not person:
        return JSONResponse({"ok": False, "error": "This needs a person"}, status_code=403)
    if request.method == "PUT":
        if "write" not in (getattr(auth, "scopes", None) or ()):
            return JSONResponse(
                {"ok": False, "error": "this token lacks the 'write' scope"}, status_code=403
            )
        mode = await _requested_mode(request, (ASK, AUTO))
        if isinstance(mode, JSONResponse):
            return mode
        await asyncio.to_thread(storage.set_user_setting, person, DEFAULT_SETTING, mode)
        await asyncio.to_thread(
            record_audit,
            storage,
            person,
            AUDIT_DEFAULT,
            "user",
            person,
            {"mode": mode},
            _ip(request),
        )
    own = await asyncio.to_thread(get_default, storage, person)
    smart = _setting(request, "judge.enabled") and _setting(request, "judge.smart_approvals")
    collector = getattr(request.app.state, "collector", None)
    return JSONResponse(
        {
            "ok": True,
            "mode": own or (AUTO if smart else ASK),
            "from_server": not own,
            "judge": _setting(request, "judge.enabled"),
            # Whatever the mode says: a server can be set to approve everything.
            "never_asks": bool(collector and collector.never_asks()),
        }
    )
