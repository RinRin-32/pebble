"""A chat that approves every step needs the right for full access, on every way to start one."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from starlette.testclient import TestClient

from pebble.channels._routing import ChannelRouter
from pebble.console.scheduler import TaskScheduler
from pebble.core.access import AUTO_APPROVE_SETTING, NEEDS_FULL_ACCESS, may_auto_approve
from pebble.core.auth import JWT_AUD_CONSOLE, JWT_AUD_SERVER, create_jwt
from pebble.core.storage import get_storage
from pebble.sdk._types import TurnstoneAPIError
from tests import test_console_routing_proxy as console
from tests.test_rights_limits import _plan, planner, site  # noqa: F401
from tests.test_scheduler import _make_node, _make_task
from tests.test_server_attachments_on_create import _TEST_JWT_SECRET, app_client  # noqa: F401

_KEY = "settings/" + AUTO_APPROVE_SETTING


def _switch(db: Any, on: bool) -> None:
    db.upsert_system_setting(key=AUTO_APPROVE_SETTING, value=json.dumps(on))


# ----- the rule -----
def test_who_may(db: Any) -> None:
    db.create_user("ann", "ann", "Ann", "hash")
    db.create_user("ben", "ben", "Ben", "hash")
    db.set_user_capabilities("ann", ["full_access"])
    db.set_user_capabilities("ben", ["code_push"])

    def may() -> list[bool]:
        return [may_auto_approve(db, who) for who in ("ann", "ben", "")]

    assert may() == [True, False, False]  # nothing stored: it is required
    _switch(db, False)
    assert may() == [True, True, True]
    _switch(db, True)
    assert may() == [True, False, False]
    db.upsert_system_setting(key=AUTO_APPROVE_SETTING, value="broken")
    assert may() == [True, False, False]
    # The setting is for all of pebble, one node cannot have its own.
    db.delete_system_setting(AUTO_APPROVE_SETTING)
    db.upsert_system_setting(key=AUTO_APPROVE_SETTING, value="false", node_id="n1")
    assert may() == [True, False, False]


def test_what_cannot_be_read_counts_as_required() -> None:
    db = MagicMock()
    db.get_system_setting.side_effect = RuntimeError("down")
    db.list_user_capabilities.return_value = ["full_access"]
    assert may_auto_approve(db, "ann")
    db.list_user_capabilities.side_effect = RuntimeError("down")
    assert not may_auto_approve(db, "ann")
    assert not may_auto_approve(None, "ann")


# ----- the node, which every way ends at -----
def _token(user: str, audience: str = JWT_AUD_SERVER, source: str = "test", *more: str) -> Any:
    token = create_jwt(
        user_id=user,
        scopes=frozenset({"read", "write", *more}),
        source=source,
        secret=_TEST_JWT_SECRET,
        audience=audience,
        permissions=frozenset({"workstreams.create"}),
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize("form", [False, True])
def test_a_node_asks_for_the_right(app_client: Any, form: bool) -> None:  # noqa: F811
    client, sessions, _ = app_client
    get_storage().set_user_capabilities("ann", ["full_access"])

    def start(who: str, auto: bool = True) -> Any:
        body = {"name": "x", "auto_approve": auto}
        sent: dict[str, Any] = {"json": body}
        if form:
            sent = {"data": {"meta": json.dumps(body)}, "files": {"file": ("a.txt", b"a")}}
        return client.post("/v1/api/workstreams/new", headers=_token(who), **sent)

    refused = start("ben")
    assert refused.status_code == 403 and refused.json()["error"] == NEEDS_FULL_ACCESS
    assert sessions == []  # nothing was started, and nothing that asks silently
    assert start("ben", auto=False).status_code == 200
    assert not sessions[-1].ui.auto_approve
    assert start("ann").status_code == 200
    assert sessions[-1].ui.auto_approve
    _switch(get_storage(), False)
    assert start("ben").status_code == 200
    assert sessions[-1].ui.auto_approve


def test_a_service_is_asked_about_the_person(app_client: Any) -> None:  # noqa: F811
    """The scheduler names the owner, a chat app who writes.  Nobody has no right."""
    client, _, _ = app_client
    get_storage().set_user_capabilities("ann", ["full_access"])

    def start(source: str, **who: str) -> int:
        headers = _token("some-service", JWT_AUD_SERVER, source, "service")
        body = {"auto_approve": True, **who}
        answer = client.post("/v1/api/workstreams/new", json=body, headers=headers)
        return int(answer.status_code)

    assert start("console", user_id="ann") == 200
    assert start("console", user_id="ben") == 403
    assert start("channel", acting_user_id="ann") == 200
    assert start("channel", acting_user_id="ben") == 403
    assert start("channel") == 403
    # A person cannot name somebody else.
    body = {"auto_approve": True, "acting_user_id": "ann", "user_id": "ann"}
    answer = client.post("/v1/api/workstreams/new", json=body, headers=_token("ben"))
    assert answer.status_code == 403
    _switch(get_storage(), False)
    assert start("channel") == 200


# ----- the console -----
@pytest.fixture
def cluster(db: Any) -> Any:
    db.create_user("ann", "ann", "Ann", "hash")
    db.set_user_capabilities("ann", ["full_access"])
    collector = console._make_mock_collector()
    collector.get_node_detail.return_value = {"server_url": "http://a:8080"}
    app = console._make_app(collector=collector, router=console._make_mock_router())
    app.state.auth_storage = db
    return app


def test_the_cluster_route_asks_and_passes_it_on(cluster: Any, db: Any) -> None:
    post = console._make_proxy_post()
    console._wire_proxy(cluster, post)
    client = TestClient(cluster, raise_server_exceptions=False)

    def start(who: str, **body: Any) -> Any:
        return client.post(
            "/v1/api/cluster/workstreams/new",
            json={"node_id": "node-a", **body},
            headers=_token(who, JWT_AUD_CONSOLE),
        )

    refused = start("ben", auto_approve=True)
    assert refused.status_code == 403 and refused.json()["error"] == NEEDS_FULL_ACCESS
    post.assert_not_called()
    assert start("ben").status_code == 200
    assert "auto_approve" not in post.call_args.kwargs["json"]
    assert start("ann", auto_approve=True).status_code == 200
    assert post.call_args.kwargs["json"]["auto_approve"] is True
    _switch(db, False)
    assert start("ben", auto_approve=True).status_code == 200


def test_the_routing_route_gives_the_nodes_answer(cluster: Any) -> None:
    post = console._make_proxy_post(403, {"error": NEEDS_FULL_ACCESS})
    console._wire_proxy(cluster, post)
    answer = TestClient(cluster, raise_server_exceptions=False).post(
        "/v1/api/route/workstreams/new",
        json={"auto_approve": True},
        headers=_token("ben", JWT_AUD_CONSOLE),
    )
    assert answer.status_code == 403 and answer.json()["error"] == NEEDS_FULL_ACCESS
    assert post.call_args.kwargs["json"]["auto_approve"] is True


# ----- the switch -----
def test_who_switches_it_off(site: Any) -> None:  # noqa: F811
    site.role("settings", {"read", "admin.settings"})
    site.person("settings", "settings")
    assert site.do("settings", "PUT", _KEY, {"value": False}) == 403
    assert "full administration" in site.error
    assert site.do("settings", "PUT", _KEY, {"value": "false"}) == 403
    assert not may_auto_approve(site.db, "vic")
    assert site.do("ann", "PUT", _KEY, {"value": False}) == 200
    assert may_auto_approve(site.db, "vic")
    entry = site.db.list_audit_events(user_id="ann", limit=1)[0]
    assert entry["action"] == "setting.update" and entry["resource_id"] == AUTO_APPROVE_SETTING
    # Switching it on again, or back to the default, needs no more than before.
    assert site.do("settings", "PUT", _KEY, {"value": True}) == 200
    assert not may_auto_approve(site.db, "vic")
    assert site.do("ann", "PUT", _KEY, {"value": False}) == 200
    assert site.do("settings", "DELETE", _KEY) == 200
    assert not may_auto_approve(site.db, "vic")
    other = "settings/tools.allow_private_network"
    assert site.do("settings", "PUT", other, {"value": False}) == 200


# ----- schedules -----
_NEW = {"name": "n", "schedule_type": "cron", "cron_expr": "0 9 * * *", "initial_message": "hi"}


def test_saving_a_schedule_asks_for_the_right(planner: Any) -> None:  # noqa: F811
    auto = _NEW | {"auto_approve": True}
    assert planner.do("plans", "POST", "schedules", auto) == 403
    assert planner.error == NEEDS_FULL_ACCESS and planner.db.list_scheduled_tasks() == []
    assert planner.do("plans", "POST", "schedules", _NEW) == 200
    mine = "schedules/" + planner.answer["task_id"]
    assert planner.do("plans", "PUT", mine, {"auto_approve": True}) == 403
    assert planner.error == NEEDS_FULL_ACCESS
    planner.db.set_user_capabilities("plans", ["full_access"])
    assert planner.do("plans", "PUT", mine, {"auto_approve": True}) == 200
    assert planner.do("plans", "POST", "schedules", auto) == 200
    planner.db.set_user_capabilities("plans", [])
    _switch(planner.db, False)
    assert planner.do("plans", "POST", "schedules", auto) == 200


def test_it_is_the_maker_who_needs_it(planner: Any) -> None:  # noqa: F811
    _plan(planner, "vic")
    planner.db.set_user_capabilities("plans", ["full_access"])
    assert planner.do("plans", "PUT", "schedules/plan", {"auto_approve": True}) == 403
    assert "The person who made this schedule" in planner.error


def test_a_schedule_from_before_is_marked_and_can_be_repaired(planner: Any) -> None:  # noqa: F811
    _plan(planner, "plans")
    planner.db.update_scheduled_task("plan", auto_approve=True)

    def problem() -> str:
        assert planner.do("plans", "GET", "schedules") == 200
        return str(planner.answer["schedules"][0]["problem"])

    assert NEEDS_FULL_ACCESS in problem()
    assert planner.do("plans", "PUT", "schedules/plan", {"enabled": True}) == 403
    assert planner.do("plans", "PUT", "schedules/plan", {"enabled": False}) == 200
    planner.db.set_user_capabilities("plans", ["full_access"])
    assert problem() == ""
    planner.db.set_user_capabilities("plans", [])
    body = {"auto_approve": False, "enabled": True}
    assert planner.do("plans", "PUT", "schedules/plan", body) == 200
    assert problem() == ""


@pytest.mark.parametrize(
    ("status", "said"), [(403, NEEDS_FULL_ACCESS), (502, "SDK dispatch to node-001 failed")]
)
def test_the_list_of_runs_says_why(status: int, said: str) -> None:
    collector, storage = MagicMock(), MagicMock()
    collector.get_node_detail.return_value = {"server_url": "http://a:8080"}
    task = _make_task(target_mode=_make_node()["node_id"], auto_approve=1)
    error = TurnstoneAPIError(status, NEEDS_FULL_ACCESS)
    with patch(
        "pebble.console.scheduler.TurnstoneServer.create_workstream", side_effect=error
    ) as create:
        TaskScheduler(collector, storage)._dispatch_task(task, "2027-01-01T00:00:00")
    assert create.call_args.kwargs["auto_approve"] is True
    run = storage.record_task_run.call_args.kwargs
    assert (run["status"], run["error"]) == ("failed", said)


# ----- chat apps with --auto-approve -----
@pytest.mark.anyio
@pytest.mark.parametrize("through", ["server", "console"])
@pytest.mark.parametrize("as_", ["acting_user_id", "writer_user_id"])
async def test_a_chat_app_asks_for_who_writes(db: Any, as_: str, through: str) -> None:
    db.create_user("ann", "ann", "Ann", "hash")
    db.set_user_capabilities("ann", ["full_access"])
    url = "http://localhost:8081" if through == "console" else ""
    router = ChannelRouter("http://localhost:8080", db, auto_approve=True, console_url=url)
    create = AsyncMock()
    if through == "console":
        router._console.route_create_workstream = create  # type: ignore[union-attr,method-assign]
    else:
        router._server.create_workstream = create  # type: ignore[union-attr,method-assign]
    router._is_ws_alive = AsyncMock(return_value=True)  # type: ignore[method-assign]

    async def write(channel: str, who: str) -> tuple[str, bool]:
        ws = "ws-" + channel
        create.return_value = {"ws_id": ws} if url else MagicMock(ws_id=ws)
        create.reset_mock()
        await router.get_or_create_workstream("discord", channel, **{as_: who})  # type: ignore[arg-type]
        return ws, await router.auto_approves(ws)

    assert await write("1", "ben") == ("ws-1", False)
    sent = create.call_args.kwargs
    assert sent["auto_approve"] is False
    assert sent["acting_user_id"] == ("ben" if as_ == "acting_user_id" else "")
    assert await write("2", "ann") == ("ws-2", True)
    sent = create.call_args.kwargs
    assert sent["auto_approve"] is True and sent["acting_user_id"] == "ann"
    # In a shared chat it is whoever wrote last.
    assert await write("2", "ben") == ("ws-2", False)
    create.assert_not_called()
    assert await router.auto_approves("ws-unknown") is False
    _switch(db, False)
    assert await router.auto_approves("ws-2") is True
    router._auto_approve = False
    assert await router.auto_approves("ws-2") is False
