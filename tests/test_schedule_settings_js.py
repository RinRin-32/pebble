"""Settings, Schedules and watches: what is shown and what a change sends."""

from __future__ import annotations

import shutil
from typing import Any

import pytest

from tests.test_people_settings_js import _run

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")

_URL = "/v1/api/admin/schedules"
_WATCHES = "/v1/api/admin/watches"
_RIGHTS = "read,admin.schedules,admin.watches"
_PLAN: dict[str, Any] = {
    "task_id": "a1",
    "name": "Morning",
    "description": "",
    "schedule_type": "cron",
    "cron_expr": "30 6 * * 1,5",
    "at_time": "",
    "target_mode": "auto",
    "model": "",
    "skill": "",
    "persona": "",
    "project_id": "",
    "initial_message": "Say hello",
    "auto_approve": False,
    "auto_approve_tools": [],
    "notify_targets": [],
    "enabled": True,
    "next_run": "2027-01-04T06:30:00",
    "last_run": None,
    "problem": "",
}
_LISTS = {
    "/v1/api/models": {"models": [{"alias": "big", "model": "big-1"}], "default_alias": "big"},
    "/v1/api/admin/skills": {"skills": [{"name": "news"}]},
    "/v1/api/personas": {
        "personas": [
            {"name": "chat", "display_name": "Chat", "applies_to_kinds": ["interactive"]},
            {"name": "lead", "display_name": "Lead", "applies_to_kinds": ["coordinator"]},
        ]
    },
    "/v1/api/projects": {"projects": [{"project_id": "p1", "name": "Garden"}]},
    f"{_URL}/preview": {"valid": True, "next": ["2027-01-04T06:30:00+00:00"], "error": ""},
}
_CHOOSE = """
    const choose = (label, value) => {
      const input = root.all().find((e) => e.tag === "label" && e.kids[0].own === label).kids[1];
      input.value = value; input.on.change?.();
    };
"""


def _page(
    page: str = "schedule-a1",
    steps: str = "",
    *,
    rights: str = _RIGHTS,
    refuse: str = "",
    plans: list[dict[str, Any]] | None = None,
    also: dict[str, Any] | None = None,
    **plan: Any,
) -> dict[str, Any]:
    known = _LISTS | {
        _URL: {"schedules": [_PLAN | plan] if plans is None else plans},
        f"{_URL}/a1/runs?limit=50": {"runs": []},
        _WATCHES: {"watches": []},
    }
    out = _run(page, _CHOOSE + steps, rights=rights, refuse=refuse, also=known | (also or {}))
    out["sent"] = [s for s in out["sent"] if not s[1].endswith("/preview")]
    return out


# ----- the list -----
def test_each_part_needs_its_own_right() -> None:
    both = _page("automation")["text"]
    assert "|Schedules|" in both and "|Watches|" in both
    assert "|Watches|" not in _page("automation", rights="read,admin.schedules")["text"]
    assert "|Schedules|" not in _page("automation", rights="read,admin.watches")["text"]
    # One schedule's page is for who may see schedules.
    assert _page(rights="read,admin.watches")["text"] == ""


def test_the_list_in_plain_words() -> None:
    text = _page("automation")["text"]
    assert "Morning|Mon, Fri at 06:30 UTC, next " in text
    assert "Morning|Mon, Fri at 06:30 UTC, off" in _page("automation", enabled=False)["text"]
    wrong = _page("automation", problem="Because.")["text"]
    assert "Morning|Does not run now. Because." in wrong
    assert "No schedules yet" in _page("automation", plans=[])["text"]
    steps = "shown().find((e) => e.on.click && e.text().includes('Morning')).on.click();"
    assert _page("automation", steps)["opened"] == ["schedule-a1"]


@pytest.mark.parametrize(
    ("pattern", "words"),
    [
        ("5 7 * * *", "Every day at 07:05 UTC"),
        ("0 7 * * 7,1", "Sun, Mon at 07:00 UTC"),
        ("0 7 31 * *", "Every month on day 31 at 07:00 UTC"),
        ("0 */1 * * *", "Every hour"),
        ("*/20 * * * *", "Every 20 minutes"),
        ("0 */24 * * *", "Every 24 hours"),
        # These run at other times than "every 90 minutes" or "every 5 hours" says.
        ("*/90 * * * *", "Pattern */90 * * * *"),
        ("*/60 * * * *", "Pattern */60 * * * *"),
        ("0 */5 * * *", "Pattern 0 */5 * * *"),
        ("0 9 * * MON-FRI", "Pattern 0 9 * * MON-FRI"),
    ],
)
def test_a_stored_pattern_is_read_and_saved_as_it_was(pattern: str, words: str) -> None:
    out = _page(steps="await press('Change'); await press('Save');", cron_expr=pattern)
    assert words in _page(cron_expr=pattern)["text"]
    ((method, url, body),) = out["sent"]
    assert (method, url) == ("PUT", f"{_URL}/a1")
    assert body["cron_expr"] == pattern.replace("7,1", "0,1") and body["schedule_type"] == "cron"


