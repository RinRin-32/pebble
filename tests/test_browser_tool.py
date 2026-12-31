"""The ``browser`` tool: what needs a person, and what the container is told."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest

from pebble.core import browser
from pebble.core import session as session_mod
from tests._session_helpers import make_session

STATE = {
    "url": "https://shop.example/cart",
    "title": "Cart",
    "refs": {"e5": {"role": "button", "name": "Pay now"}},
}


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    seen: list[tuple[str, dict[str, Any]]] = []

    def call(self: Any, action: str, **body: Any) -> dict[str, Any]:
        seen.append((action, body))
        if action == "state":
            return STATE
        return {
            "url": "https://x.example/",
            "title": "T",
            "text": "hi",
            "elements": '- link "A"\n- link "B"',
        }

    monkeypatch.setattr(browser.BrowserClient, "call", call)
    monkeypatch.setattr(session_mod, "get_browser_url", lambda: "http://gw:8000")
    monkeypatch.setattr(session_mod, "_screen_tool_url", lambda url, allow: (None, False))
    return seen


def test_acting_goes_to_a_person_and_says_on_what(calls: list[Any]) -> None:
    item = make_session()._prepare_browser("c", {"action": "click", "ref": "@e5"})
    assert item["needs_approval"] and item["human_only"]
    assert item["approval_label"] == "browser_act"
    assert 'button "Pay now" (e5)' in item["header"]
    assert "https://shop.example/cart" in item["preview"]
    assert item["body"]["expect"] == STATE["refs"]["e5"]  # type: ignore[index]
    assert item["body"]["url"] == STATE["url"]


@pytest.mark.parametrize("action", ["fill", "select", "press"])
def test_every_action_that_changes_a_page_is_for_a_person(calls: list[Any], action: str) -> None:
    item = make_session()._prepare_browser("c", {"action": action, "ref": "e5", "value": "Enter"})
    assert item["needs_approval"] and item["human_only"]
    assert "Enter" in item["preview"]


def test_opening_is_approved_separately_from_acting(calls: list[Any]) -> None:
    item = make_session()._prepare_browser("c", {"action": "open", "url": "https://x.example/"})
    assert item["needs_approval"] and not item.get("human_only")
    assert item["approval_label"] == "browser"


@pytest.mark.parametrize("action", ["look", "read", "scroll", "back", "close"])
def test_looking_around_does_not_ask(calls: list[Any], action: str) -> None:
    assert not make_session()._prepare_browser("c", {"action": action})["needs_approval"]


@pytest.mark.parametrize(
    "args",
    [
        {"action": "eval"},
        {"action": "open", "url": "file:///etc/passwd"},
        {"action": "click"},
        {"action": "click", "ref": "e99"},
        {"action": "fill", "ref": "e5"},
        {"action": "press", "value": ["Enter"]},
        {},
    ],
)
def test_bad_calls_never_run(calls: list[Any], args: dict[str, Any]) -> None:
    item = make_session()._prepare_browser("c", args)
    assert item["error"] and "execute" not in item


def test_a_private_address_is_refused_before_the_container() -> None:
    s = make_session()
    s._browser_url = lambda: "http://gw:8000"  # type: ignore[method-assign]
    item = s._prepare_browser("c", {"action": "open", "url": "http://127.0.0.1/"})
    assert "error" in item


def test_find_filters_the_elements(calls: list[Any]) -> None:
    s = make_session()
    _, out = s._exec_browser(s._prepare_browser("c", {"action": "look", "find": "b"}))
    assert '"B"' in out and '"A"' not in out


def test_tool_is_offered_only_with_a_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    def names() -> set[str]:
        return {t["function"]["name"] for t in make_session()._get_active_tools()}

    monkeypatch.setattr(session_mod, "get_browser_url", lambda: "")
    assert "browser" not in names()
    monkeypatch.setattr(session_mod, "get_browser_url", lambda: "http://gw:8000")
    assert "browser" in names()


def test_client_passes_on_the_containers_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        browser.httpx, "post", lambda *a, **k: httpx.Response(409, json={"error": "look again"})
    )
    with pytest.raises(browser.BrowserUnavailableError, match="look again"):
        browser.BrowserClient("http://gw:8000/", "ws").call("click")
    monkeypatch.setattr(browser.httpx, "post", MagicMock(side_effect=httpx.ConnectError("x")))
    with pytest.raises(browser.BrowserUnavailableError, match="not reachable"):
        browser.BrowserClient("http://gw:8000", "ws").call("look")


def test_long_pages_are_cut_with_a_hint() -> None:
    page = {"url": "u", "title": "t", "text": "x" * 50_000, "elements": ""}
    assert len(browser.format_page(page, "open")) < 7_000
    assert "action=read" in browser.format_page(page, "open")
    assert len(browser.format_page(page, "read")) > 30_000
