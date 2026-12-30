"""A user's own session history for the side menu, with pins.

Unlike the saved-sessions table (operators only, everyone's sessions) this is
personal: it lists sessions the caller started, so it needs no permission
beyond being logged in.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from starlette.responses import JSONResponse

from pebble.core.storage import get_storage
from pebble.core.web_helpers import auth_user_id, resolve_workstream_owner

if TYPE_CHECKING:
    from starlette.requests import Request

_RECENT_LIMIT = 60
_FIELDS = ("ws_id", "node_id", "kind", "state", "persona", "project_id", "updated")


def _entry(row: dict[str, Any]) -> dict[str, Any]:
    out = {field: row.get(field) or "" for field in _FIELDS}
    out["updated"] = str(out["updated"])
    out["title"] = row.get("alias") or row.get("title") or row.get("name") or ""
    return out


def _collect(request: Request, user_id: str) -> dict[str, Any]:
    from pebble.core.auth import WorkstreamProjectVisibility

    storage = get_storage()
    visibility = WorkstreamProjectVisibility.for_request(request)
    pins = storage.list_workstream_pins(user_id)
    recent = [
        row[0]
        for row in storage.list_workstreams_with_history(limit=_RECENT_LIMIT, user_id=user_id)
    ]
    rows = storage.get_workstreams_batch([*pins, *recent])

    def visible(ws_id: str) -> dict[str, Any] | None:
        row = rows.get(ws_id)
        if row is None or row.get("state") == "deleted":
            return None
        if not visibility.ws_visible(row.get("project_id"), ws_owner=row.get("user_id") or ""):
            return None
        return row

    pinned_rows = [row for ws_id in pins if (row := visible(ws_id))]
    # A coordinator's children are reached through it, not listed beside it.
    recent_rows = [
        row
        for ws_id in recent
        if ws_id not in pins and (row := visible(ws_id)) and not row.get("parent_ws_id")
    ]
    return {
        "pinned": [_entry(row) for row in pinned_rows],
        "recent": [_entry(row) for row in recent_rows],
    }


async def list_history(request: Request) -> JSONResponse:
    """GET /v1/api/history — the caller's pinned and recent sessions."""
    user_id = auth_user_id(request)
    if not user_id:
        return JSONResponse({"pinned": [], "recent": []})
    return JSONResponse(await asyncio.to_thread(_collect, request, user_id))


async def set_pin(request: Request) -> JSONResponse:
    """PUT or DELETE /v1/api/history/pins/{ws_id} — pin or unpin for the caller."""
    user_id = auth_user_id(request)
    ws_id = request.path_params["ws_id"]
    pinned = request.method == "PUT"
    if not user_id:
        return JSONResponse({"error": "Pins need a user account"}, status_code=403)
    if pinned:
        _owner, err = await asyncio.to_thread(resolve_workstream_owner, request, ws_id)
        if err:
            return err
    await asyncio.to_thread(get_storage().set_workstream_pinned, user_id, ws_id, pinned)
    return JSONResponse({"status": "ok", "ws_id": ws_id, "pinned": pinned})
