"""The built-in ``chat`` persona and the launcher mode that pins it."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import TYPE_CHECKING

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from pebble.core.personas import resolve_persona_for_kind, snapshot_from_persona
from pebble.core.storage import init_storage, reset_storage
from pebble.prompts import load_persona_prompt

if TYPE_CHECKING:
    from types import ModuleType

_ROOT = Path(__file__).resolve().parent.parent
_VERSIONS = _ROOT / "pebble/core/storage/migrations/versions"


def _migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("_m083", _VERSIONS / "083_chat_persona.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _personas_db() -> sa.engine.Engine:
    engine = sa.create_engine("sqlite://", poolclass=sa.pool.StaticPool)
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "CREATE TABLE personas (persona_id TEXT PRIMARY KEY, name TEXT UNIQUE, "
                "display_name TEXT, description TEXT, base_prompt TEXT, base_prompt_file TEXT, "
                "tool_allowlist TEXT, mcp_enabled INT, memory_enabled INT, applies_to_kinds TEXT, "
                "is_default INT, enabled INT, org_id TEXT, created_by TEXT, created TEXT, "
                "updated TEXT)"
            )
        )
    return engine


def _run(engine: sa.engine.Engine, step: str) -> None:
    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        getattr(_migration(), step)()


def _rows(engine: sa.engine.Engine) -> list[dict[str, object]]:
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(sa.text("SELECT * FROM personas")).mappings()]


def test_seed_keeps_the_regular_tools() -> None:
    engine = _personas_db()
    _run(engine, "upgrade")
    (row,) = _rows(engine)
    assert row["name"] == "chat"
    assert row["tool_allowlist"] is None  # NULL = unrestricted
    assert (row["mcp_enabled"], row["memory_enabled"]) == (1, 1)
    assert json.loads(str(row["applies_to_kinds"])) == ["interactive"]
    assert row["is_default"] == 0
    assert load_persona_prompt(str(row["base_prompt_file"])).strip()


def test_operator_persona_named_chat_is_left_alone() -> None:
    engine = _personas_db()
    with engine.begin() as conn:
        conn.execute(
            sa.text("INSERT INTO personas (persona_id, name, base_prompt) VALUES ('x','chat','hi')")
        )
    _run(engine, "upgrade")
    _run(engine, "downgrade")
    (row,) = _rows(engine)
    assert (row["persona_id"], row["base_prompt"]) == ("x", "hi")


def test_downgrade_removes_only_the_seed() -> None:
    engine = _personas_db()
    _run(engine, "upgrade")
    _run(engine, "downgrade")
    assert _rows(engine) == []


def test_resolves_after_real_migrations(tmp_path: Path) -> None:
    reset_storage()
    try:
        storage = init_storage("sqlite", path=str(tmp_path / "chat.db"))
        row, err = resolve_persona_for_kind(storage, "chat", "interactive")
        assert row is not None, err
        snap = snapshot_from_persona(row)
    finally:
        reset_storage()
    assert snap.tools is None and snap.mcp and snap.memory
    assert "everyday assistant" in snap.prompt


def test_launcher_offers_chat_and_unpins_on_mode_change() -> None:
    html = (_ROOT / "pebble/console/static/index.html").read_text(encoding="utf-8")
    js = (_ROOT / "pebble/console/static/app.js").read_text(encoding="utf-8")
    assert 'id="kind-chat"' in html
    assert '{ chat: "chat", dispatcher: "dispatcher" }' in js
    body = js[js.index("function _setLauncherKind") :][:900]
    assert 'setOptionValue("persona", "")' in body
