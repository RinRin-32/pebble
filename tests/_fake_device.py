"""A stand-in for the pebble app: the messages of docs/PROTOCOL.md (pebble-macos)."""

from __future__ import annotations

import base64
from typing import Any

HELLO = {
    "type": "hello",
    "protocol": 1,
    "device_id": "0b2f6c1e-0000-4000-8000-000000000001",
    "name": "My Mac",
    "app_version": "0.1.0",
    "platform": "macos",
    "enabled": True,
    "capabilities": ["computer"],
    "permissions": {"screen": True, "accessibility": True},
}
STATUS_OFF = {
    "type": "status",
    "enabled": False,
    "capabilities": [],
    "permissions": {"screen": True, "accessibility": True},
}
JPEG = base64.b64encode(b"\xff\xd8\xff\xe0 not really a picture").decode()
VIEW = {
    "capture_id": "cap-1",
    "app": "com.apple.Calculator",
    "window": "Calculator",
    "width": 460,
    "height": 816,
    "elements": [
        {"ref": "e1", "role": "group", "name": "Keypad", "x": 0, "y": 200, "w": 460, "h": 600},
        {"ref": "e2", "role": "button", "name": "7", "x": 10, "y": 300, "w": 100, "h": 100},
        {
            "ref": "e3",
            "role": "text",
            "name": "Result",
            "value": "42",
            "x": 0,
            "y": 0,
            "w": 9,
            "h": 9,
        },
    ],
    "screenshot": JPEG,
}


def ok(request: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    return {"type": "result", "id": request["id"], "ok": True, "data": data}


def refused(request: dict[str, Any], code: str, message: str = "") -> dict[str, Any]:
    error = {"code": code, "message": message}
    return {"type": "result", "id": request["id"], "ok": False, "error": error}
