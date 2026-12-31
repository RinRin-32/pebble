"""Browser logins tab: each user's own saved logins for the agents' browser.

The logins live in the browser container (``pebble/deploy/browser``), encrypted
with a key only pebble has.  Here they are switched on or off, listed by site
and forgotten.  Nobody can see or change somebody else's.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from starlette.responses import JSONResponse

from pebble.core.browser import BrowserUnavailableError, browser_url, call_logins, logins_of
from pebble.core.log import get_logger
from pebble.core.web_helpers import auth_user_id, person_id, read_json_or_400

if TYPE_CHECKING:
    from starlette.requests import Request

log = get_logger(__name__)

ACTIONS = ("on", "off", "forget")


async def _ask(request: Request, action: str, site: str = "") -> JSONResponse:
    base = browser_url(getattr(request.app.state, "config_store", None))
    if not base:
        return JSONResponse({"unavailable": "No browser is set up."})
    logins = logins_of(auth_user_id(request))
    if logins is None:
        return JSONResponse({"unavailable": "Set PEBBLE_SECRET_KEY on the server first."})
    try:
        data = await asyncio.to_thread(call_logins, base, logins, action, site)
    except BrowserUnavailableError:
        return JSONResponse({"error": "The browser is not reachable"}, status_code=502)
    listed = data.get("sites")
    sites = listed if isinstance(listed, list) else []
    return JSONResponse(
        {
            "on": data.get("on") is True,
            "sites": [
                {"site": str(s.get("site") or "")[:255], "saved": s.get("saved")}
                for s in sites
                if isinstance(s, dict)
            ],
        }
    )


async def forget_user(request: Request, user_id: str) -> None:
    """Delete the saved logins of a user who was deleted.

    The container deletes what it could not be told about after some months.
    """
    base = browser_url(getattr(request.app.state, "config_store", None))
    logins = logins_of(user_id)
    if base and logins:
        try:
            await asyncio.to_thread(call_logins, base, logins, "off", "")
        except BrowserUnavailableError:
            log.warning("browser_logins.not_deleted user=%s", user_id)


async def show(request: Request) -> JSONResponse:
    """GET /v1/api/browser/logins"""
    return await _ask(request, "status")


async def change(request: Request) -> JSONResponse:
    """POST /v1/api/browser/logins — ``{"action": "on" | "off" | "forget", "site"}``."""
    body = await read_json_or_400(request)
    if isinstance(body, JSONResponse):
        return body
    if not person_id(request):
        return JSONResponse({"error": "Only you can change this yourself"}, status_code=403)
    action, site = body.get("action"), body.get("site")
    if action not in ACTIONS or (action == "forget" and not (isinstance(site, str) and site)):
        return JSONResponse({"error": "bad request"}, status_code=400)
    return await _ask(request, action, site if isinstance(site, str) else "")
