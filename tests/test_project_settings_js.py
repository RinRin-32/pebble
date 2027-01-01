"""Settings, Projects: what the pages show and what a change sends, run in node."""

from __future__ import annotations

import shutil
from typing import Any

import pytest

from tests.settings_page import open_page
from tests.test_settings_js import _ROOT

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")

_CODE = _ROOT / "console/static/project_settings.js"
_PROJECTS = "/v1/api/projects"
_ALL = "project.read,project.create,project.write,project.delete,admin.users"
_USERS = [{"user_id": u, "username": n} for u, n in (("me", "Kim"), ("u2", "Lee"), ("u3", "Ira"))]


def _project(**more: Any) -> dict[str, Any]:
    return {
        "project_id": "p1",
        "name": "Boat",
        "owner_id": "me",
        "visibility": "private",
        "state": "active",
    } | more


def _run(
    page: str,
    steps: str = "",
    project: dict[str, Any] | None = None,
    members: tuple[str, ...] = (),
    rights: str = _ALL,
    has: dict[str, Any] | None = None,
    **more: Any,
) -> dict[str, Any]:
    p = project or _project()
    url = _PROJECTS + "/p1"
    replies: dict[str, Any] = {
        _PROJECTS + "?include_archived=1": {"projects": [p]},
        _PROJECTS: {"project_id": "new1"},
        url: p,
        url + "/members": {"members": [*members]},
        url + "/members/u2": {"members": []},
        url + "/resources": has or {},
        "/v1/api/admin/users": {"users": _USERS},
    }
    return open_page(_CODE, page, steps, replies=replies, rights=rights, **more)


@pytest.mark.parametrize(
    ("project", "words"),
    [
        (_project(), "Boat|Yours · Only for its members"),
        (_project(state="archived"), "Archived"),
        (_project(owner_id="u2", visibility="public"), "Boat|For everybody"),
    ],
)
def test_the_list_says_what_is_special(project: dict[str, Any], words: str) -> None:
    assert words in _run("projects", project=project)["text"]


def test_a_project_is_added_only_with_the_right_and_opens() -> None:
    assert "Add a project" in _run("projects")["text"]
    assert "Add a project" not in _run("projects", rights="project.read")["text"]
    run = _run("project-new", 'await set("Name", " Car "); await press("Add");')
    assert run["sent"] == [["POST", _PROJECTS, {"name": "Car", "visibility": "private"}]]
    assert run["opened"] == ["project-new1"]
    run = _run("project-new", 'await press("Add");')
    assert "It needs a name" in run["text"] and run["sent"] == []


def test_only_what_changed_is_sent() -> None:
    """A member may rename it, but a visibility in the request is refused."""
    lees = _project(owner_id="u2")
    steps = (
        'out.who = named("Who sees it").disabled; await set("Name", "Ship"); await press("Save");'
    )
    run = _run("project-p1", steps, lees, members=("me",))
    assert run["sent"] == [["PATCH", _PROJECTS + "/p1", {"name": "Ship"}]] and run["who"] is True
    run = _run("project-p1", 'await press("Save");')
    assert run["sent"] == [] and run["opened"] == ["projects"]
    run = _run("project-p1", 'await set("Who sees it", "public"); await press("Save");')
    assert run["sent"][0][2] == {"visibility": "public"}


@pytest.mark.parametrize(
    ("project", "members", "rights"),
    [
        (_project(owner_id="u2", visibility="public"), (), _ALL),
        (_project(), (), "project.read"),
    ],
)
def test_who_may_only_look_is_offered_nothing(
    project: dict[str, Any], members: tuple[str, ...], rights: str
) -> None:
    steps = 'out.name = named("Name").disabled;'
    run = _run("project-p1", steps, project, members, rights)
    assert run["name"] is True
    for word in ("Save", "Archive", "Delete", "Add a member", "Remove"):
        assert word not in run["text"].split("|"), word


