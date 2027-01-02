"""Discord and Slack: links with a token, and cards that only one person may approve."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from pebble.channels._formatter import IN_PEBBLE, NEEDS_LINK
from pebble.channels._routing import PolicyVerdict
from pebble.channels.slack.bot import TurnstoneSlackBot
from pebble.core.auth import CHANNEL_GATEWAY, hash_token
from pebble.core.storage import get_storage
from pebble.sdk.events import ApproveRequestEvent
from tests.test_channel_slack import _make_bot as _slack_bot

PAST, FUTURE = "2001-01-01T00:00:00", "2999-01-01T00:00:00"


@pytest.mark.parametrize("how", ["link", "global-link", "slack"])
@pytest.mark.parametrize(
    ("expires", "works"), [(None, True), (FUTURE, True), (PAST, False), ("soon", False)]
)
def test_a_link_needs_a_token_that_still_counts(
    tmp_db: Any, how: str, expires: str | None, works: bool
) -> None:
    store = get_storage()
    store.create_user("ann", "ann", "ann", "x")
    store.create_api_token("t1", hash_token("word"), "wo", "ann", "phone", "read", expires)
    if how == "slack":
        bot: Any = _slack_bot()[0]
        bot.storage = store
        asyncio.run(bot._handle_link("C1", "1", "word"))
        found = store.get_channel_user("slack", "1")
    else:
        pytest.importorskip("discord")
        from pebble.channels.discord.cog import MessageCog

        cog: Any = MessageCog.__new__(MessageCog)
        cog.ts = SimpleNamespace(storage=store)
        cog._allow_link_attempt = lambda _id: True
        asked: Any = SimpleNamespace(
            guild_id=7, user=SimpleNamespace(id=1), guild=None, response=AsyncMock()
        )
        command = cog._cmd_link if how == "link" else cog._cmd_global_link
        asyncio.run(command(asked, "word"))
        found = store.get_channel_user(*(("discord", "1") if how == "link" else ("guild", "7")))
    assert bool(found) is works


def _item(**more: Any) -> dict[str, Any]:
    return {"func_name": "computer", "call_id": "c", "header": "click", **more}


CARDS = [
    ([_item(needs_approval=True)], ""),
    ([_item(needs_approval=True, approver="ann")], IN_PEBBLE),
    ([_item(needs_approval=True), _item(needs_approval=True, approver="ann")], IN_PEBBLE),
    # The author is not linked, so it is the bot's own: nobody can say yes.
    ([_item(needs_approval=True, approver=CHANNEL_GATEWAY)], NEEDS_LINK),
    # It runs without being asked about, so the card is not about it.
    ([_item(needs_approval=True), _item(needs_approval=False, approver="ann")], ""),
]


@pytest.mark.parametrize("child", [False, True])
@pytest.mark.parametrize(("items", "says"), CARDS)
def test_the_discord_card(items: list[dict[str, Any]], says: str, child: bool) -> None:
    pytest.importorskip("discord")
    from pebble.channels.discord.bot import TurnstoneBot

    bot: Any = SimpleNamespace(
        router=SimpleNamespace(
            send_approval=AsyncMock(),
            evaluate_tool_policies=AsyncMock(return_value=PolicyVerdict(kind="none")),
        ),
        config=SimpleNamespace(auto_approve=False),
        _should_auto_approve=lambda _event: False,
        _session_owners={"ws-1": "u1"},
        _thread_invokers={},
        _channel_sessions={},
        _pending_approval_msgs={},
    )
    thread = AsyncMock()

    async def show() -> None:
        if child:
            detail = {"cycle_id": "c", "items": items}
            await TurnstoneBot._handle_child_approve_request(
                bot, "ws-1", thread, {"child_ws_id": "ws-2", "detail": detail}
            )
        else:
            event = ApproveRequestEvent(ws_id="ws-1", cycle_id="c", items=items)
            await TurnstoneBot._handle_approve_request(bot, "ws-1", thread, event)
        card = thread.send.call_args[1]
        ids = {b.custom_id for b in card["view"].children}
        assert "ts:reject" in ids and ("ts:approve" in ids) is not bool(says)
        assert ("ts:always" in ids) is not bool(says)
        assert [t for t in (IN_PEBBLE, NEEDS_LINK) if t in str(card["embed"].to_dict())] == (
            [says] if says else []
        )

    asyncio.run(show())


@pytest.mark.parametrize(("items", "says"), CARDS)
def test_the_slack_card(items: list[dict[str, Any]], says: str) -> None:
    bot, _router, client = _slack_bot()
    client.chat_postMessage = AsyncMock(return_value={"ok": True, "ts": "1"})
    assert isinstance(bot, TurnstoneSlackBot)
    asyncio.run(bot._send_approval_request("ws-1", "c", items, "C1", "", "U1"))
    card = str(client.chat_postMessage.call_args[1]["blocks"])
    assert "ts_deny" in card and ("ts_approve" in card) is not bool(says)
    assert [t for t in (IN_PEBBLE, NEEDS_LINK) if t in card] == ([says] if says else [])
