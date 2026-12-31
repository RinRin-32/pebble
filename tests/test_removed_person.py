"""What ends when a person is removed, and who may handle a watch."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from pebble import server as node
from pebble.console import server as console
from pebble.console.scheduler import MAKER_GONE, TaskScheduler
from pebble.core.auth import AuthResult
from pebble.core.storage._registry import get_storage
from pebble.core.web_helpers import is_owner, owns_workstream


@pytest.fixture
def storage(db: Any) -> Any:
    for user in ("ann", "ben"):
        db.create_user(user, user, user.title(), "$2b$hash")
        _schedule(db, f"{user}-1", user)
        db.set_user_capabilities(user, ["code_push"], granted_by="ann")
        db.set_user_git_credential(
            user, host="github.com", login=user, token_ct=b"x", token_hint="x"
        )
    return db


def _schedule(db: Any, task_id: str, maker: str) -> None:
    db.create_scheduled_task(
        task_id=task_id,
        name=task_id,
        description="",
        schedule_type="cron",
        cron_expr="0 9 * * *",
        at_time="",
        target_mode="auto",
        model="",
        initial_message="go",
        auto_approve=True,
        auto_approve_tools=[],
        created_by=maker,
        next_run="2020-01-01T09:00:00",
    )


def _request(user: str, *, permissions: tuple[str, ...] = (), **more: Any) -> Any:
    auth = AuthResult(
        user_id=user,
        scopes=frozenset(more.pop("scopes", ("read", "write"))),
        token_source=more.pop("token_source", "password"),
        permissions=frozenset(permissions),
    )
    state = SimpleNamespace(
        auth_storage=get_storage(),
        node_id="n1",
        workstreams=SimpleNamespace(get=lambda _ws: None),
        **more.pop("state", {}),
    )
    return SimpleNamespace(
        state=SimpleNamespace(auth_result=auth),
        app=SimpleNamespace(state=state),
        headers={},
        url=SimpleNamespace(scheme="http"),
        client=None,
        query_params=more.pop("query", {}),
        path_params=more,
    )


def _runs(db: Any, task_id: str) -> list[tuple[str, str]]:
    return [(r["status"], r["error"]) for r in db.list_task_runs(task_id)]


def test_deleting_a_person_ends_only_their_things(storage: Any) -> None:
    assert storage.delete_user("ben")
    assert storage.list_user_capabilities("ben") == []
    assert storage.get_user_git_credential("ben") is None
    task = storage.get_scheduled_task("ben-1")
    assert not task["enabled"] and not task["next_run"]
    assert storage.list_user_capabilities("ann") == ["code_push"]
    assert storage.get_user_git_credential("ann")
    assert [t["task_id"] for t in storage.list_due_tasks("2030-01-01T00:00:00")] == ["ann-1"]


def test_the_console_says_so_on_the_schedule_and_in_the_audit_log(
    storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def forget(*_args: Any) -> None:
        pass

    monkeypatch.setattr(console.browser_logins, "forget_user", forget)
    monkeypatch.setattr(console, "_refuse_acting_for", lambda *_a: None)
    monkeypatch.setattr(console, "_check_admin_lockout", lambda *_a: None)
    _schedule(storage, "ben-off", "ben")
    storage.update_scheduled_task("ben-off", enabled=False)
    request = _request("ann", permissions=("admin.users",), user_id="ben")
    assert asyncio.run(console.admin_delete_user(request)).status_code == 200
    assert _runs(storage, "ben-1") == [("failed", MAKER_GONE)]
    assert _runs(storage, "ben-off") == _runs(storage, "ann-1") == []
    event = storage.list_audit_events(action="user.delete")[0]
    assert "ben-1" in str(event["detail"]) and "ben-off" not in str(event["detail"])


def test_the_scheduler_skips_a_schedule_whose_maker_is_gone(
    storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also of somebody who was removed before pebble switched them off."""
    _schedule(storage, "gone-1", "gone")
    _schedule(storage, "old-1", "")  # from before makers were written down
    scheduler = TaskScheduler(collector=MagicMock(), storage=storage)
    sent: list[str] = []
    monkeypatch.setattr("pebble.console.scheduler._pick_best_node", lambda _c: "n1")
    monkeypatch.setattr(scheduler, "_dispatch_to_node", lambda task, *_a: sent.append(task["name"]))
    scheduler._tick()
    scheduler._tick()
    assert sorted(sent) == ["ann-1", "ben-1", "old-1"]
    assert _runs(storage, "gone-1") == [("failed", MAKER_GONE)]
    assert not storage.get_scheduled_task("gone-1")["enabled"]


# -- watches on a node ---------------------------------------------------------


@pytest.fixture
def watches(storage: Any) -> Any:
    for user in ("ann", "ben"):
        storage.register_workstream(f"ws-{user}", user_id=user)
        storage.create_watch(
            watch_id=f"w-{user}",
            ws_id=f"ws-{user}",
            node_id="n1",
            name="w",
            command="ls",
            interval_secs=60.0,
            stop_on=None,
            max_polls=5,
            created_by="model",
            next_poll="2030-01-01T00:00:00",
        )
    return storage


def _listed(request: Any) -> list[str]:
    import json

    body = json.loads(asyncio.run(node.list_watches(request)).body)
    return sorted(w["watch_id"] for w in body["watches"])


def test_a_person_sees_the_watches_of_their_chats(watches: Any) -> None:
    assert _listed(_request("ann")) == ["w-ann"]
    assert _listed(_request("ann", query={"ws_id": "ws-ben"})) == []
    assert _listed(_request("ann", query={"ws_id": "ws-ann"})) == ["w-ann"]
    assert _listed(_request("cat", permissions=("admin.watches",))) == ["w-ann", "w-ben"]
    assert _listed(_request("ann", token_source="coordinator")) == []


@pytest.mark.parametrize(
    ("user", "permissions", "status"),
    [("ann", (), 403), ("ben", (), 200), ("ann", ("admin.watches",), 200)],
)
def test_who_may_cancel_a_watch(
    watches: Any, user: str, permissions: tuple[str, ...], status: int
) -> None:
    request = _request(user, permissions=permissions, watch_id="w-ben")
    assert asyncio.run(node.cancel_watch(request)).status_code == status
    assert bool(watches.get_watch("w-ben")["active"]) is (status == 403)


def test_removing_a_person_ends_the_watches_in_their_chats(watches: Any) -> None:
    for name in ("w-ann", "w-ben"):
        watches.update_watch(name, next_poll="2020-01-01T00:00:00")
    watches.delete_user("ben")
    gone = watches.get_watch("w-ben")
    assert not gone["active"] and not gone["next_poll"]
    assert watches.get_watch("w-ann")["active"]
    # What the watch runner works from.
    due = watches.list_due_watches("2025-01-01T00:00:00")
    assert [w["watch_id"] for w in due] == ["w-ann"]


def test_taking_over_needs_more_than_owning_the_chat(watches: Any) -> None:
    chats = SimpleNamespace(get=lambda _ws: None)
    for scopes, may in ((("write",), False), (("write", "approve"), True)):
        request = _request("ben", scopes=scopes)
        assert is_owner(request, "ws-ben", chats) and not is_owner(request, "ws-ann", chats)
        assert owns_workstream(request, "ws-ben", chats) is may
