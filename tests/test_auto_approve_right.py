"""A chat that approves every step needs the right for full access, on every way to start one."""

from __future__ import annotations

import asyncio
import importlib
import json
import sys
from collections import OrderedDict
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from starlette.testclient import TestClient

from pebble.channels._routing import ASKS_NO_RIGHT, ASKS_UNKNOWN, ChannelRouter
from pebble.console.scheduler import TaskScheduler
from pebble.core.access import AUTO_APPROVE_SETTING, NEEDS_FULL_ACCESS, may_auto_approve
from pebble.core.auth import JWT_AUD_CONSOLE, JWT_AUD_SERVER, create_jwt
from pebble.core.storage import get_storage
from pebble.sdk._types import TurnstoneAPIError
from pebble.sdk.events import ApproveRequestEvent
from tests import test_console_routing_proxy as console
from tests.test_channel_slack import _make_bot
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
    # Approving everything on the node is the same thing with another name.
    skip = "settings/tools.skip_permissions"
    assert site.do("settings", "PUT", skip, {"value": True}) == 403
    assert "switch this on" in site.error
    assert site.do("ann", "PUT", skip, {"value": True}) == 200
    assert site.do("settings", "PUT", skip, {"value": False}) == 200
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
def _router(db: Any, through: str = "server", auto_approve: bool = True) -> tuple[Any, AsyncMock]:
    """A router whose chats are always "ws-1", and what creates them."""
    db.create_user("ann", "ann", "Ann", "hash")
    db.set_user_capabilities("ann", ["full_access"])
    url = "http://localhost:8081" if through == "console" else ""
    router: Any = ChannelRouter(
        "http://localhost:8080", db, auto_approve=auto_approve, console_url=url
    )
    router._is_ws_alive = AsyncMock(return_value=True)
    if url:
        create = router._console.route_create_workstream = AsyncMock(return_value={"ws_id": "ws-1"})
        router._console.route_send = AsyncMock()
    else:
        create = router._server.create_workstream = AsyncMock(return_value=MagicMock(ws_id="ws-1"))
        router._server.send = AsyncMock()
    return router, create


@pytest.mark.anyio
@pytest.mark.parametrize("through", ["server", "console"])
async def test_a_chat_app_asks_for_who_writes(db: Any, through: str) -> None:
    router, create = _router(db, through)
    await router.get_or_create_workstream("discord", "1", acting_user_id="ann")
    assert not create.call_args.kwargs.get("auto_approve")
    # Opening a chat is not writing in it.
    assert not await router.auto_approves("ws-1") and router.why_asks("ws-1") == ASKS_UNKNOWN

    async def write(who: str | None) -> bool:
        await router.send_message("ws-1", "hi", writer=who)
        return bool(await router.auto_approves("ws-1"))

    assert await write("ann")
    assert not await write("ben") and router.why_asks("ws-1") == ASKS_NO_RIGHT
    assert await write("ann")
    assert not await write(None) and router.why_asks("ws-1") == ASKS_UNKNOWN
    _switch(db, False)
    assert await write("ben")
    router._auto_approve = False
    assert not await write("ann")


@pytest.mark.anyio
async def test_a_message_that_did_not_arrive_does_not_count(db: Any) -> None:
    router, _ = _router(db)
    await router.send_message("ws-1", "hi", writer="ann")
    router._server.send.side_effect = TurnstoneAPIError(500, "no")
    with pytest.raises(TurnstoneAPIError):
        await router.send_message("ws-1", "hi", writer="ann")
    assert not await router.auto_approves("ws-1")


def test_the_node_asks_in_a_chat_a_chat_app_opened(app_client: Any) -> None:  # noqa: F811
    """What the router sends, given to a real node: also for somebody with the right."""
    client, sessions, _ = app_client
    router, create = _router(get_storage())
    asyncio.run(router.get_or_create_workstream("discord", "1", acting_user_id="ann"))
    headers = _token("some-service", JWT_AUD_SERVER, "channel", "service")
    sent = client.post("/v1/api/workstreams/new", json=create.call_args.kwargs, headers=headers)
    assert sent.status_code == 200
    assert not sessions[-1].ui.auto_approve


