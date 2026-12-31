"""Saved browser logins: whose they are, what is kept, and when a person is asked."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
import yaml
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from pebble.console import browser_logins as tab
from pebble.core import browser, secret_cipher
from pebble.core.approval_mode import may_run_in_auto
from pebble.core.session_ui_base import SessionUIBase
from pebble.core.workstream import WorkstreamKind
from tests._session_helpers import make_session
from tests.test_browser_container import BUY, ROOT, _Fake, server
from tests.test_browser_view import _within

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

ALICE = {"profile": "a" * 64, "key": "QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUE="}
BOB = {"profile": "b" * 64, "key": "QkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkI="}


def cookie(domain: str, name: str = "sid", **more: Any) -> dict[str, Any]:
    return {"name": name, "value": "s3cret", "domain": domain, "path": "/", "secure": True, **more}


# -- container ----------------------------------------------------------------


@pytest.fixture
def box(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Any]:
    """The container over a fake browser with a cookie jar."""
    import asyncio

    import browser_logins as files  # type: ignore[import-not-found]

    fake = _Fake()
    state = SimpleNamespace(fake=fake, jar=[], dir=tmp_path, files=files)

    async def chromium(_pid: int, method: str, **params: Any) -> dict[str, Any]:
        if method == "Storage.setCookies":
            state.jar.extend(
                {**c, "domain": c.get("domain") or c["url"].split("/")[2]}
                for c in params["cookies"]
            )
        return {"cookies": state.jar}

    async def end(*_a: Any) -> None:
        state.jar = []

    monkeypatch.setattr(files, "DIR", tmp_path)
    monkeypatch.setattr(server, "chromium", chromium)
    monkeypatch.setattr(server, "browser_pid", lambda name: 1)
    monkeypatch.setattr(server, "end_browser", end)
    monkeypatch.setattr(server, "run", fake.run)
    monkeypatch.setattr(server, "unsandboxed", lambda: False)
    monkeypatch.setattr(server, "YIELD_SECONDS", 0)
    monkeypatch.setattr(server, "_slots", asyncio.Lock())
    monkeypatch.setattr(server, "TOKEN", "t0ken")
    server.sessions.clear()
    with TestClient(server.app, headers={"Authorization": "Bearer t0ken"}) as client:
        state.client = client
        yield state


def api(box: Any, action: str, who: dict[str, str] = ALICE, **more: Any) -> Any:
    return box.client.post(f"/logins/{action}", json={**who, **more}).json()


def call(
    box: Any, action: str, who: dict[str, str] | None = ALICE, chat: str = "one", **b: Any
) -> Any:
    sent = {"logins": who} if who else {}
    return box.client.post(f"/v1/{chat}/{action}", json={**b, **sent})


def log_in(box: Any, *cookies: dict[str, Any], type_it: bool = True) -> None:
    """Alice takes over, logs in and hands back."""
    with box.client.websocket_connect("/v1/one/watch") as sock:
        sock.send_json({"type": "take"})
        while not (m := sock.receive_json()).get("ready"):
            pass
        assert m["private"]
        if type_it:
            server.sessions["one"].logging_in = True
        box.jar.extend(cookies)
        sock.send_json({"type": "release"})
        while (m := sock.receive_json())["type"] != "held" or m["on"]:
            pass


def open_page(box: Any, who: dict[str, str] | None = ALICE, chat: str = "one") -> Any:
    return call(box, "open", who, chat, url="https://a.example/")


def test_a_login_is_there_again_next_time_and_only_for_its_owner(box: Any) -> None:
    assert api(box, "on") == {"on": True, "sites": []}
    assert open_page(box).status_code == 200
    log_in(box, cookie(".a.example"), cookie(".ads.example"))
    assert [s["site"] for s in api(box, "status")["sites"]] == ["a.example"]

    call(box, "close")
    assert box.jar == []
    open_page(box, chat="two")
    assert [c["domain"] for c in box.jar] == [".a.example"]  # and not the ads'

    # Bob asks in the same chat: the browser with Alice's logins goes away.
    api(box, "on", BOB)
    assert call(box, "look", BOB, "two").status_code == 409
    open_page(box, BOB, "two")
    assert box.jar == [] and api(box, "status", BOB)["sites"] == []


def test_the_logins_need_the_token(box: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    api(box, "on")
    answer = box.client.post("/logins/off", json=ALICE, headers={"Authorization": "Bearer no"})
    assert answer.status_code == 401 and api(box, "status")["on"]
    # And pebble sends it.
    sent: dict[str, Any] = {}

    def post(url: str, **more: Any) -> Any:
        sent.update(more["headers"])
        return SimpleNamespace(status_code=200, json=lambda: {"on": True, "sites": []})

    monkeypatch.setattr(browser.httpx, "post", post)
    monkeypatch.setenv("PEBBLE_BROWSER_TOKEN", "t0ken")
    browser.call_logins("http://box", ALICE, "status", "")
    assert sent == {"Authorization": "Bearer t0ken"}


def test_a_dead_page_holds_up_no_hand_back_with_logins(
    box: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    async def never(*_a: Any) -> dict[str, Any]:
        await asyncio.sleep(3600)
        return {}

    api(box, "on")
    open_page(box)
    monkeypatch.setattr(server, "ASK_SECONDS", 0.05)
    monkeypatch.setattr(server, "run", never)
    with _within(5):
        log_in(box, cookie(".a.example"))
    session = server.sessions["one"]
    assert not session.held and session.turn == 1  # let go once


def test_only_a_site_where_the_person_typed_is_saved(
    box: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server, "LINK_SECONDS", 0.05)
    api(box, "on")
    open_page(box)
    log_in(box, cookie(".a.example"), type_it=False)
    assert api(box, "status")["sites"] == []
    call(box, "look")
    with _within(10), box.client.websocket_connect("/v1/one/watch") as sock:
        sock.send_json({"type": "take"})
        while not sock.receive_json().get("ready"):
            pass
        sock.send_json({"type": "text", "text": "x"})
        sock.send_json({"type": "release"})
        while (m := sock.receive_json())["type"] != "held" or m["on"]:
            pass
    assert [s["site"] for s in api(box, "status")["sites"]] == ["a.example"]


def test_a_container_that_stops_closes_its_browsers_first(box: Any) -> None:
    open_page(box)

    async def stop() -> None:
        async with server.lifespan(server.app):
            pass

    box.client.portal.call(stop)
    assert server.sessions == {}


def test_handing_back_twice_is_once(box: Any) -> None:
    api(box, "on")
    open_page(box)
    session = server.sessions["one"]

    async def twice() -> None:
        import asyncio

        session.held = True
        session.logging_in = True
        await asyncio.gather(server.hand_back(session), server.hand_back(session))

    box.client.portal.call(twice)
    assert session.turn == 1


def test_a_chat_that_became_shared_loses_the_logins(box: Any) -> None:
    api(box, "on")
    open_page(box)
    log_in(box, cookie(".a.example"))
    assert call(box, "read", None).status_code == 409
    open_page(box, None)
    assert box.jar == []


def test_off_until_switched_on(box: Any) -> None:
    open_page(box)
    box.jar.append(cookie(".a.example"))
    call(box, "close")
    assert api(box, "status") == {"on": False, "sites": []}
    assert list(box.dir.iterdir()) == []


def test_only_sites_a_person_typed_on_are_kept(box: Any) -> None:
    api(box, "on")
    open_page(box)
    log_in(box, cookie(".a.example"), type_it=False)
    call(box, "close")
    assert api(box, "status")["sites"] == []


def test_the_file_shows_nothing(box: Any) -> None:
    api(box, "on")
    open_page(box)
    log_in(box, cookie(".a.example"))
    [file] = box.dir.iterdir()
    raw = file.read_bytes()
    assert b"s3cret" not in raw and b"a.example" not in raw
    assert file.stat().st_mode & 0o777 == 0o600
    wrong = box.files.Logins(ALICE["profile"], BOB["key"])
    assert wrong.sites == {} and wrong.cookies == []


@pytest.mark.parametrize("action", ["forget", "off"])
def test_forgetting_also_ends_a_browser_that_is_logged_in(box: Any, action: str) -> None:
    api(box, "on")
    open_page(box)
    log_in(box, cookie(".a.example"))
    left = api(box, action, site="a.example")
    assert left == {"on": action == "forget", "sites": []}
    assert box.jar == [] and not server.sessions
    assert api(box, "status")["sites"] == []
    assert len(list(box.dir.iterdir())) == (1 if action == "forget" else 0)


def test_the_agent_is_told_where_a_login_counts(box: Any) -> None:
    api(box, "on")
    open_page(box)
    assert call(box, "state").json()["login"] is False
    log_in(box, cookie(".a.example"))
    call(box, "look")
    assert call(box, "state").json()["login"] is True
    box.fake.url = "https://other.example/"
    call(box, "look")
    assert call(box, "state").json()["login"] is False


def test_two_chats_do_not_overwrite_each_others_logins(
    box: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server, "MAX_SESSIONS", 3)
    api(box, "on")
    open_page(box)
    log_in(box, cookie(".a.example"))
    open_page(box, chat="two")
    assert list(server.sessions) == ["two"]
    assert [c["domain"] for c in box.jar] == [".a.example"]


@pytest.mark.parametrize(
    "bad",
    [{}, {"profile": "../etc", "key": ALICE["key"]}, {"profile": "a" * 64, "key": "short"}],
)
def test_a_bad_name_or_key_opens_nothing(box: Any, bad: dict[str, str]) -> None:
    assert box.client.post("/logins/on", json=bad).status_code == 400
    assert box.client.post("/v1/one/open", json={"url": "https://a.example/", "logins": bad}).status_code == 400  # fmt: skip
    assert list(box.dir.iterdir()) == []


def test_cookies_go_back_as_they_came(box: Any) -> None:
    logins = box.files.Logins(**ALICE)
    logins.sites = {"a.example": 1}
    logins.cookies = [
        cookie("a.example", "__Host-id", session=True, expires=-1, size=9),
        cookie(".a.example", "wide", expires=time.time() + 99, httpOnly=True, sameSite="Lax"),
        cookie(".a.example", "old", expires=1),
    ]
    host, wide = logins.for_browser()
    assert host["url"] == "https://a.example/" and "domain" not in host
    assert "expires" not in host and "size" not in host
    assert wide["domain"] == ".a.example" and wide["httpOnly"] and wide["sameSite"] == "Lax"


def test_which_pages_a_login_counts_on(box: Any) -> None:
    logins = box.files.Logins(**ALICE)
    logins.update([cookie(".shop.example"), cookie("notshop.example")], {"www.shop.example"})
    assert list(logins.sites) == ["shop.example"]
    assert [c["domain"] for c in logins.cookies] == [".shop.example"]
    for url in ("https://shop.example/x", "http://pay.shop.example/", "https://[bad"):
        assert logins.covers(url)
    for url in ("https://notshop.example/", "https://shop.example.evil.test/", "about:blank"):
        assert not logins.covers(url)


def test_only_the_browser_container_has_the_volume() -> None:
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text())
    users = [n for n, s in compose["services"].items() if "browser-logins" in str(s.get("volumes"))]
    assert users == ["browser"]


# -- pebble -------------------------------------------------------------------


@pytest.fixture
def secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(secret_cipher, "_raw_keys", lambda: ["one secret key"])


def test_every_user_has_their_own_key(secret: None, monkeypatch: pytest.MonkeyPatch) -> None:
    alice, bob = browser.logins_of("alice"), browser.logins_of("bob")
    assert alice and bob and alice == browser.logins_of("alice")
    assert not set(alice.values()) & set(bob.values())
    assert browser.logins_of("") is None
    monkeypatch.setattr(secret_cipher, "_raw_keys", list)
    assert browser.logins_of("alice") is None


def test_logins_only_in_a_chat_the_owner_has_to_themselves(
    secret: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = {"owner_id": "alice", "visibility": "private"}
    members: list[str] = ["alice"]
    storage = SimpleNamespace(
        get_project=lambda _id: project, list_project_members=lambda _id: members
    )
    monkeypatch.setattr("pebble.core.storage._registry.get_storage", lambda: storage)
    chat = make_session(user_id="alice")
    mine = browser.logins_of("alice")
    assert chat._browser_logins() == mine

    chat._project_id = "p"
    assert chat._browser_logins() == mine
    members.append("bob")
    assert chat._browser_logins() is None
    members.remove("bob")
    project["visibility"] = "public"
    assert chat._browser_logins() is None
    storage.get_project = None  # storage fails
    assert chat._browser_logins() is None

    chat._project_id = ""
    chat._acting_user_id = "bob"
    assert chat._browser_logins() is None
    chat._acting_user_id = "alice"
    chat._shared_workstream = True
    assert chat._browser_logins() is None
    chat._shared_workstream = False
    assert chat._browser_logins() == mine
    chat._kind = WorkstreamKind.COORDINATOR
    assert chat._browser_logins() is None


@pytest.mark.parametrize("action", ["click", "fill", "select", "press"])
@pytest.mark.parametrize("login", [True, False])
def test_acting_with_a_login_asks_the_owner_every_time(
    monkeypatch: pytest.MonkeyPatch, action: str, login: bool
) -> None:
    page = {"url": "https://a.example/", "refs": {"e5": BUY["expect"]}, "login": login}
    monkeypatch.setattr(browser.BrowserClient, "call", lambda self, action, **b: page)
    monkeypatch.setattr(browser, "get_browser_url", lambda: "http://gw:8000")
    item = make_session(user_id="alice")._prepare_browser(
        "c", {"action": action, "ref": "e5", "value": "Enter"}
    )
    assert item["needs_approval"]
    assert bool(item.get("every_time")) is login
    assert item.get("approver") == ("alice" if login else None)
    assert ("saved login" in item["preview"]) is login


@pytest.mark.parametrize(
    ("saved", "asks"),
    [
        ({"on": True, "sites": [{"site": "a.example", "saved": 1}]}, True),
        ({"on": True, "sites": []}, False),
        ({"on": False, "sites": []}, False),
        (None, True),  # no answer
    ],
)
def test_opening_a_page_with_saved_logins_is_not_left_to_the_judge(
    monkeypatch: pytest.MonkeyPatch, saved: dict[str, Any] | None, asks: bool
) -> None:
    def post(url: str, json: Any, **_: Any) -> Any:
        assert url == "http://gw:8000/logins/status"  # before the first page too
        return SimpleNamespace(status_code=200 if saved else 503, json=lambda: saved or {})

    monkeypatch.setattr(browser.httpx, "post", post)
    monkeypatch.setattr(browser, "get_browser_url", lambda: "http://gw:8000")
    chat = make_session(user_id="alice")
    monkeypatch.setattr(chat, "_browser_logins", lambda: ALICE)
    step = {"action": "open", "url": "https://a.example/logout"}
    item = chat._prepare_browser("c", step)
    assert item["needs_approval"] and may_run_in_auto(item) is not asks
    # A chat without them does not even ask the container.
    monkeypatch.setattr(chat, "_browser_logins", lambda: None)
    monkeypatch.setattr(browser.httpx, "post", None)
    assert may_run_in_auto(chat._prepare_browser("c", step))


def test_always_and_full_access_do_not_answer_for_a_login(monkeypatch: pytest.MonkeyPatch) -> None:
    ui = SessionUIBase(ws_id="w", user_id="alice")
    ui.auto_approve = True
    ui.auto_approve_tools = {"browser_act"}
    monkeypatch.setattr(ui, "_full_access_armed", lambda: True)
    monkeypatch.setattr(ui, "_wait_for_decision", lambda cycle, must_ask, for_auto: (asked.append(must_ask) or False, False))  # fmt: skip
    asked: list[bool] = []
    item = {
        "call_id": "c", "func_name": "browser", "approval_label": "browser_act",
        "needs_approval": True, "header": "click", "preview": "click",
    }  # fmt: skip
    assert ui.approve_tools([dict(item)])[0] is True and not asked
    assert ui.approve_tools([{**item, "every_time": True}])[0] is False and asked == [True]


def test_the_node_sends_the_key_along_only_when_it_has_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[Any] = []

    def post(url: str, json: Any, **_: Any) -> Any:
        sent.append((url, json))
        return SimpleNamespace(status_code=200, json=dict)

    monkeypatch.setattr(browser.httpx, "post", post)
    browser.BrowserClient("http://gw", "w", logins=ALICE).call("look")
    browser.BrowserClient("http://gw", "w").call("look")
    assert [body for _url, body in sent] == [{"logins": ALICE}, {}]


# -- settings page ------------------------------------------------------------


def test_the_page_is_for_ones_own_logins(secret: None, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[Any] = []

    def call_logins(base: str, logins: Any, action: str, site: str) -> dict[str, Any]:
        asked.append((logins, action, site))
        return {"on": True, "sites": [{"site": "a.example", "saved": 5, "more": "x"}]}

    monkeypatch.setattr(tab, "call_logins", call_logins)
    monkeypatch.setattr(tab, "auth_user_id", lambda request: "alice")
    monkeypatch.setattr(browser, "get_browser_url", lambda: "http://gw:8000")
    app = Starlette(
        routes=[Route("/l", tab.show), Route("/l", tab.change, methods=["POST"])],
    )
    http = TestClient(app)
    shown = {"on": True, "sites": [{"site": "a.example", "saved": 5}]}
    assert http.get("/l").json() == shown
    body = {"action": "forget", "site": "a.example", "user_id": "bob", "profile": "b" * 64}
    assert http.post("/l", content=json.dumps(body)).json() == shown
    mine = browser.logins_of("alice")
    assert asked == [(mine, "status", ""), (mine, "forget", "a.example")]
    for bad in ({"action": "status"}, {"action": "forget"}, {"action": "../v1/one/open"}):
        assert http.post("/l", content=json.dumps(bad)).status_code == 400
    monkeypatch.setattr(browser, "get_browser_url", lambda: "")
    assert http.get("/l").json() == {"unavailable": "No browser is set up."}
    assert len(asked) == 2
