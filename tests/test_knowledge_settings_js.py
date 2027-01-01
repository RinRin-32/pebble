"""Settings, Knowledge and Map of skills: pictures, lists and notes, run in node."""

from __future__ import annotations

import asyncio
import base64
import json
import re
import shutil
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote

import pytest

from pebble.console import server
from tests.settings_page import open_page
from tests.test_settings_js import _ROOT

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")

_CODE = _ROOT / "console/static/knowledge_settings.js"
_NOTES = "/v1/api/admin/knowledge"
_SKILLS = "/v1/api/admin/skills/graph"

# What is drawn: every node of the picture with its look, place and words.
_DRAWN = """
    const nodes = () => root.all().filter((e) => e.tag === "g");
    out.nodes = nodes().map((g) => ({
      tip: g.kids[0].own, look: g.attrs.class, r: Number(g.kids[1].attrs.r),
      fill: g.kids[1].attrs.fill, at: [g.kids[1].attrs.cx, g.kids[1].attrs.cy],
      words: g.kids[2]?.own, tab: g.attrs.tabindex,
    }));
    out.lines = root.all().filter((e) => e.tag === "line").map((e) => e.attrs.class);
    out.groups = root.all().filter((e) => e.attrs.class === "map-group-name").map((e) => e.own);
"""


def _page(title: str) -> str:
    return "note-" + base64.urlsafe_b64encode(title.encode()).decode().rstrip("=")


def _note(title: str, **more: Any) -> dict[str, Any]:
    note = {"title": title, "kind": "note", "repo_id": "shop", "summary": "", "color": ""}
    return note | {"links_out": 0, "links_in": 0} | more


def _knowledge(
    notes: list[dict[str, Any]],
    edges: tuple[tuple[str, str], ...] = (),
    frontier: list[dict[str, Any]] | None = None,
    steps: str = _DRAWN,
    **more: Any,
) -> dict[str, Any]:
    data = {
        "notes": notes,
        "edges": [{"from": a, "to": b} for a, b in edges],
        "frontier": frontier or [],
        "stats": {"notes": len(notes), "links": 1, "orphans": 2, "frontier": 3},
    }
    rights = more.pop("rights", "admin.users")
    return open_page(_CODE, "knowledge", steps, replies={_NOTES: data}, rights=rights, **more)


def test_the_picture_shows_notes_links_and_what_is_missing() -> None:
    run = _knowledge(
        [_note("A", summary="About A"), _note("B"), _note("C", repo_id="boat")],
        (("A", "B"), ("A", "Later"), ("gone", "B")),
    )
    looks = {n["tip"]: n["look"] for n in run["nodes"]}
    assert looks == {
        "A (note)\nAbout A": "map-node",
        "B (note)": "map-node",
        "C (note)": "map-node map-node--alone",
        "Later\nNot written yet": "map-node map-node--missing",
    }
    assert run["lines"] == ["map-line", "map-line map-line--missing"]
    assert run["groups"] == ["shop · 2", "boat · 1", "No repository · 1"]
    assert run["nodes"][0]["r"] > run["nodes"][1]["r"] > run["nodes"][2]["r"]
    assert "3 notes · 1 link · 2 without links · 3 not written yet" in run["text"]


def test_the_same_notes_make_the_same_picture_with_all_nodes_in_it() -> None:
    notes = [_note(f"n{i}", repo_id=f"r{i % 4}") for i in range(30)]
    first, second = _knowledge(notes)["nodes"], _knowledge(notes)["nodes"]
    assert first == second
    places = {tuple(n["at"]) for n in first}
    assert len(places) == 30
    assert all(52 <= float(x) <= 948 and 30 <= float(y) <= 600 - 34 for x, y in places)


@pytest.mark.parametrize("name", ["constructor", "__proto__", "toString"])
def test_a_repository_may_have_any_name(name: str) -> None:
    run = _knowledge([_note("A", repo_id=name), _note("B")])
    assert sorted(run["groups"]) == sorted([f"{name} · 1", "shop · 1"])
    assert all(re.fullmatch("#[0-9a-f]{6}", n["fill"]) for n in run["nodes"])
    run = _skills(_skill("s", repo=name))
    assert len(run["nodes"]) == 1 and f"s|{name} · never ran" in run["text"]


