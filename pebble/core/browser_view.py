"""Live view of a chat's browser: the node's part of the relay.

Browser container -> gateway -> node (here) -> console -> page.  What comes
from the container is a picture of a web page and is treated as untrusted:
only the message types below pass, rebuilt field by field, and binary messages
only if they are JPEGs.

Everyone who may read the chat may watch.  Only its owner may take the browser
over.  The others see no pictures while they use it, nor of a browser that has
the owner's saved logins.
Input is never logged here.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import TYPE_CHECKING, Any

from pebble.core.log import get_logger

if TYPE_CHECKING:
    from starlette.websockets import WebSocket

log = get_logger(__name__)

MAX_FRAME_BYTES = 4 * 1024 * 1024
MAX_INPUT = 16 * 1024
INPUT = frozenset({"take", "release", "mouse", "key", "text"})
# The page reconnects after this, and with that login and access to the chat
# are checked again.
WATCH_SECONDS = 120.0
ACK = '{"type":"ack"}'


def clean(raw: str | bytes) -> dict[str, Any] | bytes | None:
    """A message from the container as it may go on, or None to drop it."""
    if isinstance(raw, bytes):
        return raw if raw.startswith(b"\xff\xd8\xff") else None
    try:
        message = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(message, dict):
        return None

    def number(key: str) -> float:
        value = message.get(key)
        return float(value) if isinstance(value, (int, float)) and abs(value) < 1e6 else 0.0

    kind = message.get("type")
    if kind == "page":
        return {
            "type": "page",
            "url": str(message.get("url") or "")[:2000],
            "title": str(message.get("title") or "")[:300],
        }
    if kind == "size":
        return {"type": "size", "width": number("width"), "height": number("height")}
    if kind == "pointer":
        return {"type": "pointer", "x": number("x"), "y": number("y")}
    if kind == "held":
        return {
            "type": "held",
            "on": message.get("on") is True,
            "ready": message.get("ready") is True,
            "private": message.get("private") is True,
        }
    if kind == "closed":
        return {"type": "closed"}
    return None


def allowed_input(raw: str, owner: bool) -> str | None:
    """What a viewer sent, if they may send it.  The container checks its fields."""
    if len(raw) > MAX_INPUT:
        return None
    try:
        message = json.loads(raw)
    except ValueError:
        return None
    kind = message.get("type") if isinstance(message, dict) else None
    if kind == "ack":
        return ACK
    return json.dumps(message) if owner and kind in INPUT else None


async def relay(websocket: WebSocket, base_url: str, ws_id: str, *, owner: bool) -> None:
    """Show the browser of chat *ws_id* on an accepted *websocket*."""
    from starlette.websockets import WebSocketDisconnect
    from websockets.asyncio.client import connect
    from websockets.exceptions import WebSocketException

    target = f"ws{base_url.rstrip('/').removeprefix('http')}/v1/{ws_id}/watch"

    async def up(upstream: Any) -> None:
        while True:
            message = allowed_input(await websocket.receive_text(), owner)
            if message is not None:
                await upstream.send(message)

    async def down(upstream: Any) -> None:
        # The owner is using it or it has their logins, and this is somebody else.
        private = False
        skipped = False
        async for raw in upstream:
            message = clean(raw)
            if isinstance(message, dict) and message["type"] == "held":
                private = (message["on"] or message["private"]) and not owner
                if skipped and not private:
                    skipped = False
                    await upstream.send(ACK)
            elif private:
                # Without an answer to this frame no further ones come.
                skipped = skipped or isinstance(message, bytes)
                continue
            if isinstance(message, bytes):
                await websocket.send_bytes(message)
            elif message is not None:
                await websocket.send_json(message)

    if owner:
        await websocket.send_json({"type": "owner"})
    try:
        async with connect(
            target, max_size=MAX_FRAME_BYTES, open_timeout=10, proxy=None
        ) as upstream:
            pumps = [asyncio.create_task(up(upstream)), asyncio.create_task(down(upstream))]
            try:
                await asyncio.wait(
                    pumps, timeout=WATCH_SECONDS, return_when=asyncio.FIRST_COMPLETED
                )
            finally:
                for task in pumps:
                    task.cancel()
                await asyncio.wait(pumps)
            for task in pumps:
                error = None if task.cancelled() else task.exception()
                if error and not isinstance(
                    error, (WebSocketException, WebSocketDisconnect, RuntimeError, KeyError)
                ):
                    log.warning("browser_view.relay_error: %s", type(error).__name__)
    except (OSError, TimeoutError, WebSocketException) as exc:
        # An older container has no live view and answers the handshake with 4xx.
        log.warning("browser_view.unreachable: %s", type(exc).__name__)
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await websocket.send_json({"type": "unavailable"})
    with contextlib.suppress(RuntimeError, WebSocketDisconnect):
        await websocket.close()
