"""Chats whose names ``/metrics`` leaves out, and who archives skills."""

from __future__ import annotations

from typing import Any

import pytest

from pebble.core import kb_mcp
from pebble.core.access import CAPABILITY_SKILL_PUBLISH
from pebble.core.storage import get_storage
from tests.test_kb_mcp import _call
from tests.test_kb_mcp_scopes import _Ctx
from tests.test_server_authz import app_client as _app_client

app_client = _app_client  # the fixture


def test_metrics_name_only_what_everybody_may_read(app_client: Any, monkeypatch: Any) -> None:
    client, mgr = app_client
    store = get_storage()
    store.create_project("closed", "Plans", "alice", visibility="private")
    store.create_project("open", "House", "alice", visibility="public")
    ids = {
        name: mgr.create(user_id=owner, name=name, project_id=project).id
        for name, owner, project in (
            ("plain-chat", "alice", ""),
            ("house-chat", "alice", "open"),
            ("secret-chat", "alice", "closed"),
            ("nobodys-chat", "", "closed"),
        )
    }
    said = client.get("/metrics").text
    assert all(ws_id in said for ws_id in ids.values())
    assert [name for name in ids if name in said] == ["plain-chat", "house-chat"]
    monkeypatch.setattr(type(store), "get_project", lambda *_a: 1 / 0)
    said = client.get("/metrics")
    assert said.status_code == 200
    assert [name for name in ids if name in said.text] == ["plain-chat"]


@pytest.mark.parametrize(
    ("person", "may"), [("bob", False), ("publisher", True), ("root", True), ("", False)]
)
@pytest.mark.parametrize("restore", [True, False])
def test_who_archives_skills(
    tmp_db: Any, monkeypatch: Any, person: str, may: bool, restore: bool
) -> None:
    store, done = get_storage(), []
    for name in ("bob", "publisher", "root"):
        store.create_user(name, name, name, "x")
    store.set_user_capabilities("publisher", [CAPABILITY_SKILL_PUBLISH])
    store.create_role("keeper", "keeper", "keeper", "admin.users", False)
    store.assign_role("root", "keeper")

    def archive(_storage: Any, names: list[str], **more: Any) -> dict[str, Any]:
        done.append((names, more["restore"]))
        return {"ok": True}

    monkeypatch.setattr(kb_mcp, "_current_scopes", _Ctx(frozenset({"read", "write"})))
    monkeypatch.setattr(kb_mcp, "current_user", lambda: person)
    monkeypatch.setattr(kb_mcp, "_storage_and_config", lambda: (store, None))
    monkeypatch.setattr("pebble.core.janitor.archive_skills", archive)
    _call("kb_skills_archive", {"names": ["old"], "restore": restore})
    assert done == ([(["old"], restore)] if may else [])
