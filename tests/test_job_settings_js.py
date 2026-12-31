"""Settings, Coding jobs: what the page shows, run in node, and its route."""

from __future__ import annotations

import asyncio
import json
import shutil
from types import SimpleNamespace
from typing import Any

import pytest

from pebble.console import server
from tests.settings_page import open_page
from tests.test_settings_js import _ROOT

_needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
_CODE = _ROOT / "console/static/job_settings.js"
_JOBS = "/v1/api/admin/coding-jobs"


def _job(**more: Any) -> dict[str, Any]:
    return {
        "ws_id": "w1",
        "name": "Fix the login",
        "state": "attention",
        "persona": "coder",
        "node_id": "n1",
        "repo": "r-1",
        "repo_name": "shop",
        "env": "python",
        "model": "big",
    } | more


def _run(*jobs: dict[str, Any], steps: str = "", **more: Any) -> dict[str, Any]:
    stats = {"total": len(jobs), "active": 2, "awaiting_approval": 1, "repos": 1}
    replies = {_JOBS: {"jobs": [*jobs], "stats": stats}}
    return open_page(
        _CODE,
        "coding-jobs",
        steps,
        replies=replies,
        rights=more.pop("rights", "admin.users"),
        **more,
    )


@_needs_node
def test_a_job_says_where_it_works_and_how_far_it_is() -> None:
    text = _run(_job())["text"]
    assert "Fix the login|shop · python · coder · big · on n1||Waiting for an answer" in text
    assert "1 chat · 1 repository · 2 active · 1 waiting for an answer" in text


@_needs_node
def test_what_is_unknown_is_left_out_or_shown_as_it_is() -> None:
    bare = _job(name="", repo_name="", env="", persona="", model="", node_id="", state="odd")
    assert "w1|r-1||odd" in _run(bare)["text"]
    assert "The latest 100 chats" in _run(*[_job()] * 100)["text"]


@_needs_node
def test_no_jobs_a_refusal_and_refresh() -> None:
    assert "No chat works in a repository yet" in _run()["text"]
    assert "Could not load the coding jobs" in _run(refuse=_JOBS)["text"]
    assert _run(_job(), steps='await press("Refresh");')["read"] == [_JOBS] * 2


@_needs_node
def test_only_with_the_right() -> None:
    assert _run(_job(), rights="project.read")["read"] == []


def test_the_route_names_the_repository(monkeypatch: pytest.MonkeyPatch) -> None:
    jobs = [{"repo": "r-1", "state": "running"}, {"repo": "gone", "state": "attention"}]
    storage = SimpleNamespace(
        coding_jobs=lambda limit: jobs,
        list_repos=lambda enabled_only: (
            [] if enabled_only else [{"repo_id": "r-1", "name": "shop"}]
        ),
    )
    monkeypatch.setattr(
        "pebble.core.web_helpers.require_storage_or_503", lambda request: (storage, None)
    )
    monkeypatch.setattr("pebble.core.auth.require_permission", lambda request, right: None)
    answer = json.loads(bytes(asyncio.run(server.admin_coding_jobs(None)).body))  # type: ignore[arg-type]
    assert [j["repo_name"] for j in answer["jobs"]] == ["shop", ""]
    assert answer["stats"] == {"total": 2, "active": 2, "awaiting_approval": 1, "repos": 2}
