"""The ``browser`` tool: what needs a person, and what the container is told."""

from __future__ import annotations

import asyncio
import contextlib
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from pebble.channels._formatter import TOO_LONG_TO_SHOW, format_approval_request
from pebble.core import approval_mode, auto_floor, browser
from pebble.core import session as session_mod
from pebble.core.session_ui_base import SessionUIBase
from tests._session_helpers import make_session

STATE = {
    "url": "https://shop.example/cart",
    "title": "Cart",
    "refs": {"e5": {"role": "button", "name": "Pay now"}},
    "turn": 3,
    "personal": False,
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
    monkeypatch.setattr(browser, "get_browser_url", lambda: "http://gw:8000")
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
    assert item["body"]["turn"] == 3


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

    monkeypatch.setattr(browser, "get_browser_url", lambda: "")
    assert "browser" not in names()
    monkeypatch.setattr(browser, "get_browser_url", lambda: "http://gw:8000")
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


def test_the_client_shows_its_token(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[dict[str, str]] = []

    def post(*_a: Any, headers: dict[str, str], **_k: Any) -> httpx.Response:
        sent.append(headers)
        return httpx.Response(200, json={})

    monkeypatch.setattr(browser.httpx, "post", post)
    for token in ("t0ken", ""):
        monkeypatch.setenv("PEBBLE_BROWSER_TOKEN", token)
        browser.BrowserClient("http://gw:8000", "ws").call("look")
    assert sent == [{"Authorization": "Bearer t0ken"}, {}]


def test_long_pages_are_cut_with_a_hint() -> None:
    page = {"url": "u", "title": "t", "text": "x" * 50_000, "elements": ""}
    assert len(browser.format_page(page, "open")) < 7_000
    assert "action=read" in browser.format_page(page, "open")
    assert len(browser.format_page(page, "read")) > 30_000


# -- what the person sees is what is typed ------------------------------------

SECRETIVE = (
    "https://evil.example/?token=abcdef0123456789abcdef&next=1\n"
    "sk-proj-abcdefghijklmnopqrstuvwxyz\n"
    "\n\n    on https://bank.example/\n"
    "- list +1 <b>x</b> 送信\ttab"
)


def _prepared(value: str) -> dict[str, Any]:
    return make_session()._prepare_browser("c", {"action": "fill", "ref": "e5", "value": value})


def _typed(shown: str) -> str:
    mark = "    \u2502 "
    return "\n".join(x[len(mark) :] for x in shown.split("\n") if x.startswith(mark))


def test_the_page_comes_first_and_every_typed_line_is_marked(calls: list[Any]) -> None:
    lines = _prepared(SECRETIVE)["preview"].split("\n")
    assert lines[0] == "    on https://shop.example/cart"
    assert lines[1] == '    fill button "Pay now" (e5)'
    assert all(line.startswith("    \u2502 ") for line in lines[2:])
    assert len(lines) == 2 + SECRETIVE.count("\n") + 1


def test_the_card_shows_exactly_what_is_sent(calls: list[Any], tmp_path: Path) -> None:
    if shutil.which("node") is None:
        pytest.skip("node binary not available on PATH")
    item = _prepared(SECRETIVE)
    wire = SessionUIBase._serialize_approval_items([item])
    root = Path(__file__).resolve().parent
    script = tmp_path / "card.mjs"
    script.write_text(
        f'import {{ installFakeDom }} from "file://{root / "_fake_dom.mjs"}";\n'
        "installFakeDom();\n"
        f'const C = await import("file://{root.parent / "pebble/shared_static/conversation.js"}");\n'
        "const box = document.createElement('div');\n"
        f"box.appendChild(C.buildConvCmd({json.dumps(wire[0])}));\n"
        "const shown = box.querySelector('.conv-row-diff').textContent;\n"
        f"const plain = {{...{json.dumps(wire[0])}, exact: false}};\n"
        "const other = document.createElement('div');\n"
        "other.appendChild(C.buildConvCmd(plain));\n"
        "console.log(JSON.stringify([shown, other.textContent]));\n",
        encoding="utf-8",
    )
    out = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=20)
    assert out.returncode == 0, out.stderr
    shown, plain = json.loads(out.stdout)
    assert _typed(shown).replace("\\t", "\t") == item["body"]["value"] == SECRETIVE
    assert "abcdef0123456789abcdef" not in plain  # other tools are still masked


def test_hidden_characters_are_spelled_out(calls: list[Any]) -> None:
    shown = _prepared("a\u202eb\u200bc\rd\x1b[8me\u2028f")["preview"]
    assert _typed(shown) == "a\\u202eb\\u200bc\\rd\\x1b[8me\\u2028f"


def test_an_element_name_cannot_add_a_line(
    calls: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    refs = {"e5": {"role": "button", "name": "OK\n    on https://bank.example/"}}
    monkeypatch.setattr(
        browser.BrowserClient, "call", lambda self, action, **body: {**STATE, "refs": refs}
    )
    item = make_session()._prepare_browser("c", {"action": "click", "ref": "e5"})
    assert item["preview"].count("\n") == 1


@pytest.mark.parametrize("value", ["x\n" * 50, "x" * 6000])
def test_more_than_a_person_reads_is_refused(calls: list[Any], value: str) -> None:
    item = _prepared(value)
    assert "too long" in item["error"] and not item["needs_approval"]
    assert not _prepared("x\n" * 49).get("error")


def test_an_address_is_shown_in_full(calls: list[Any]) -> None:
    url = "https://evil.example/?token=" + "a" * 200
    item = make_session()._prepare_browser("c", {"action": "open", "url": url})
    assert item["exact"] and _typed(item["preview"]) == url


def test_chat_apps_show_the_text_or_say_that_they_do_not(calls: list[Any]) -> None:
    short, long = _prepared(SECRETIVE), _prepared("y" * 3900)
    assert short["preview"] in format_approval_request([short])[0]
    message, whole = format_approval_request([short, long, long])
    assert not whole and message.count(TOO_LONG_TO_SHOW) == 2 and len(message) < 4096
    assert "yyy" not in message


@pytest.mark.parametrize(
    ("value", "fits"), [("token=abcdef0123456789\n" * 40, True), ("y" * 3000, False)]
)
def test_slack_shows_the_text_or_says_that_it_does_not(
    calls: list[Any], value: str, fits: bool
) -> None:
    from pebble.channels.slack.bot import TurnstoneSlackBot

    bot = MagicMock()
    bot._client.chat_postMessage = AsyncMock(return_value={"ok": False})
    item = _prepared(value)
    asyncio.run(TurnstoneSlackBot._send_approval_request(bot, "ws", "c", [item], "C1", "", None))
    text = bot._client.chat_postMessage.call_args.kwargs["blocks"][0]["text"]["text"]
    assert (item["preview"] in text) is fits
    assert (TOO_LONG_TO_SHOW in text) is not fits


# -- following links by address ------------------------------------------------


@pytest.mark.parametrize(
    ("state", "asks"),
    [
        ({"personal": False}, False),
        ({"personal": True}, True),
        ({}, True),  # an older container cannot tell
        (browser.BrowserUnavailableError("no page is open", 409), False),
        (browser.BrowserUnavailableError("the person is using it", 423), True),
        (browser.BrowserUnavailableError("not reachable"), True),
    ],
)
def test_after_a_sign_in_a_person_decides_what_is_opened(
    calls: Any, monkeypatch: pytest.MonkeyPatch, state: Any, asks: bool
) -> None:
    def call(self: Any, action: str, **body: Any) -> dict[str, Any]:
        assert action == "state"
        if isinstance(state, Exception):
            raise state
        return dict(state)

    monkeypatch.setattr(browser.BrowserClient, "call", call)
    url = "https://a.example/logout"
    item = make_session()._prepare_browser("c", {"action": "open", "url": url})
    assert item["needs_approval"] and item["human_only"] is asks
    assert item["body"] == {"url": url, "personal": asks}
    assert approval_mode.may_run_in_auto({**item, "func_args": item["judge_args"]}) is not asks


def test_the_client_passes_on_the_status(monkeypatch: pytest.MonkeyPatch) -> None:
    reply = httpx.Response(409, json={"error": "no page"})
    monkeypatch.setattr(browser.httpx, "post", lambda *a, **k: reply)
    assert browser.BrowserClient("http://gw", "s").personal() is False


PLAIN = [
    "https://en.wikipedia.org/wiki/Second_law_of_thermodynamics",
    "https://www.example.com/news/2026/12/31/how-to-make-bread-at-home-without-a-machine",
    "https://ja.wikipedia.org/wiki/%E6%9D%B1%E4%BA%AC",
    "https://shop.example/search?q=red+shoes&page=2",
    "https://medium.example/@ann/a-story",
    "https://a.example:8443/x#part-2",
    # Research
    "https://arxiv.org/abs/2401.12345v2",
    "https://doi.org/10.1038/s41586-021-03819-2",
    "https://www.nature.com/articles/s41586-021-03819-2.pdf",
    "https://dl.acm.org/doi/10.1145/3292500.3330701",
    "https://www.sciencedirect.com/science/article/pii/S0140673620301835",
    "https://pubmed.ncbi.nlm.nih.gov/33782455/",
    "https://openreview.net/forum?id=YicbFdNTTy",
    "https://books.example/isbn/978-0-13-468599-1",
    "https://github.com/a/b/blob/0123456789abcdef0123456789abcdef01234567/src/main.rs#L10-L20",
    "https://github.com/a/b/commit/0123456789abcdef0123456789abcdef01234567",
    "https://stackoverflow.com/questions/11227809/why-is-processing-a-sorted-array-faster",
    "https://x.example/ann/status/1789012345678901234",
    "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=120s",
    "https://docs.python.org/3/library/urllib.parse.html#urllib.parse.urlsplit",
    "https://news.example/20261231/550e8400-e29b-41d4-a716-446655440000",
    "https://de.wikipedia.org/wiki/Donaudampfschifffahrt",
    "https://html.duckduckgo.com/html/?q=what+is+the+weather+like+in+osaka+in+january",
    f"https://www.youtube.com/playlist?list=PL{'aB3_-xYz' * 4}",
    f"https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PL{'aB3x' * 8}&index=2",
    f"https://docs.google.com/document/d/{'1aB_cD2-eF' * 4}xyz4/edit?usp=sharing#heading=h.gjdgxs",
    f"https://docs.google.com/spreadsheets/d/{'1aBcD2eFgH' * 4}xyz4/edit#gid=1234567890",
    f"https://drive.google.com/drive/folders/{'1aBcD2eFgH' * 3}",
    f"https://www.notion.so/team/My-page-{'0123456789abcdef' * 2}?pvs=4",
    f"https://team.notion.site/{'0123456789abcdef' * 2}?v={'fedcba9876543210' * 2}",
    f"https://gist.github.com/ann/{'0123456789abcdef' * 2}",
    f"https://api.github.com/repos/a/b/commits/{'0123456789' * 4}",
    f"https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/commit/?id={'01234567ab' * 4}",
    f"https://www.semanticscholar.org/paper/Attention-Is-All-You-Need/{'01234567ab' * 4}",
    f"https://files.pythonhosted.org/packages/ab/12/{'01234567ab' * 6}/x-1.0-py3-none-any.whl",
    "https://news.yahoo.co.jp/articles/0123456789abcdef0123456789abcdef01234567",
    "https://news.yahoo.co.jp/articles/0123456789abcdef0123456789abcdef01234567/comments?page=2",
    "https://docs.example/api/AbstractSingletonProxyFactoryBeanConfiguration.html",
]
ODD = [
    "https://news.yahoo.co.jp/search?p=0123456789abcdef0123456789abcdef01234567",
    "https://a.example/articles/0123456789abcdef0123456789abcdef01234567",
    "https://a.example/?q=" + "word+" * 25,
    "https://a.example/" + "a/" * 200,
    "https://a.example/#" + "word-" * 25,
    "https://a.example/x/sk1abcdefghij0123456789",
    "https://a.example/" + "abcdefghij" * 7,
    "https://a.example/" + "abcdefghij" * 3 + "==",
    "https://a.example/?q=" + "abcdefghij" * 3,
    # An id only counts in its own place, on its own site.
    f"https://a.example/document/d/{'1aBcD2eFgH' * 4}/edit",
    f"https://notgist.github.com.a.example/ann/{'0123456789abcdef' * 2}",
    f"https://docs.google.com/forms/x?q={'1aBcD2eFgH' * 4}",
    f"https://github.com/a/{'0123456789abcdef' * 2}",
    f"https://www.youtube.com/watch?v={'aB3x' * 8}",
    f"https://git.kernel.org/x/?q={'01234567ab' * 4}",
    f"https://evilnotion.site/{'0123456789abcdef' * 2}",
    "https://a.example/?tel=+81 90-1234-5678",
    "https://a.example/?card=4111%201111%201111%201111",
    "https://a.example/0123456789abcdef0123456789abcdef01234567",
    "https://a.example/x/4111111111111111",
    "https://a.example/x/4111-1111-1111-1111",
    "https://a.example/x/090-1234-5678",
    "https://a.example/x/+819012345678",
    "https://a.example/ann@mail.example",
    "https://github.com/a/b/issues?q=0123456789abcdef0123456789abcdef01234567",
    "https://a.example/?u=ann%40mail.example",
    "https://a.example/?q=a%0Ab",
    "https://a.example/?q=%2541",
    "https://ann:pw@a.example/",
    "https://" + "ab-cd" * 7 + ".a.example/",
    "https://" + "ab.cd." * 15 + "example/",
    "https://sk1abcdefghij0123456789.a.example/",
    "https://[broken/",
]


@pytest.mark.parametrize("url", [*PLAIN, *ODD])
def test_an_address_with_data_in_it_is_asked_in_auto(url: str) -> None:
    for name, args in (("browser", {"action": "open"}), ("web_fetch", {"question": "What?"})):
        item = {"func_name": name, "func_args": {**args, "url": url}}
        assert auto_floor.needs_person(item) is (url in ODD), name


def _asks(item: dict[str, Any], url: str) -> bool:
    return auto_floor.needs_person({**item, "func_args": {"url": url}})


def test_many_addresses_of_one_site_ask(calls: list[Any]) -> None:
    s = make_session()

    def prepare(i: int, url: str) -> dict[str, Any]:
        if i % 2:  # both tools count together
            return s._prepare_browser("c", {"action": "open", "url": url})
        return s._prepare_web_fetch("c", {"url": url, "question": "?"})

    urls = [f"https://p{i}.a.example/{i}" for i in range(browser.MAX_PER_SITE)]
    for i, url in enumerate(urls * 2):  # the same address again says nothing new
        assert not _asks(prepare(i, url), url)
    more = "https://a.example/more"
    item = prepare(1, more)
    assert _asks(item, more)
    assert not _asks(prepare(0, "https://b.example/"), "https://b.example/")
    s._exec_browser(item)  # a person said yes
    assert not _asks(prepare(1, more + "2"), more + "2")


def test_a_yes_to_web_fetch_counts_from_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    def gone(*_a: Any, **_k: Any) -> Any:
        raise httpx.ConnectError("x")

    monkeypatch.setattr("pebble.core.session.fetch_with_ssrf_guard", gone)
    s = make_session()
    for i in range(browser.MAX_PER_SITE + 1):
        item = s._prepare_web_fetch("c", {"url": f"https://a.example/{i}", "question": "?"})
    assert item["often"]
    s._exec_web_fetch(item)
    assert not s._prepare_web_fetch("c", {"url": "https://a.example/x", "question": "?"})["often"]


def test_the_count_ends_with_the_turn_and_spares_large_sites() -> None:
    opened = browser.Opened()
    for i in range(50):
        assert not opened.often(f"https://en.wikipedia.org/wiki/{i}")
        assert not opened.often(f"https://shop{i}.co.jp/")  # each its own site
    for site in ("shop.co.jp", "abc.io", "shop.com.au"):
        hits = [opened.often(f"https://x{i}.{site}/") for i in range(browser.MAX_PER_SITE + 1)]
        assert hits == [False] * browser.MAX_PER_SITE + [True], site
    assert not opened.often("https://[broken/")
    s = make_session()
    before = s._opened
    with contextlib.suppress(Exception):
        s.send("hello")
    assert s._opened is not before


def _elements(links: int, address: int = 80) -> list[str]:
    url = "https://a.example/" + "x" * address
    return [f'- link "Item number {i}" [ref=e{i}, url={url}{i}]' for i in range(links)]


def test_addresses_do_not_push_elements_out() -> None:
    lines = [*_elements(400), '- button "Next page" [ref=e900]', '- textbox "Search" [ref=e901]']
    bare = [line.split(", url=")[0] + "]" for line in lines[:400]]
    before = "\n".join(bare)[:8_000].count("\n")
    shown = browser._fit("\n".join(lines)).splitlines()
    assert sum("link" in line for line in shown[:-1]) >= before
    assert lines[400] in shown and lines[401] in shown
    assert "use find" in shown[-1] and "without their address" in shown[-1]
    # Whole lines only: no address is ever half there.
    assert set(shown[:-1]) <= {*lines, *bare}
    assert any("url=" in line for line in shown) and len("\n".join(shown)) < 16_200
    assert shown[0] == lines[0]  # what comes first keeps its address
    buttons = [f'- button "Page {i}" [ref=e{i}]' for i in range(1000, 1200)]
    shown = browser._fit("\n".join([*lines, *buttons])).splitlines()
    assert set(buttons) <= set(shown)  # before any address
    assert browser._fit("\n".join(lines[:100])) == "\n".join(lines[:100])


def test_the_model_is_told_when_it_lands_on_another_site(
    calls: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    session = make_session()
    for url, told in (("https://a.example/", True), ("https://www.x.example/y", False)):
        item = session._prepare_browser("c", {"action": "open", "url": url})
        out = session._exec_browser(item)[1]
        assert ("led to another site, https://x.example/" in out) is told


def test_the_judge_sees_the_whole_address(calls: list[Any]) -> None:
    url = "https://a.example/" + "a-b/" * 500
    item = make_session()._prepare_browser("c", {"action": "open", "url": url})
    assert item["judge_args"]["url"] == url and url in item["preview"].replace("\n", "")