# ----- one schedule -----
def test_nothing_is_lost_when_something_else_is_changed() -> None:
    """Also values that are not in the lists, or whose list may not be read."""
    stored = {
        "model": "gone",
        "skill": "secret",
        "persona": "lead",
        "project_id": "p9",
        "target_mode": "node-7",
        "description": "Every week",
        "auto_approve": True,
        "notify_targets": [{"channel_type": "slack", "user_id": "U1"}],
    }
    steps = "await press('Change'); fill('Name', 'Evening'); await press('Save');"
    out = _page(steps=steps, also={"/v1/api/admin/skills": {}}, **stored)
    ((_, _, body),) = out["sent"]
    assert body["name"] == "Evening" and {k: body[k] for k in stored} == stored
    # The list of tools and the switch have no field here, so they are not sent.
    assert "enabled" not in body and "auto_approve_tools" not in body


def test_once_is_in_ones_own_time_and_sent_as_utc() -> None:
    steps = "await press('Change'); await press('Save');"
    out = _page(steps=steps, schedule_type="at", cron_expr="", at_time="2027-03-01T10:15:00+00:00")
    body = out["sent"][0][2]
    assert (body["schedule_type"], body["at_time"]) == ("at", "2027-03-01T10:15:00+00:00")


def test_the_switch_saves_at_once_and_a_refusal_is_said() -> None:
    out = _page(steps="tick('Switched on'); await wait();")
    assert out["sent"] == [["PUT", f"{_URL}/a1", {"enabled": False}]]
    assert out["said"] == ["Switched off"]
    out = _page(steps="tick('Switched on'); await wait();", refuse="/a1")
    assert out["said"] == ["No, not this"]


def test_a_refused_change_keeps_what_was_typed() -> None:
    steps = "await press('Change'); fill('Name', 'Evening'); await press('Save');"
    steps += "said.push(root.all().find((e) => e.value === 'Evening') ? 'kept' : 'lost');"
    out = _page(steps=steps, refuse="/a1")
    assert out["said"] == ["kept"] and "No, not this" in out["text"]


def test_delete() -> None:
    assert _page(steps="await press('Delete: Morning');")["sent"] == [
        ["DELETE", f"{_URL}/a1", None]
    ]
    assert "not there any more" in _page(plans=[])["text"]


def test_runs() -> None:
    runs = [
        {"started": "2027-01-01T06:30:00", "node_id": f"n{i}", "status": "dispatched"}
        for i in range(12)
    ]
    runs[0] |= {"status": "failed", "error": "Not allowed"}
    also = {f"{_URL}/a1/runs?limit=50": {"runs": runs}}
    text = _page(also=also)["text"]
    assert "|on n0: Not allowed|" in text and "|Failed|" in text and "|Started|" in text
    assert "on n9" in text and "on n10" not in text
    assert "on n11" in _page(steps="await press('Show all 12');", also=also)["text"]
    assert "It has not run yet" in _page()["text"]


def test_what_is_wrong_is_at_the_top() -> None:
    text = _page(problem="Because.")["text"]
    assert text.index("It does not run now|Because.") < text.index("Say hello")


def test_runs_that_do_not_load_leave_the_rest() -> None:
    steps = """
      const real = authFetch;
      globalThis.authFetch = async (url, o) =>
        url.includes('/runs') ? { ok: false, json: async () => ({}) } : real(url, o);
      tick('Switched on'); await wait();
    """
    text = _page(steps=steps)["text"]
    assert "Say hello" in text and "Could not load the runs" in text


# ----- a new one -----
_NEW = "await press('New schedule'); fill('Name', 'N');" + (
    "root.all().find((e) => e.tag === 'textarea').value = 'Do it';"
)


