"""A sub-agent asks before a search or an address carries data out (docs/auto-approve.md)."""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Any

import pytest

from pebble.core import approval_mode, auto_floor, browser
from pebble.core.policy import invalidate_policy_cache
from pebble.core.session_ui_base import SessionUIBase
from pebble.core.storage._registry import get_storage
from pebble.core.tools import TASK_AGENT_TOOLS
from pebble.core.trajectory import Turn
from pebble.prompts import ClientType
from tests._session_helpers import make_session, scripted_chat_client

LINK = "https://docs.a.example/guide?page=2"
WITH_DATA = "https://a.example/?q=ann.lee@mail.example"
MANY = [f"https://a.example/{i}" for i in range(browser.MAX_PER_SITE + 1)]


class _UI(SessionUIBase):
    _FULL_ACCESS_POLL_SECONDS = 0.01


class Chat:
    """A chat whose sub-agent calls tools; a card is answered with *answer*."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, **kwargs: Any) -> None:
        kwargs.setdefault("client_type", ClientType.WEB)
        self.session = make_session(user_id="ann", ws_id="ws-1", **kwargs)
        self.session.person_writing = "ann"
        self.storage = get_storage()
        self.storage.register_workstream("ws-1", user_id="ann")
        self.ui = _UI(ws_id="ws-1", user_id="ann")
        self.session.ui = self.ui
        self.ran: list[str] = []
        self.cards: list[str] = []
        self.answer = False
        for tool, key in (("web_fetch", "url"), ("web_search", "query"), ("read_file", "path")):
            monkeypatch.setattr(self.session, f"_exec_{tool}", self._runs(key))
        monkeypatch.setattr(self.session, "_resolve_search_client", lambda: object())

    def _runs(self, key: str) -> Any:
        def run(item: dict[str, Any]) -> tuple[str, str]:
            self.ran.append(item[key])
            if item.get("often"):
                self.session._opened.approved(item[key])
            return item["call_id"], "ok"

        return run

    def mode(self, mode: str) -> None:
        approval_mode.set_mode(self.storage, ws_id="ws-1", actor="ann", mode=mode, surface="test")

    def agent(self, *calls: tuple[str, dict[str, Any]]) -> list[str]:
        """Run a sub-agent that makes these calls; what it was told."""
        self.session.client.chat.completions.create = scripted_chat_client(
            {
                "tool_calls": [
                    {"id": f"c{i}", "name": name, "arguments": json.dumps(args)}
                    for i, (name, args) in enumerate(calls)
                ],
                "finish_reason": "tool_calls",
            },
            {"content": "done"},
        )
        turns = [Turn.user("go")]
        work = threading.Thread(
            target=self.session._run_agent,
            args=(turns,),
            kwargs={"tools": TASK_AGENT_TOOLS},
            daemon=True,  # a failed check must not leave pytest waiting for the card
        )
        work.start()
        stop = time.monotonic() + 20
        while work.is_alive():
            assert time.monotonic() < stop, "still waiting"
            for cycle in list(self.ui._approval_cycles.values()):
                if cycle.cycle_id not in self.seen:
                    self.seen.add(cycle.cycle_id)
                    # In Auto the judge must not be able to answer for it either.
                    assert all(map(auto_floor.needs_person, cycle.items))
                    self.cards += [i.get("url") or i.get("query") or "" for i in cycle.items]
                    self.ui.resolve_approval(self.answer, cycle_id=cycle.cycle_id)
            time.sleep(0.005)
        return [t.text or "" for t in turns if t.role.value == "tool"]

    @property
    def seen(self) -> set[str]:
        return self.__dict__.setdefault("_seen", set())

    def fetch(self, *urls: str) -> list[str]:
        return self.agent(*[("web_fetch", {"url": u, "question": "?"}) for u in urls])


@pytest.fixture
def chat(tmp_db: Any, monkeypatch: pytest.MonkeyPatch) -> Chat:
    return Chat(monkeypatch)


@pytest.mark.parametrize("mode", ["ask", "auto"])
def test_an_address_with_data_asks(chat: Chat, mode: str) -> None:
    chat.mode(mode)
    told = chat.fetch(LINK, WITH_DATA)
    assert chat.ran == [LINK] and chat.cards == [WITH_DATA]
    assert told[0] == "ok" and "Denied" in told[1]


def test_after_a_yes_it_runs(chat: Chat) -> None:
    chat.answer = True
    assert chat.fetch(WITH_DATA) == ["ok"]
    assert chat.ran == chat.cards == [WITH_DATA]


@pytest.mark.parametrize("mode", ["ask", "auto"])
def test_many_addresses_of_one_site_ask(chat: Chat, mode: str) -> None:
    chat.mode(mode)
    chat.fetch(*MANY)
    assert chat.ran == MANY[:-1] and chat.cards == MANY[-1:]


def test_the_chat_and_its_sub_agents_count_together(chat: Chat) -> None:
    half = len(MANY) // 2
    for url in MANY[:half]:
        chat.session._prepare_web_fetch("c", {"url": url, "question": "?"})
    chat.fetch(*MANY[half:-1])
    assert not chat.cards
    chat.answer = True
    chat.fetch(MANY[-1])
    assert chat.cards == MANY[-1:]
    chat.fetch("https://a.example/next")  # after a yes it counts from the start
    assert chat.cards == MANY[-1:]


SEARCHES = [
    "best chocolate chip cookies recipe",
    "session cookies vs JWT",
    "AWS IAM credentials best practice",
    "how to use .env with docker compose",
    "git push rejected non-fast-forward fix",
    "what is in ~/.ssh/id_rsa",
    "F1 champions 2019 2020 2021 2022",
    "yen exchange rate 2024-01-01 2024-12-31",
    "react@18.2.0 breaking changes",
    "NSInternalInconsistencyException NSTableView",
    "東京 天気 2026年12月31日",
    "long but fine " * 21,
]
SEARCHES_WITH_DATA = [
    "who is ann.lee@mail.example",
    "ann@163.com",
    "sk-proj-abc123def456ghi789jkl",
    "card 4111 1111 1111 1111",
    "card 4111-1111-1111-1111 2019 2020",
    "call 090-1234-5678",
    "a" * 61,
    "plain words " * 26,
]


@pytest.mark.parametrize("query", [*SEARCHES, *SEARCHES_WITH_DATA])
def test_only_a_search_with_data_asks(query: str) -> None:
    item = {"func_name": "web_search", "query": query}
    assert auto_floor.agent_needs_person(item) is (query in SEARCHES_WITH_DATA)


@pytest.mark.parametrize(
    "url",
    [
        "https://developer.mozilla.org/en-US/docs/Web/HTTP/Guides/Cookies",
        "https://docs.github.com/en/authentication/creating-a-personal-access-token",
        "https://food.example/recipes/chocolate-chip-cookies",
    ],
)
def test_words_in_an_address_or_a_question_do_not_ask(chat: Chat, url: str) -> None:
    chat.agent(("web_fetch", {"url": url, "question": "How is .env read? ann@mail.example"}))
    assert chat.ran == [url] and not chat.cards


def test_a_search_with_data_asks_and_reading_never(chat: Chat, tmp_path: Any) -> None:
    file = tmp_path / ".env"
    file.write_text("x")
    chat.session._written.add(os.path.realpath(file))  # one of the chat's own
    chat.agent(
        ("web_search", {"query": "tides in Osaka"}),
        ("web_search", {"query": SEARCHES_WITH_DATA[0]}),
        ("read_file", {"path": str(file)}),
    )
    assert chat.cards == SEARCHES_WITH_DATA[:1]
    assert chat.ran == ["tides in Osaka", str(file)]
    read = chat.session._prepare_read_file("c", {"path": str(file)})
    assert not chat.session._agent_call_asks(read)  # and takes no way through the gate


def test_full_access_does_not_ask(chat: Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chat.ui, "_full_access_armed", lambda: True)
    for person in ("ann", ""):
        chat.session.person_writing = person
        chat.fetch(WITH_DATA)
    assert chat.ran == [WITH_DATA] * 2 and not chat.cards


@pytest.mark.parametrize("client", [ClientType.WEB, ClientType.SCHEDULED])
def test_it_is_refused_when_nobody_is_there(
    tmp_db: Any, monkeypatch: pytest.MonkeyPatch, client: ClientType
) -> None:
    """A coordinator's chat, a watch or a schedule."""
    chat = Chat(monkeypatch, client_type=client)
    chat.session.person_writing = ""
    chat.mode("auto")
    told = chat.fetch(WITH_DATA, LINK)
    assert chat.ran == [LINK] and not chat.cards
    assert told[0].startswith("Not run: ") and "nobody is there" in told[0]


