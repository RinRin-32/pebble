"""What was to be saved does not get into the server's log when saving fails."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
import sqlalchemy as sa

from pebble.core.storage import _postgresql, _registry


def test_an_error_does_not_say_what_was_to_be_saved(tmp_db: Any) -> None:
    store: Any = _registry.get_storage()
    with store._conn() as conn:
        conn.execute(sa.text("DROP TABLE workstream_config"))
        conn.commit()
    with pytest.raises(sa.exc.OperationalError) as failed:
        store.save_workstream_config("ws-1", {"known_positions": "35.68124"})
    assert "workstream_config" in str(failed.value) and "35.68124" not in str(failed.value)


def test_nor_with_postgresql(monkeypatch: pytest.MonkeyPatch) -> None:
    class StopError(Exception):
        pass

    engine = MagicMock(side_effect=StopError)
    monkeypatch.setattr(_postgresql.sa, "create_engine", engine)
    with pytest.raises(StopError):
        _postgresql.PostgreSQLBackend("postgresql+psycopg://nobody@localhost/none")
    assert engine.call_args.kwargs["hide_parameters"] is True