def test_only_a_plain_colour_is_used_and_most_notes_decide() -> None:
    bad = _knowledge([_note("A", color="url(//evil)"), _note("B", color="red")])["nodes"]
    assert all(re.fullmatch("#[0-9a-f]{6}", n["fill"]) for n in bad)
    colours = ["#111111", "#222222", "#222222", ""]
    run = _knowledge([_note(f"n{i}", color=c) for i, c in enumerate(colours)])
    assert [n["fill"] for n in run["nodes"]] == ["#111111", "#222222", "#222222", "#222222"]


def test_a_large_vault_draws_the_most_linked_and_says_so() -> None:
    notes = [_note(f"n{i}") for i in range(70)]
    run = _knowledge(notes, (("n68", "n69"),))
    drawn = {n["tip"]: n for n in run["nodes"]}
    assert len(drawn) == 60 and {"n68 (note)", "n69 (note)"} <= {*drawn}
    assert "Only the 60 with the most links, of 70" in run["text"]
    # The names of notes with few links would lie on top of each other.
    assert "words" not in drawn["n69 (note)"]
    assert "Only the" not in _knowledge(notes[:60])["text"]


def test_a_note_opens_from_the_picture_and_the_list() -> None:
    title = "Größe: a/b? ??>>~~"
    steps = """
        const g = root.all().find((e) => e.tag === "g");
        let stopped = 0;
        const key = (k) => g.on.keydown({ key: k, preventDefault: () => stopped++ });
        g.on.click(); key("Enter"); key(" "); key("a"); out.stopped = stopped;
        visible(root).find((e) => e.tag === "button" && e.text().includes("Größe")).on.click();
    """
    run = _knowledge([_note(title)], steps=steps)
    assert run["opened"] == [_page(title)] * 4 and run["stopped"] == 2


def test_search_finds_by_every_word_of_a_note() -> None:
    notes = [_note("One", kind="plan"), _note("Two", summary="Boats", links_in=2, links_out=1)]
    search = """const s = named("Search notes"); s.value = "%s"; s.on.input();
        out.list = root.lastChild.lastChild.text();"""
    found = _knowledge(notes, steps=search % " BOAT ")["list"]
    assert "Two|note · shop · 1 link · linked from 2 · Boats" in found and "One" not in found
    assert "One" in _knowledge(notes, steps=search % "plan")["list"]
    assert "Nothing found" in _knowledge(notes, steps=search % "zzz")["list"]


def test_what_is_not_written_yet_is_listed() -> None:
    names = [{"title": f"T{i}", "count": 2 - i % 2} for i in range(10)]
    text = _knowledge([_note("A")], frontier=names)["text"]
    assert "T0|Linked from 2 notes" in text and "T7|Linked from 1 note" in text
    assert "T8" not in text and "And 2 more" in text


def test_an_empty_vault_a_refusal_and_the_right() -> None:
    assert "There are no notes yet" in _knowledge([])["text"]
    assert "Could not load the notes" in _knowledge([], refuse=_NOTES)["text"]
    assert _knowledge([], rights="admin.skills")["read"] == []


# ----- one note -----


def _open(title: str, reply: dict[str, Any], steps: str = "", **more: Any) -> dict[str, Any]:
    url = _NOTES + "/note?title=" + quote(title, safe="")
    rights = more.pop("rights", "admin.users")
    return open_page(_CODE, _page(title), steps, replies={url: reply}, rights=rights, **more)


def _full(**more: Any) -> dict[str, Any]:
    note = {"found": True, "title": "A", "kind": "design", "summary": "Short", "repo": "shop"}
    return note | {"tags": ["web"], "body": "", "links": [], "backlinks": []} | more


def test_a_note_shows_its_text_and_leads_on() -> None:
    body = "See [[B]] <b>and</b>\n[[ C | the sea ]], [[D#Part]], `[[Example]]`."
    steps = 'await press("B"); await press(" the sea "); await press("D");'
    run = _open("A", _full(body=body, links=["B", "C", "D"], backlinks=["Z"]), steps)
    assert run["heads"] == [{"label": "A", "lead": "Short"}]
    assert "design · shop · web" in run["text"]
    assert "See |B| <b>and</b>\n| the sea |, |D|, `|[[Example]]|`." in run["text"]
    assert "Links to|" in run["text"] and "Linked from|" in run["text"]
    assert run["opened"] == [_page("B"), _page("C"), _page("D")]


def test_a_note_names_its_repository() -> None:
    text = _open("A", _full(repo="0a1b2c", repo_name="boat"))["text"]
    assert "design · boat · web" in text and "0a1b2c" not in text