@pytest.mark.parametrize(
    ("choice", "sent"),
    [
        ("fill('At, in UTC', '08:05');", ("cron", "5 8 * * *")),
        (
            "choose('It runs', 'weekly'); for (const d of ['Fri', 'Mon']) { const i = root.all()"
            ".find((e) => e.tag === 'label' && e.kids[1] === d).kids[0]; i.checked = true; i.on.change(); }",
            ("cron", "0 6 * * 1,5"),
        ),
        ("choose('It runs', 'monthly'); fill('On day', '31');", ("cron", "0 6 31 * *")),
        ("choose('It runs', 'interval');", ("cron", "0 */4 * * *")),
        (
            "choose('It runs', 'interval'); fill('Every', '10'); choose('Of these', 'minutes');",
            ("cron", "*/10 * * * *"),
        ),
    ],
)
def test_a_new_schedule(choice: str, sent: tuple[str, str]) -> None:
    out = _page("automation", _NEW + choice + "await press('Make it');")
    ((method, url, body),) = out["sent"]
    assert (method, url) == ("POST", _URL)
    assert (body["schedule_type"], body["cron_expr"]) == sent
    assert body["auto_approve"] is False and body["target_mode"] == "auto"


@pytest.mark.parametrize(
    ("choice", "words"),
    [
        ("fill('Name', ' ');", "The name is missing"),
        ("root.all().find((e) => e.tag === 'textarea').value = '';", "Say what the agent"),
        ("choose('It runs', 'weekly');", "Choose at least one day"),
        ("choose('It runs', 'monthly'); fill('On day', '32');", "a number from 1 to 31"),
        ("choose('It runs', 'interval'); fill('Every', '0');", "Every how many?"),
        ("choose('It runs', 'interval'); fill('Every', '5');", "fit into a day"),
        (
            "choose('It runs', 'interval'); choose('Of these', 'minutes'); fill('Every', '90');",
            "fit into an hour",
        ),
        (
            "choose('It runs', 'interval'); choose('Of these', 'minutes'); fill('Every', '60');",
            "fit into an hour",
        ),
        ("choose('It runs', 'once');", "Choose a day and a time"),
        ("choose('It runs', 'cron');", "The pattern is missing"),
    ],
)
def test_what_is_missing_is_said_and_not_sent(choice: str, words: str) -> None:
    out = _page("automation", _NEW + choice + "await press('Make it');")
    assert not out["sent"] and words in out["text"]


def test_a_node_needs_its_name() -> None:
    steps = _NEW + "choose('Where', 'node'); await press('Make it');"
    out = _page("automation", steps)
    assert not out["sent"] and "The name of the node is missing" in out["text"]


def test_the_next_times_are_asked_and_only_ordinary_personas_offered() -> None:
    steps = "await press('New schedule'); await new Promise((d) => setTimeout(d, 300));"
    text = _page("automation", steps)["text"]
    assert "Next, in your time: " in text and "Standard (big)" in text
    assert "|Chat|" in text and "|Lead|" not in text
    wrong = {f"{_URL}/preview": {"valid": False, "next": [], "error": "No such day"}}
    assert "No such day" in _page("automation", steps, also=wrong)["text"]


def test_a_late_answer_does_not_cover_a_newer_choice() -> None:
    steps = """
      let answer;
      const real = authFetch;
      globalThis.authFetch = (url, o) => url.endsWith('/preview')
        ? new Promise((done) => (answer = () => done(real(url, o)))) : real(url, o);
      await press('New schedule'); await new Promise((d) => setTimeout(d, 300));
      choose('It runs', 'weekly'); answer(); await wait();
    """
    text = _page("automation", steps)["text"]
    assert "Choose at least one day" in text and "Next, in your time" not in text


def test_a_place_that_was_removed_is_not_told() -> None:
    steps = """
      await press('Change');
      const line = root.all().find((e) => e.kids[2]?.attrs?.['aria-label'] === 'Remove: this place');
      line.remove = () => {};
      await press('Remove: this place'); await press('Save');
    """
    out = _page(steps=steps, notify_targets=[{"channel_type": "slack", "user_id": "U1"}])
    assert out["sent"][0][2]["notify_targets"] == []


def test_who_is_told() -> None:
    steps = """
      await press('Add a place'); await press('Add a place');
      const [first] = root.all().filter((e) => e.attrs['aria-label'] === 'ID in that app');
      first.value = ' 42 ';
      root.all().find((e) => e.attrs['aria-label'] === 'Where to').value = 'discord user_id';
      await press('Make it');
    """
    body = _page("automation", _NEW + steps)["sent"][0][2]
    assert body["notify_targets"] == [{"channel_type": "discord", "user_id": "42"}]