@pytest.fixture
def discord(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Enough of the library for the bot: CI does not install it."""
    fake = MagicMock()
    fake.Thread = type("Thread", (MagicMock,), {})
    fake.TextChannel = type("TextChannel", (MagicMock,), {})
    monkeypatch.setitem(sys.modules, "discord", fake)
    monkeypatch.setitem(sys.modules, "discord.ext", fake.ext)
    package = importlib.import_module("pebble.channels.discord")
    for name in ("cog", "views"):  # loaded with the stand-in, and not left behind
        full = f"pebble.channels.discord.{name}"
        monkeypatch.delitem(sys.modules, full, raising=False)
        # The import also puts it on the package, so that is undone as well.
        monkeypatch.setattr(package, name, None, raising=False)
        monkeypatch.setitem(sys.modules, full, importlib.import_module(full))
    return fake


def _discord_bot(router: Any, auto_approve: bool = True) -> Any:
    from pebble.channels.discord.bot import TurnstoneBot
    from pebble.channels.discord.config import DiscordConfig

    with patch.object(TurnstoneBot, "__init__", return_value=None):
        bot: Any = TurnstoneBot(None, "", None)  # type: ignore[arg-type]
    bot.config = DiscordConfig(auto_approve=auto_approve)
    bot.router = router
    bot.storage = router._storage
    bot._session_owners = {"ws-1": "1"}
    bot._thread_invokers, bot._channel_sessions = OrderedDict(), {}
    bot._pending_approval_msgs = {}
    bot._notify_ws_map, bot._notify_reply_channels = {}, {}
    bot._subscribed_ws = {"ws-1"}
    bot.subscribe_ws = AsyncMock()
    return bot


async def _asks(bot: Any, discord: Any) -> str:
    """Send the bot a card.  "" if it approved, otherwise the reason it shows."""
    bot.router.send_approval = AsyncMock()
    fields = discord.Embed.return_value.add_field
    fields.reset_mock()
    card = ApproveRequestEvent(ws_id="ws-1", items=[{"func_name": "bash", "needs_approval": True}])
    await bot._handle_approve_request("ws-1", MagicMock(send=AsyncMock()), card)
    if bot.router.send_approval.await_count:
        assert bot.router.send_approval.await_args.kwargs["approved"] is True
        return ""
    return " ".join(c.kwargs["value"] for c in fields.call_args_list) or "no reason"


@pytest.mark.anyio
async def test_the_discord_bot_checks_each_card(db: Any, discord: Any) -> None:
    router, _ = _router(db)
    bot = _discord_bot(router)
    assert await _asks(bot, discord) == ASKS_UNKNOWN
    await router.send_message("ws-1", "hi", writer="ann")
    assert await _asks(bot, discord) == ""
    await router.send_message("ws-1", "hi", writer="ben")
    assert await _asks(bot, discord) == ASKS_NO_RIGHT
    bot.config.auto_approve = False
    assert await _asks(bot, discord) == "no reason"


@pytest.mark.anyio
@pytest.mark.parametrize("way", ["thread", "session", "mention", "reply", "ask", "orchestrate"])
async def test_every_way_to_write_on_discord_counts(db: Any, discord: Any, way: str) -> None:
    """Ann (1) is linked and has the right.  The others share the server's account,
    here Ann's too: that one says who the chat acts as, not who wrote."""
    from pebble.channels.discord.cog import MessageCog

    router, _ = _router(db)
    db.create_channel_user("discord", "1", "ann")
    db.create_channel_user("guild", "7", "ann")
    bot = _discord_bot(router)
    with patch.object(MessageCog, "__init__", return_value=None):
        cog: Any = MessageCog(None)  # type: ignore[arg-type]
    cog.ts, cog.bot = bot, MagicMock()
    cog._upload_discord_attachments = AsyncMock(return_value=[])
    cog._enrich_message = AsyncMock(return_value="hi")
    cog._check_guild_access = AsyncMock(return_value=True)
    channel = discord.Thread() if way == "thread" else discord.TextChannel()
    channel.id, channel.parent_id, channel.name = 5, 4, "c"
    channel.send = AsyncMock()
    channel.create_thread = AsyncMock(return_value=channel)
    if way == "thread":
        db.create_channel_route("discord", "5", "ws-1")
    if way == "session":
        bot._channel_sessions = {5: ("ws-1", "1")}

    async def write(who: int) -> bool:
        author = MagicMock(id=who, bot=False)
        if way in ("ask", "orchestrate"):
            act = MagicMock(user=author, guild_id=7, channel=channel)
            act.response, act.followup = AsyncMock(), AsyncMock()
            await getattr(cog, f"_cmd_{way}")(act, "hi")
        else:
            if way == "mention":
                bot._channel_sessions = {}
            message = MagicMock(author=author, channel=channel, content="hi")
            message.guild.id = 7
            if way == "reply":
                message.guild, message.reference.message_id = None, 9
                bot._notify_ws_map[9] = ("ws-1", str(who))
            await cog._on_message(message)
        return await _asks(bot, discord) == ""

    if way == "reply":  # only for linked people
        db.create_channel_user("discord", "2", "ben")
    assert await write(1)
    assert not await write(2)
    assert await write(1)
    assert router._server.send.await_count == 3


@pytest.mark.anyio
@pytest.mark.parametrize("way", ["thread", "reply", "direct"])
async def test_every_way_to_write_on_slack_counts(db: Any, way: str) -> None:
    from pebble.channels.slack.routes import SlackRoute

    router, _ = _router(db)
    db.create_channel_user("slack", "U1", "ann")
    db.create_channel_user("slack", "U2", "ben")
    bot, _, _ = _make_bot()
    bot.router = router
    bot.subscribe_ws = AsyncMock()

    async def write(who: str) -> bool:
        event = {"channel": "C01SAPU5414", "user": who, "text": "hi", "ts": "2.0"}
        if way == "direct":
            event["channel"] = "D1"
        else:
            event["thread_ts"] = "1.0"
        if way == "thread":
            bot._channel_sessions[("C01SAPU5414", who)] = ("ws-1", "1.0")
        if way == "reply":
            route = SlackRoute(channel="C01SAPU5414", user_id=who, thread_ts="1.0")
            bot._notify_ws_map["1.0"] = ("ws-1", route)
        await bot._on_message(event, AsyncMock())
        return bool(await router.auto_approves("ws-1"))

    assert await write("U1")
    assert not await write("U2")
    assert await write("U1")
    assert router._server.send.await_count == 3