@pytest.mark.parametrize(("repo", "name"), [("r-1", "shop"), ("typed", ""), ("", "")])
def test_the_route_names_the_repository(
    monkeypatch: pytest.MonkeyPatch, repo: str, name: str
) -> None:
    found = SimpleNamespace(
        title="A", kind="note", summary="", tags=[], repo_id=repo, ws_id="", body="", links=[]
    )
    repos = {"r-1": {"name": "shop"}}
    web = "pebble.core.web_helpers.require_storage_or_503"
    storage = SimpleNamespace(get_repo=repos.get)
    monkeypatch.setattr(web, lambda request: (storage, None))
    monkeypatch.setattr("pebble.core.auth.require_permission", lambda request, right: None)
    monkeypatch.setattr("pebble.core.knowledge.read_note", lambda title: found)
    monkeypatch.setattr("pebble.core.knowledge.neighbours", lambda title: {})
    request = SimpleNamespace(query_params={"title": "A"})
    answer = json.loads(bytes(asyncio.run(server.admin_knowledge_note(request)).body))  # type: ignore[arg-type]
    assert (answer["repo"], answer["repo_name"]) == (repo, name)


def test_a_note_nobody_wrote_a_refusal_and_the_right() -> None:
    assert "Not written yet" in _open("Größe", {"found": False})["text"]
    assert "Could not load this note" in _open("A", _full(), refuse="note")["text"]
    assert _open("A", _full(), rights="admin.skills")["read"] == []


# ----- the skills -----


def _skill(name: str, **more: Any) -> dict[str, Any]:
    skill = {"name": name, "skill_id": name + "-1", "repo": "", "invoked": 0, "reasons": []}
    flags = {"archived": False, "candidate": False, "doomed": False}
    return skill | {"invoked_sessions": 0, "pulled": 0} | flags | more


def _skills(
    *skills: dict[str, Any],
    edges: tuple[tuple[str, str], ...] = (),
    steps: str = _DRAWN,
    rights: str = "admin.users,admin.skills",
    **more: Any,
) -> dict[str, Any]:
    data = {
        "skills": [*skills],
        "edges": [{"skill": a, "note": b} for a, b in edges],
        "stats": {"skills": len(skills), "invoked": 1, "candidates": 2, "archived": 3},
    }
    return open_page(_CODE, "skills-graph", steps, replies={_SKILLS: data}, rights=rights, **more)


def test_a_skill_is_drawn_by_how_often_it_ran_not_was_sent() -> None:
    run = _skills(
        _skill("ran", invoked=4, invoked_sessions=1, pulled=1),
        _skill("sent", pulled=90, candidate=True, reasons=["never invoked"]),
        _skill("old", archived=True, candidate=True, repo="shop"),
        _skill("bad", doomed=True),
        edges=(("ran", "Proof"), ("sent", "Proof"), ("gone", "Other")),
    )
    nodes = {n["words"]: n for n in run["nodes"]}
    assert nodes["ran"]["r"] > nodes["sent"]["r"] == nodes["old"]["r"] > nodes["Proof"]["r"]
    looks = {name: n["look"].removeprefix("map-node").strip() for name, n in nodes.items()}
    assert looks == {
        "ran": "",
        "sent": "map-node--fading",
        "old": "map-node--archived",
        "bad": "map-node--doomed",
        "Proof": "map-node--alone",
    }
    assert len(run["lines"]) == 2
    text = run["text"]
    assert "ran|For every repository · ran 4 times in 1 chat · sent out 1 time" in text
    assert "sent out 90 times · Could go to the archive · never invoked" in text
    assert "old|shop · never ran · sent out 0 times · In the archive" in text
    assert "4 skills · 1 ran at least once · 2 could go to the archive · 3 in the archive" in text


def test_a_skill_opens_only_for_who_may_see_it() -> None:
    steps = _DRAWN + "for (const g of nodes()) g.on.click?.();"
    run = _skills(_skill("a"), edges=(("a", "Proof"),), steps=steps)
    assert run["opened"] == ["skill-a-1", _page("Proof")]
    run = _skills(_skill("a"), edges=(("a", "Proof"),), steps=steps, rights="admin.users")
    assert run["opened"] == [_page("Proof")]
    assert [n.get("tab") for n in run["nodes"]] == [None, "0"]


def test_no_skills_and_a_refusal() -> None:
    assert "There is no skill yet" in _skills()["text"]
    assert "Could not load the skills" in _skills(refuse=_SKILLS)["text"]