def test_a_member_may_archive_but_not_delete_or_choose_people() -> None:
    lees = _project(owner_id="u2")
    run = _run("project-p1", 'await press("Archive");', lees, members=("me", "u3"))
    assert run["sent"] == [["PATCH", _PROJECTS + "/p1", {"state": "archived"}]]
    for word in ("Delete", "Add a member", "Remove"):
        assert word not in run["text"].split("|"), word


def test_an_archived_one_comes_back() -> None:
    run = _run("project-p1", 'await press("Bring it back");', _project(state="archived"))
    assert run["sent"][0][2] == {"state": "active"} and run["said"] == ["Project is back"]


def test_people_are_added_and_removed() -> None:
    url = _PROJECTS + "/p1/members"
    steps = 'out.free = named("Add a member").kids.map((o) => o.own);'
    run = _run("project-p1", steps + 'await set("Add a member", "u3");', members=("u2",))
    assert run["free"] == ["Choose…", "Ira"]  # neither the owner nor who is in already
    assert run["sent"] == [["POST", url, {"user_id": "u3"}]]
    run = _run("project-p1", 'await press("Remove: Lee");', members=("u2",))
    assert run["sent"] == [["DELETE", url + "/u2", None]] and "Member" not in run["text"].split("|")


def test_without_the_right_for_users_people_have_no_name() -> None:
    rights = _ALL.replace(",admin.users", "")
    run = _run("project-p1", "", members=("4f2a9c8b77aa",), rights=rights)
    assert "You|Owner" in run["text"]
    assert "Another person (4f2a9c)|Member" in run["text"]
    assert "4f2a9c8b" not in run["text"]
    assert "you also need the right for users" in run["text"]
    assert "/v1/api/admin/users" not in run["read"]


def test_what_is_in_it_is_listed_and_files_open_at_their_node() -> None:
    chats = [
        {
            "ws_id": "w1",
            "title": "Sails",
            "kind": "interactive",
            "node_id": "n 1",
            "state": "attention",
        },
        {"ws_id": "w2", "name": "Crew", "kind": "coordinator", "node_id": None, "state": "odd"},
    ]
    files = [
        {"ws_id": "w1", "attachment_id": "a1", "filename": "map.png", "size_bytes": 2048},
        {"ws_id": "w2", "attachment_id": "a2", "filename": "<b>.txt", "size_bytes": 5},
    ]
    has = {"workstreams": chats, "attachments": files, "memory_count": 1}
    steps = 'out.links = root.all().filter((e) => e.tag === "a").map((a) => a.href);'
    run = _run("project-p1", steps, has=has)
    for words in (
        "2 chats",
        "Sails|Waiting for an answer",
        "Crew|Coordinator · odd",
        "2.0 KB",
        "<b>.txt|5 B",
        "1 memory",
    ):
        assert words in run["text"], words
    assert run["links"] == [
        "/node/n%201/v1/api/workstreams/w1/attachments/a1/content",
        "/v1/api/workstreams/w2/attachments/a2/content",
    ]
    text = _run("project-p1")["text"]
    assert "No chats" in text and "No files" in text and "0 memories" in text


@pytest.mark.parametrize("visibility", ["private", "public"])
def test_deleting_asks_first_and_says_what_happens_to_the_chats(visibility: str) -> None:
    project = _project(visibility=visibility)
    run = _run("project-p1", 'await press("Delete");', project)
    assert run["sent"] == [["DELETE", _PROJECTS + "/p1", None]] and run["opened"] == ["projects"]
    assert ("no longer kept to its members" in run["asked"][0]) == (visibility == "private")
    assert _run("project-p1", 'await press("Delete");', project, agree=False)["sent"] == []


def test_a_refusal_is_said_and_nothing_is_called_done() -> None:
    run = _run("project-p1", 'await press("Archive");', refuse="PATCH")
    assert run["said"] == ["No, not this"] and run["opened"] == []
