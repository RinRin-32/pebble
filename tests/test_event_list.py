"""The list of events in docs/api-reference.md names every event a chat sends."""

from __future__ import annotations

import ast
import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
# Here every dict with a "type" is an event of a chat.
_ONLY_EVENTS = (
    "pebble/core/session_ui_base.py",
    "pebble/core/session_routes.py",
    "pebble/core/session_replay.py",
    "pebble/console/coordinator_ui.py",
    "pebble/console/coordinator_adapter.py",
)
_SENDS = {"_enqueue", "_emit_wait_event", "_emit_batch_event"}


def _types(node: ast.AST) -> set[str]:
    """The constant "type" of each dict in *node*."""
    return {
        value.value
        for found in ast.walk(node)
        if isinstance(found, ast.Dict)
        for key, value in zip(found.keys, found.values, strict=True)
        if isinstance(key, ast.Constant) and key.value == "type" and isinstance(value, ast.Constant)
    }


def _sent() -> set[str]:
    sent = {"content", "reasoning"}  # the two whose type is a variable
    for path in (_ROOT / "pebble").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if path.relative_to(_ROOT).as_posix() in _ONLY_EVENTS:
            sent |= _types(tree)
        for call in ast.walk(tree):
            if isinstance(call, ast.Call) and getattr(call.func, "attr", "") in _SENDS:
                for arg in call.args:
                    sent |= _types(arg)
                    if isinstance(arg, ast.Constant):
                        sent.add(arg.value)
    return sent


def test_the_list_of_events_is_complete() -> None:
    text = (_ROOT / "docs/api-reference.md").read_text(encoding="utf-8")
    table = text.split("#### All events")[1].split("#### Details")[0]
    first_cells = re.findall(r"^\| (`[^|]*) \|", table, re.M)
    listed = {name for cell in first_cells for name in re.findall(r"`(\w+)`", cell)}
    assert listed == _sent()
