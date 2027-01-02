"""Saved browser logins: whose they are, what is kept, and when a person is asked."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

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
    state = SimpleNamespace(fake=fake, jar=[], dir=tmp_path, files=files, broken=False)

    async def chromium(address: str, method: str, **params: Any) -> dict[str, Any]:
        if address != "the first browser":
            raise OSError("no browser")
        if method == "Storage.setCookies":
            if state.broken:
                raise OSError("no answer")
            if any(c["name"] == "bad" for c in params["cookies"]):
                raise files.RefusedError(method)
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
    monkeypatch.setattr(server, "control", lambda pid: "the first browser")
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
            server.sessions["one"].typed_on.add("a.example")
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


def saved(box: Any, who: dict[str, str] = ALICE) -> list[str]:
    return [s["site"] for s in api(box, "status", who)["sites"]]


def meanwhile(box: Any, body: dict[str, Any], change: Any) -> Any:
    """The answer to an ``open`` that waited for the person, who did *change*."""
    import asyncio

    async def both() -> Any:
        session = server.sessions["one"]
        session.held = True
        session.free.clear()
        ask = SimpleNamespace(path_params={"session": "one", "action": "open"}, json=None)

        async def json_() -> Any:
            return {"url": "https://a.example/", **body}

        ask.json = json_
        waiting = asyncio.create_task(server.handle(ask))
        await asyncio.sleep(0.05)
        await change(session)
        session.held = False
        session.free.set()
        return await waiting

    return box.client.portal.call(both)


async def _post(action: str, who: dict[str, str], **more: Any) -> None:
    async def body() -> Any:
        return {**who, **more}

    await server.logins_api(SimpleNamespace(path_params={"action": action}, json=body))


@pytest.mark.parametrize("action", ["off", "forget"])
def test_a_waiting_agent_does_not_bring_back_what_was_forgotten(box: Any, action: str) -> None:
    api(box, "on")
    open_page(box)
    log_in(box, cookie(".a.example"))
    answer = meanwhile(box, {"logins": ALICE}, lambda _s: _post(action, ALICE, site="a.example"))
    assert answer.status_code == 200
    assert box.jar == [] and saved(box) == []
    call(box, "close")
    assert api(box, "status") == {"on": action == "forget", "sites": []}


@pytest.mark.parametrize("action", ["off", "forget"])
def test_a_browser_saves_nothing_that_was_forgotten_since(box: Any, action: str) -> None:
    old = box.files.Logins(**ALICE)
    old.save()
    old.update([cookie(".a.example"), cookie(".b.example")], {"a.example", "b.example"})
    now = old.fresh()
    now.delete() if action == "off" else now.forget("a.example")
    old.update([cookie(".a.example"), cookie(".b.example")], set())
    assert list(old.fresh().sites) == ([] if action == "off" else ["b.example"])
    assert old.fresh().on is (action == "forget")
    assert [c["domain"] for c in old.fresh().cookies] == ([] if action == "off" else [".b.example"])


@pytest.mark.parametrize("who", [BOB, None])
def test_a_browser_that_got_logins_meanwhile_is_not_for_others(
    box: Any, monkeypatch: pytest.MonkeyPatch, who: dict[str, str] | None
) -> None:
    open_page(box)
    logins = box.files.Logins(**ALICE)
    acquire = server.acquire

    async def late(name: str, given: Any) -> Any:
        session = await acquire(name, given)
        session.logins = logins  # Alice handed back just now
        box.jar.append(cookie(".a.example"))
        return session

    monkeypatch.setattr(server, "acquire", late)
    before = len(box.fake.log)
    assert call(box, "read", who).status_code == 409
    assert len(box.fake.log) == before and box.jar == [] and not server.sessions


def test_an_address_is_not_opened_unasked_once_a_login_is_there(box: Any) -> None:
    api(box, "on")
    open_page(box)
    page = {"url": "https://b.example/", "personal": False}  # the node asked before
    assert call(box, "state").json()["personal"] is False
    assert call(box, "open", **page).status_code == 200
    server.sessions["one"].logins.sites["a.example"] = 1
    assert call(box, "state").json()["personal"] is True
    assert call(box, "open", **page).status_code == 409


def test_other_sites_cannot_send_forms_with_a_saved_login(box: Any) -> None:
    logins = box.files.Logins(**ALICE)
    logins.cookies = [cookie(".a.example"), cookie(".a.example", "any", sameSite="None")]
    assert [c["sameSite"] for c in logins.for_browser()] == ["Lax", "None"]


def test_only_https_sites_are_saved(box: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "LINK_SECONDS", 0.05)
    api(box, "on")
    open_page(box)
    box.jar.append(cookie(".a.example"))
    box.jar.append(cookie(".plain.example"))
    with _within(10), box.client.websocket_connect("/v1/one/watch") as sock:
        for url in ("http://plain.example/", "https://a.example/"):
            server.sessions["one"].url = url
            sock.send_json({"type": "take"})
            while not sock.receive_json().get("ready"):
                pass
            sock.send_json({"type": "text", "text": "x"})
            sock.send_json({"type": "release"})
            while (m := sock.receive_json())["type"] != "held" or m["on"]:
                pass
            assert saved(box) == ([] if url.startswith("http:") else ["a.example"])


@pytest.mark.parametrize("first", ["switch on", "log in"])
def test_switching_on_counts_for_the_open_browser(box: Any, first: str) -> None:
    open_page(box)
    if first == "switch on":
        api(box, "on")
        log_in(box, cookie(".a.example"))
    else:
        with box.client.websocket_connect("/v1/one/watch") as sock:
            sock.send_json({"type": "take"})
            while not sock.receive_json().get("ready"):
                pass
            server.sessions["one"].typed_on.add("a.example")
            box.jar.append(cookie(".a.example"))
            sock.send_json({"type": "release"})
            while (m := sock.receive_json())["type"] != "held" or m["on"]:
                pass
        api(box, "on")
    assert "one" in server.sessions and saved(box) == ["a.example"]


def test_switching_on_does_not_count_for_a_chat_with_others(box: Any) -> None:
    open_page(box)
    call(box, "look", None)  # somebody else's turn, or nobody's
    api(box, "on")
    assert server.sessions["one"].logins is None


def test_logins_that_did_not_load_are_not_overwritten(box: Any) -> None:
    logins = box.files.Logins(**ALICE)
    logins.save()
    logins.update([cookie(".a.example")], {"a.example"})
    box.broken = True
    assert open_page(box).status_code == 500
    box.broken = False
    assert not server.sessions and saved(box) == ["a.example"]
    open_page(box)
    assert [c["domain"] for c in box.jar] == [".a.example"]


def test_one_bad_cookie_does_not_stop_the_others(box: Any) -> None:
    logins = box.files.Logins(**ALICE)
    logins.save()
    all_ = [cookie(".a.example", n) for n in ("one", "bad", "two")]
    logins.update(all_, {"a.example"})
    assert open_page(box).status_code == 200
    assert sorted(c["name"] for c in box.jar) == ["one", "two"]


def test_switching_off_while_a_browser_closes_does_not_stop_the_cleaning_up(
    box: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    api(box, "on")
    open_page(box)
    session = server.sessions["one"]

    async def chromium(*_a: Any, **_k: Any) -> dict[str, Any]:
        box.files.Logins(**ALICE).delete()
        session.logins = None
        return {"cookies": [cookie(".a.example")]}

    monkeypatch.setattr(server, "chromium", chromium)
    session.used = -1e9
    box.client.portal.call(server.reap_one, session)
    assert not server.sessions and api(box, "status") == {"on": False, "sites": []}


def test_one_browser_that_cannot_be_closed_does_not_keep_the_others(
    box: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    seen: list[str] = []

    async def reap_one(s: Any) -> None:
        seen.append(s)
        raise RuntimeError

    async def end_strays(suspects: set[int]) -> set[int]:
        cleaned.append(f"strays {len(suspects)}")
        return {*suspects, len(suspects)}

    cleaned: list[str] = []
    real = asyncio.sleep
    monkeypatch.setattr(server, "reap_one", reap_one)
    monkeypatch.setattr(server, "all_sessions", lambda: [SimpleNamespace(logins=None)] * 2)
    monkeypatch.setattr(server, "forget_unused", lambda in_use: cleaned.append("files"))
    monkeypatch.setattr(server, "end_strays", end_strays)

    async def rounds() -> None:
        monkeypatch.setattr(server.asyncio, "sleep", lambda _s: real(0))
        task = asyncio.create_task(server.reap())
        while len(seen) < 4:
            await real(0)
        task.cancel()

    with _within(10):
        box.client.portal.call(rounds)
    assert cleaned[:4] == ["strays 0", "files", "strays 1", "files"]


def save_first(box: Any) -> None:
    logins = box.files.Logins(**ALICE)
    logins.save()
    logins.update([cookie(".a.example")], {"a.example"})


def test_a_browser_without_the_saved_logins_does_not_lose_them(box: Any) -> None:
    open_page(box, None)  # a watch
    save_first(box)
    for _ in range(2):  # from the second call on it is known whose logins they are
        assert call(box, "read").status_code == 200
    assert server.sessions["one"].logins is None
    call(box, "close")
    assert saved(box) == ["a.example"]


@pytest.mark.parametrize("turn", [0, 1])
def test_a_browser_the_person_used_is_not_closed_for_the_logins(box: Any, turn: int) -> None:
    open_page(box, None)
    save_first(box)
    before = server.sessions["one"]
    before.turn = turn
    assert open_page(box).status_code == 200
    assert (server.sessions["one"] is before) is (turn == 1)
    assert bool(box.jar) is (turn == 0)


def test_nothing_opens_when_no_cookie_is_taken(box: Any) -> None:
    logins = box.files.Logins(**ALICE)
    logins.save()
    logins.update([cookie(".a.example", "bad")], {"a.example"})
    assert open_page(box).status_code == 500
    assert not server.sessions and saved(box) == ["a.example"]


def test_logins_are_read_again_right_before_the_browser_gets_them(
    box: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_first(box)
    acquire = server.acquire

    async def late(name: str, given: Any) -> Any:
        session = await acquire(name, given)
        box.files.Logins(**ALICE).delete()
        return session

    monkeypatch.setattr(server, "acquire", late)
    assert open_page(box).status_code == 200
    assert box.jar == [] and server.sessions["one"].logins is None


def test_off_and_on_again_while_saving_starts_empty(
    box: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    api(box, "on")
    open_page(box)
    session = server.sessions["one"]

    async def chromium(*_a: Any, **_k: Any) -> dict[str, Any]:
        session.logins = None
        box.files.Logins(**ALICE).delete()
        box.files.Logins(**ALICE).save()
        return {"cookies": [cookie(".a.example")]}

    monkeypatch.setattr(server, "chromium", chromium)
    box.client.portal.call(server.keep_logins, session, {"a.example"})
    assert api(box, "status") == {"on": True, "sites": []}


@pytest.mark.parametrize("when", ["loading", "opening"])
def test_a_browser_closed_while_it_opens_leaves_nothing(
    box: Any, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    api(box, "on")
    ended: list[str] = []
    real_load, real_run = server.load_logins, box.fake.run

    async def end(name: str) -> None:
        ended.append(name)

    async def load(session: Any) -> None:
        await real_load(session)
        if when == "loading":
            await server.close(session)

    async def run(name: str, *args: str) -> Any:
        if when == "opening" and args == ("open", "https://a.example/"):
            await server.close(server.sessions[name])
        return await real_run(name, *args)

    monkeypatch.setattr(server, "end_browser", end)
    monkeypatch.setattr(server, "load_logins", load)
    monkeypatch.setattr(server, "run", run)
    assert open_page(box).status_code == 409
    assert ended == ["one", "one"]  # again, for what the command started since
    opened = ("one", "open", "https://a.example/") in box.fake.log
    assert opened is (when == "opening")


def test_a_new_browser_waits_until_the_old_one_is_gone(
    box: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    monkeypatch.setattr(server, "MAX_SESSIONS", 2)
    open_page(box)
    old = server.sessions["one"]

    async def both() -> Any:
        go = asyncio.Event()

        async def end(_name: str) -> None:
            await go.wait()

        monkeypatch.setattr(server, "end_browser", end)
        closing = asyncio.create_task(server.close(old))
        await asyncio.sleep(0)
        waiting = asyncio.create_task(server.acquire("one"))
        await asyncio.sleep(0.05)
        early = waiting.done()
        go.set()
        await closing
        return early, await waiting

    with _within(10):
        early, new = box.client.portal.call(both)
    assert not early and new is not old and server.sessions["one"] is new


CHROMIUM = "/usr/lib/chromium/chromium"


def test_which_browsers_are_strays(tmp_path: Path) -> None:
    import browser_logins as files  # type: ignore[import-not-found]

    def process(pid: int, parent: int, session: str, *argv: str) -> None:
        (tmp_path / str(pid)).mkdir()
        env = f"AGENT_BROWSER_DAEMON=1\0AGENT_BROWSER_SESSION={session}\0" if session else "A=b\0"
        (tmp_path / str(pid) / "environ").write_text(env)
        (tmp_path / str(pid) / "cmdline").write_text("\0".join(argv) + "\0")
        (tmp_path / str(pid) / "stat").write_text(f"{pid} (a) b) S {parent} 1 1")

    process(1, 0, "", "python")
    process(10, 1, "open", "agent-browser")
    process(11, 10, "open", CHROMIUM, "--user-data-dir=/tmp/agent-browser-a")
    process(12, 1, "open", "/usr/lib/chromium/chrome_crashpad_handler", "--user-data-dir=x")
    process(20, 1, "open", CHROMIUM, "--user-data-dir=/tmp/agent-browser-b")
    process(30, 1, "gone", "agent-browser")
    process(31, 30, "gone", CHROMIUM, "--user-data-dir=/tmp/agent-browser-c")
    process(32, 31, "gone", CHROMIUM, "--type=gpu", "--user-data-dir=/tmp/agent-browser-c")
    (tmp_path / "40").mkdir()  # ended meanwhile
    folder = files.Path("/tmp")
    gone = {30: None, 31: folder / "agent-browser-c", 32: None}
    # One that is just starting looks like 20 for a moment.
    assert files.strays({"open"}, set(), tmp_path) == (gone, {20})
    again = {**gone, 20: folder / "agent-browser-b"}
    assert files.strays({"open"}, {11, 12, 20}, tmp_path) == (again, {20})


def test_strays_are_ended_with_their_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    profile = tmp_path / "agent-browser-x"
    profile.mkdir()
    ended: list[int] = []
    monkeypatch.setitem(server.sessions, "one", server.Session("one"))
    asked: list[Any] = []

    def strays(*args: Any) -> Any:
        asked.append(args)
        return {7: profile, 8: None}, {9}

    monkeypatch.setattr(server, "strays", strays)
    monkeypatch.setattr(server.os, "kill", lambda pid, _signal: ended.append(pid))
    assert asyncio.run(server.end_strays({5})) == {9}
    assert asked == [({"one"}, {5})]  # never one of an open session
    assert ended == [7, 8] and not profile.exists()


def test_chromiums_home_is_the_folder_that_is_deleted() -> None:
    import subprocess

    script = (ROOT / "pebble/deploy/browser/chromium-sandboxed").read_text()
    assert script.count("exec /usr/bin/chromium") == 1
    script = script.replace("exec /usr/bin/chromium", 'echo "$HOME"; exit; :')
    done = subprocess.run(
        ["bash", "-c", script, "chromium", "--user-data-dir=/tmp/profile x"],
        env={"HOME": "/home/browser", "BROWSER_PROXY": "p", "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
    )
    assert done.stdout.strip() == "/tmp/profile x", done.stderr


def test_forgetting_on_an_old_page_does_not_switch_it_on(box: Any) -> None:
    assert api(box, "forget", site="a.example") == {"on": False, "sites": []}
    assert list(box.dir.iterdir()) == []


def test_other_signed_in_sites_are_offered(box: Any) -> None:
    api(box, "on")
    open_page(box)
    box.jar += [cookie(".sso.example", httpOnly=True), cookie(".ads.example", httpOnly=True)]
    box.jar += [cookie(".a.example"), cookie(".news.example")]
    with _within(10), box.client.websocket_connect("/v1/one/watch") as sock:

        def until(kind: str) -> Any:
            while (m := sock.receive_json())["type"] != kind:
                pass
            return m

        sock.send_json({"type": "take"})
        while not until("held")["ready"]:
            pass
        session = server.sessions["one"]
        session.typed_on.add("a.example")
        session.visited |= {"login.sso.example", "news.example", "a.example"}
        sock.send_json({"type": "release"})
        assert until("offer")["sites"] == ["sso.example"]
        assert saved(box) == ["a.example"]
        sock.send_json({"type": "keep", "sites": ["sso.example", "ads.example", 5]})
        assert until("offer")["sites"] == []
    assert saved(box) == ["a.example", "sso.example"]


def test_files_nobody_used_for_months_are_deleted(box: Any) -> None:
    import os

    for who in (ALICE, BOB):
        box.files.Logins(**who).save()
    for file in box.dir.iterdir():
        os.utime(file, (1, 1))
    box.files.forget_unused({BOB["profile"]})
    assert [f.stem for f in box.dir.iterdir()] == [BOB["profile"]]


def test_a_browsers_folder_goes_with_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    monkeypatch.setattr(server.Path, "home", lambda: tmp_path)
    (tmp_path / ".agent-browser").mkdir()
    (tmp_path / ".agent-browser" / "one.pid").write_text("999999999")
    for name, left in (("agent-browser-chrome-1", False), ("other", True)):
        profile = tmp_path / name
        (profile / "Downloads").mkdir(parents=True)
        monkeypatch.setattr(server, "folder", lambda pid, p=profile: p)
        asyncio.run(server.end_browser("one"))
        assert profile.exists() is left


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
        session.typed_on.add("a.example")
        await asyncio.gather(server.hand_back(session), server.hand_back(session))

    box.client.portal.call(twice)
    assert session.turn == 1


@pytest.mark.parametrize("first", ["read", "open"])
def test_a_chat_that_became_shared_loses_the_logins(box: Any, first: str) -> None:
    api(box, "on")
    open_page(box)
    log_in(box, cookie(".a.example"))
    if first == "read":
        assert call(box, "read", None).status_code == 409
    assert open_page(box, None).status_code == 200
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
    logins.save()
    logins.update([cookie(".shop.example"), cookie("notshop.example")], {"www.shop.example"})
    assert list(logins.sites) == ["shop.example"]
    assert [c["domain"] for c in logins.cookies] == [".shop.example"]
    odd = ("about:blank", "blob:https://notshop.example/1", "data:text/html,x", "", "https://[bad")
    for url in ("https://shop.example/x", "http://pay.shop.example/", *odd):
        assert logins.covers(url)
    for url in ("https://notshop.example/", "https://shop.example.evil.test/"):
        assert not logins.covers(url)
    logins.forget("shop.example")
    assert not logins.covers("about:blank")  # nothing is saved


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
    chat._db_senders_loaded = True
    mine = browser.logins_of("alice")
    assert chat._browser_logins() is None  # a watch or a schedule: nobody wrote
    chat.person_writing = "alice"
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
    chat.person_writing = "bob"
    assert chat._browser_logins() is None
    chat.person_writing = "alice"
    # Who wrote here cannot be read.
    chat._db_senders_loaded, chat._senders_dirty = False, True
    monkeypatch.setattr(chat, "_load_persisted_senders", set)
    assert chat._browser_logins() is None
    chat._db_senders_loaded = True
    chat._shared_workstream = True
    assert chat._browser_logins() is None
    chat._shared_workstream = False
    assert chat._browser_logins() == mine
    chat._others_wrote = True  # also if their messages were taken back
    assert chat._browser_logins() is None
    chat._others_wrote = False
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
        if url.endswith("/state"):  # no page yet
            return SimpleNamespace(status_code=409, json=dict)
        assert url == "http://gw:8000/logins/status"  # before the first page too
        return SimpleNamespace(status_code=200 if saved else 503, json=lambda: saved or {})

    monkeypatch.setattr(browser.httpx, "post", post)
    monkeypatch.setattr(browser, "get_browser_url", lambda: "http://gw:8000")
    chat = make_session(user_id="alice")
    monkeypatch.setattr(chat, "_browser_logins", lambda: ALICE)
    step = {"action": "open", "url": "https://a.example/logout"}
    item = chat._prepare_browser("c", step)
    assert item["needs_approval"] and may_run_in_auto(item) is not asks
    assert item.get("approver") == ("alice" if asks else None)
    # A chat without them does not ask for them.
    monkeypatch.setattr(chat, "_browser_logins", lambda: None)
    saved = {"on": True, "sites": [{"site": "a.example", "saved": 1}]}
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
    monkeypatch.setattr(tab, "person_id", lambda request: person)
    person = "alice"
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
    person = ""  # a coordinator
    assert http.post("/l", content=json.dumps(body)).status_code == 403
    person = "alice"
    monkeypatch.setattr(browser, "get_browser_url", lambda: "")
    assert http.get("/l").json() == {"unavailable": "No browser is set up."}
    assert len(asked) == 2


def test_the_console_serves_the_page() -> None:
    from pebble.console.server import create_app

    app = create_app(collector=MagicMock(), jwt_secret="x" * 32, auth_storage=MagicMock())
    v1 = next(r for r in app.routes if getattr(r, "path", "") == "/v1")
    served = {
        (method, r.endpoint)
        for r in v1.routes
        if getattr(r, "path", "") == "/api/browser/logins"
        for method in r.methods
    }
    assert {("GET", tab.show), ("POST", tab.change)} <= served


def test_changing_it_needs_more_than_reading() -> None:
    from pebble.core.auth import required_scope

    for path in ("/api/browser/logins", "/v1/api/browser/logins"):
        assert required_scope("POST", path) == "write"
        assert required_scope("GET", path) == "read"


def test_a_deleted_users_logins_are_deleted(secret: None, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    asked: list[Any] = []

    def call_logins(base: str, logins: Any, action: str, site: str) -> dict[str, Any]:
        asked.append((logins, action))
        raise browser.BrowserUnavailableError("off")  # does not stop the deleting

    monkeypatch.setattr(tab, "call_logins", call_logins)
    monkeypatch.setattr(browser, "get_browser_url", lambda: "http://gw:8000")
    request: Any = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    asyncio.run(tab.forget_user(request, "bob"))
    assert asked == [(browser.logins_of("bob"), "off")]


def test_deleting_a_user_deletes_their_logins(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    from pebble.console import server as console
    from pebble.core import audit, auth, web_helpers

    there = True
    storage = SimpleNamespace(
        get_user=lambda _id: {},
        delete_user=lambda _id: there,
        list_scheduled_tasks=list,
        get_user_permissions=lambda _id: set(),
        list_user_capabilities=lambda _id: [],
        role_ids_by_user=dict,
        list_roles=list,
    )
    asked: list[str] = []

    async def forget_user(_request: Any, user_id: str) -> None:
        asked.append(user_id)

    monkeypatch.setattr(web_helpers, "require_storage_or_503", lambda _r: (storage, None))
    monkeypatch.setattr(auth, "require_permission", lambda *_a: None)
    monkeypatch.setattr(audit, "record_audit", lambda *_a: None)
    monkeypatch.setattr(console, "_audit_context", lambda _r: ("admin", ""))
    monkeypatch.setattr(tab, "forget_user", forget_user)
    ann = auth.AuthResult("ann", frozenset({"approve"}), "jwt")
    request: Any = SimpleNamespace(
        state=SimpleNamespace(auth_result=ann), path_params={"user_id": "bob"}
    )
    assert asyncio.run(console.admin_delete_user(request)).status_code == 200
    there = False
    assert asyncio.run(console.admin_delete_user(request)).status_code == 404
    assert asked == ["bob"]
