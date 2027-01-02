"""The overview of the cluster looks again who may see which chat."""

from __future__ import annotations

import asyncio
import json
import queue
import time
from types import SimpleNamespace
from typing import Any

import pytest

from pebble.console import server as console
from pebble.console.collector import ClusterCollector, NodeSnapshot
from pebble.core import web_helpers
from pebble.core.storage import get_storage
from pebble.server import WebUI
from tests.test_open_connections import _request

PANE, HELD, OPEN = "a1" * 16, "b2" * 16, "c3" * 16


@pytest.fixture
def cluster(tmp_db: Any, monkeypatch: Any) -> Any:
    """Bob's pane, alice's chat in her project p1 (still open to all), and one of nobody."""
    store = get_storage()
    store.create_project("p1", "Plans", "alice", visibility="public")
    store.register_workstream(PANE, user_id="bob")
    store.register_workstream(HELD, user_id="alice", project_id="p1")
    monkeypatch.setattr(web_helpers, "RECHECK_SECONDS", 0.05)
    monkeypatch.setattr(web_helpers, "ASK_AGAIN_SECONDS", 0.05)
    collector = ClusterCollector(storage=store)
    collector._nodes["n1"] = NodeSnapshot(node_id="n1", server_url="http://n1")
    collector._apply_snapshot(
        "n1",
        {
            "workstreams": [
                {"id": PANE, "name": "pane", "state": "idle", "user_id": "bob"},
                {"id": HELD, "name": "plans", "state": "idle", "user_id": "alice"}
                | {"project_id": "p1"},
                {"id": OPEN, "name": "open", "state": "idle"},
            ]
        },
    )
    return collector


def _ask(cluster: Any, person: str = "bob", *more: str) -> Any:
    request = _request(person, ("read", *more))
    request.app.state.collector = cluster
    return request


def _watch(cluster: Any, *steps: Any, person: str = "bob", more: Any = ()) -> list[Any]:
    """All that *person* is sent; each step is done 0.3 s after the one before."""

    async def run() -> list[Any]:
        response = await console.cluster_events_sse(_ask(cluster, person, *more))
        stream: Any = response.body_iterator  # type: ignore[attr-defined]
        seen: list[Any] = []

        async def read() -> None:
            async for part in stream:
                seen.append(json.loads(part["data"]))

        reading = asyncio.create_task(read())
        for step in (*steps, lambda: None):
            end = time.monotonic() + 0.3
            while time.monotonic() < end:
                cluster._fanout({"type": "tick"})  # or the stream waits 5 s for an event
                await asyncio.sleep(0.02)
            step()
        reading.cancel()
        cluster._fanout({"type": "tick"})  # lets go of the thread that waits for one
        await asyncio.wait({reading})
        await stream.aclose()
        return [event for event in seen if event["type"] != "tick"]

    return asyncio.run(run())


def _ids(snapshot: Any) -> set[str]:
    return {ws["id"] for node in snapshot["nodes"] for ws in node["workstreams"]}


def _state(cluster: Any, ws_id: str, **more: Any) -> None:
    event = {"type": "ws_state", "ws_id": ws_id, "state": "idle", "content": "a word", **more}
    cluster._apply_delta("n1", event)


def _visibility(value: str) -> Any:
    return lambda: get_storage().update_project("p1", visibility=value)


def test_a_chat_goes_and_comes_with_the_access(cluster: Any) -> None:
    seen = _watch(
        cluster,
        lambda: _state(cluster, HELD),
        _visibility("private"),
        lambda: _state(cluster, HELD),
        _visibility("public"),
        lambda: _state(cluster, HELD),
    )
    assert [e["type"] for e in seen] == [
        "snapshot",
        "cluster_state",
        "snapshot",
        "snapshot",
        "cluster_state",
    ]
    assert [_ids(seen[i]) for i in (0, 2, 3)] == [{PANE, HELD, OPEN}, {PANE, OPEN}] + [
        {PANE, HELD, OPEN}
    ]
    assert seen[2]["overview"]["workstreams"] == 2


def test_who_keeps_the_access_is_sent_nothing_new(cluster: Any) -> None:
    for person, more in (("alice", ()), ("gateway", ("service",))):
        _visibility("public")()
        seen = _watch(cluster, _visibility("private"), person=person, more=more)
        assert [e["type"] for e in seen] == ["snapshot"]