@pytest.mark.parametrize("client", [ClientType.CHAT, ClientType.CLI])
def test_somebody_on_discord_is_asked_but_not_for_a_watch(
    tmp_db: Any, monkeypatch: pytest.MonkeyPatch, client: ClientType
) -> None:
    chat = Chat(monkeypatch, client_type=client)
    chat.session.person_writing = ""  # never known there
    chat.fetch(WITH_DATA)
    assert chat.cards == [WITH_DATA]
    chat.session._wake_source_tag = "system_nudge"
    assert "nobody is there" in chat.fetch(WITH_DATA)[0]
    assert chat.cards == [WITH_DATA]


def _policy(chat: Chat, tool: str, action: str, priority: int = 0) -> None:
    chat.storage.create_tool_policy(
        policy_id=f"{tool}-{action}",
        name=action,
        tool_pattern=tool,
        action=action,
        priority=priority,
        org_id="",
        enabled=True,
        created_by="admin",
    )
    invalidate_policy_cache()


@pytest.mark.parametrize("mode", ["ask", "auto", "full_access"])
def test_a_tool_an_admin_forbids_is_refused(
    chat: Chat, mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    if mode == "full_access":
        monkeypatch.setattr(chat.ui, "_full_access_armed", lambda: True)
    else:
        chat.mode(mode)
    _policy(chat, "web_f*", "deny")
    told = chat.agent(
        ("web_fetch", {"url": LINK, "question": "?"}), ("web_search", {"query": "tides"})
    )
    assert chat.ran == ["tides"] and not chat.cards
    assert "Blocked by tool policy" in told[0] and told[1] == "ok"


def test_other_rules_of_an_admin_change_nothing(chat: Chat) -> None:
    _policy(chat, "web_fetch", "ask")
    _policy(chat, "web_search", "allow", priority=1)
    _policy(chat, "web_*", "deny", priority=-1)  # the one with the highest priority counts
    chat.agent(("web_fetch", {"url": LINK, "question": "?"}), ("web_search", {"query": "tides"}))
    assert chat.ran == [LINK, "tides"] and not chat.cards


def test_rules_that_cannot_be_read_forbid_nothing(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: Any) -> None:
        raise RuntimeError("no database")

    monkeypatch.setattr("pebble.core.session.evaluate_tool_policy", broken)
    assert chat.fetch(LINK) == ["ok"] and chat.ran == [LINK]