# ----- watches -----
_WATCH = {
    "watch_id": "ab",
    "name": "Build",
    "node_id": "n1",
    "command": "gh run list",
    "interval_secs": 300,
    "poll_count": 3,
    "max_polls": 10,
    "stop_on": "it is green",
    "active": True,
}


def test_watches() -> None:
    also = {
        _WATCHES: {"watches": [_WATCH, _WATCH | {"name": "Old", "active": False, "node_id": "n2"}]}
    }
    text = _page("automation", also=also)["text"]
    assert "Build|every 5 min, 3 of 10 looks, until it is green, on n1|gh run list" in text
    assert "|Done" in text and "All nodes" in text
    only = _page("automation", "choose('On which node', 'n2'); await wait();", also=also)["text"]
    assert "|Old|" in only and "|Build|" not in only
    out = _page("automation", "await press('Stop: Build');", also=also)
    assert out["sent"] == [["POST", f"{_WATCHES}/ab/cancel", {"node_id": "n1"}]]
    assert out["said"] == ["Watch stopped"]
    assert "No watches." in _page("automation")["text"]


def test_tools_that_run_unasked_are_named() -> None:
    assert "asks before a step that needs approval|" in _page()["text"]
    text = _page(auto_approve_tools=["bash", "write_file"])["text"]
    assert "needs approval, except for bash, write_file|" in text
    text = _page(auto_approve=True, auto_approve_tools=["bash"])["text"]
    assert "never asks|" in text and "except" not in text


_ONCE: dict[str, Any] = {"schedule_type": "at", "cron_expr": "", "enabled": False}
_RAN = _ONCE | {"at_time": "2026-01-01T06:00:00", "last_run": "2026-01-01T06:00:05"}


@pytest.mark.parametrize(
    ("plan", "on"),
    [
        (_RAN, True),
        # Somebody switched these off; a change leaves them so.
        (_ONCE | {"at_time": "2099-01-01T06:00:00"}, None),
        (_RAN | {"at_time": "2099-01-01T06:00:00"}, None),
        # It ran once, and the time it got then went by while it was off.
        (_RAN | {"at_time": "2026-01-02T06:00:00"}, None),
        ({"enabled": False, "last_run": "2026-01-01T06:00:05"}, None),
        (_RAN | {"last_run": None}, None),
        (_RAN | {"enabled": True}, None),
        (_RAN | {"schedule_type": "cron", "cron_expr": "0 7 * * *"}, None),
    ],
)
def test_a_new_time_switches_on_what_had_run(plan: dict[str, Any], on: bool | None) -> None:
    assert ("|done|" in _page(**plan)["text"]) is (on is True)
    steps = """await press("Change"); choose("It runs", "once");
        fill("On, in your own time", "2099-02-01T08:00"); await press("Save");"""
    run = _page(steps=steps, **plan)
    assert run["sent"][0][2].get("enabled") is on
    assert run["said"] == ["Saved and switched on" if on else "Saved"]


@pytest.mark.parametrize(
    ("maker", "rights", "words"),
    [
        ("me", _RIGHTS, "You. It runs with your rights."),
        ("u2", _RIGHTS + ",admin.users", "Lee. It runs with their rights."),
        ("gone", _RIGHTS + ",admin.users", "Somebody who was removed|"),
        ("u2", _RIGHTS, "u2. It runs with their rights."),
        ("", _RIGHTS, "Nobody who is still here|"),
    ],
)
def test_whose_schedule_it_is(maker: str, rights: str, words: str) -> None:
    also = {"/v1/api/admin/users": {"users": [{"user_id": "u2", "username": "Lee"}]}}
    steps = 'kept["ts.user_id"] = "me"; TS_SETTINGS.find("schedule-a1").render(root); await wait();'
    assert (
        "Made by|" + words in _page(steps=steps, rights=rights, also=also, created_by=maker)["text"]
    )


def test_a_stored_value_that_is_not_on_offer_stays_a_choice() -> None:
    plan = {"model": "old", "persona": "old", "skill": "old", "project_id": "old"}
    text = _page(steps='await press("Change");', **plan)["text"]
    assert text.count("old (as now)") == 4
    assert "(as now)" not in _page(steps='await press("Change");')["text"]


def test_times_without_a_zone_are_utc() -> None:
    steps = """process.env.TZ = "Asia/Tokyo";
        said.push(SettingsUI.time("2027-01-04T06:30:00").toISOString());"""
    assert _page(steps=steps)["said"] == ["2027-01-04T06:30:00.000Z"]