def test_one_failed_look_changes_nothing(cluster: Any, monkeypatch: Any) -> None:
    store = get_storage()
    look, left = store.get_project, [0]

    def shaky(project_id: str) -> Any:
        if left[0]:
            left[0] -= 1
            raise RuntimeError("down")
        return look(project_id)

    monkeypatch.setattr(store, "get_project", shaky)
    seen = _watch(cluster, lambda: left.__setitem__(0, 1), lambda: _state(cluster, HELD))
    assert [e["type"] for e in seen] == ["snapshot", "cluster_state"] and left == [0]
    seen = _watch(cluster, lambda: left.__setitem__(0, 2))
    assert [HELD in _ids(e) for e in seen] == [True, False, True]  # it comes back by itself


def test_a_chat_closed_out_of_sight_stays_unmentioned(cluster: Any) -> None:
    def close() -> None:
        # The snapshot is without it before the news of it is read.
        cluster._nodes["n1"].workstreams.pop(HELD)

    def tell() -> None:
        cluster._fanout({"type": "ws_closed", "ws_id": HELD, "name": "plans"})

    _visibility("private")()
    seen = _watch(cluster, close, tell)
    assert [e["type"] for e in seen] == ["snapshot"]


def test_a_pane_that_goes_on_with_another_chat(cluster: Any) -> None:
    _state(cluster, PANE, held_ws_id=HELD)
    assert PANE in _ids(_watch(cluster)[0])
    _visibility("private")()
    assert PANE not in _ids(_watch(cluster)[0])
    _state(cluster, PANE, held_ws_id=PANE)
    # It does so while bob looks: the very first word of it is not for him.
    seen = _watch(
        cluster,
        lambda: cluster._apply_delta(
            "n1", {"type": "ws_rename", "ws_id": PANE, "name": "plans", "held_ws_id": HELD}
        ),
        lambda: _state(cluster, PANE, held_ws_id=HELD),
    )
    assert PANE in _ids(seen[0]) and "plans" not in str(seen) and "a word" not in str(seen)


def test_the_lists_look_at_the_held_chat_too(cluster: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(console, "_coordinator_rows", lambda _r: [])
    _state(cluster, PANE, held_ws_id=HELD)

    def lists(person: str) -> list[bool]:
        every = asyncio.run(console.cluster_workstreams(_ask(cluster, person)))
        request = _ask(cluster, person)
        request.scope["path_params"] = {"node_id": "n1"}
        node = asyncio.run(console.cluster_node_detail(request))
        return [PANE in str(json.loads(r.body)["workstreams"]) for r in (every, node)]

    assert lists("bob") == [True, True]
    _visibility("private")()
    assert lists("bob") == [False, False] and lists("alice") == [True, True]


def test_the_live_details_are_those_of_the_held_chat(cluster: Any, monkeypatch: Any) -> None:
    entry = {"ws_id": PANE, "held_ws_id": HELD, "state": "idle", "activity": "a word"}

    async def payload(*_: Any) -> Any:
        return {"workstreams": [entry]}

    monkeypatch.setattr(console, "_get_server_url", lambda *_: "http://n1")
    monkeypatch.setattr(console, "_proxy_auth_headers", lambda _r: {})

    def live(person: str) -> Any:
        request = _ask(cluster, person)
        request.app.state.dashboard_cache = SimpleNamespace(get=payload)
        request.app.state.proxy_client = None
        return asyncio.run(console._fetch_live_block(request, {"node_id": "n1"}, PANE))

    assert live("bob")["activity"] == "a word"
    _visibility("private")()
    assert live("bob") is None and live("alice")["activity"] == "a word"


def test_a_node_says_which_chat_a_pane_holds(tmp_db: Any, monkeypatch: Any) -> None:
    said: queue.Queue[Any] = queue.Queue()
    pane = SimpleNamespace(session=SimpleNamespace(ws_id=HELD))
    monkeypatch.setattr(WebUI, "_global_queue", said)
    monkeypatch.setattr(WebUI, "_workstream_mgr", SimpleNamespace(get=lambda _id: pane))
    ui = WebUI(ws_id=PANE, user_id="bob")
    ui._broadcast_state("idle")
    ui.on_rename("plans")
    assert [said.get_nowait()["held_ws_id"] for _ in range(2)] == [HELD, HELD]
