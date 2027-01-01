"""Settings, Users and Roles: what an admin's changes send, run in node."""

from __future__ import annotations

import json
import re
import shutil
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from tests.test_settings_js import _DOM, _PAGES, _ROOT, _menu, _node

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")

_ALL = "read,write,admin.users,admin.roles"
_BEN = "/v1/api/admin/users/ben"
_ROLES = [
    {
        "role_id": "op",
        "display_name": "Operator",
        "builtin": True,
        "permissions": "read,write,future.right",
        "effective": ["read", "write", "future.right"],
        "grants": [],
        "revokes": [],
    },
    {
        "role_id": "own",
        "display_name": "Own",
        "builtin": False,
        "permissions": "read,future.right",
        "effective": ["read", "future.right"],
        "grants": [],
        "revokes": [],
    },
]
_ANSWERS: dict[str, Any] = {
    "/v1/api/admin/users": {
        "users": [
            {"user_id": u, "username": u, "display_name": u.title(), "created": "", "roles": []}
            for u in ("ben", "ann")
        ]
    },
    "/v1/api/admin/roles": {"roles": _ROLES},
    f"{_BEN}/roles": {"roles": [{"role_id": "op", "display_name": "Operator"}]},
    f"{_BEN}/models": {
        "aliases": [],
        "available": [{"alias": a, "model": a} for a in ("big", "small", "speaks")],
    },
    f"{_BEN}/tts": {"aliases": [], "available": ["speaks"]},
    f"{_BEN}/personas": {
        "persona_ids": [],
        "available": [
            {"persona_id": "std", "name": "Standard", "is_default": True},
            {"persona_id": "pirate", "name": "Pirate", "is_default": False},
        ],
    },
    f"{_BEN}/capabilities": {
        "capabilities": ["code"],
        "available": [{"key": k, "label": k, "help": ""} for k in ("code", "full")],
        "enforced": True,
    },
    f"{_BEN}/git": {"linked": False, "host": "git.example", "storage_ready": True},
    f"{_BEN}/tokens": {
        "tokens": [
            {"expires": "2001-01-01T00:00:00", "scopes": "read"},
            {"expires": "2999-01-01T00:00:00", "scopes": "read"},
            {"expires": None, "scopes": "read"},
        ]
    },
    f"{_BEN}/channels": {"channels": [{"channel_type": "discord"}]},
    f"{_BEN}/oidc-identities": {"oidc_identities": []},
}


def _run(
    page: str,
    steps: str = "",
    *,
    rights: str = _ALL,
    me: str = "ann",
    refuse: str = "",
    also: dict[str, Any] | None = None,
    **answers: Any,
) -> dict[str, Any]:
    """Opens *page*, does *steps*; what was sent, said, opened and is shown."""
    known = _ANSWERS | {f"{_BEN}/{name}": data for name, data in answers.items()} | (also or {})
    code = "".join(
        (_ROOT / "console/static" / name).read_text("utf-8")
        for name in (
            "people_settings.js",
            "role_settings.js",
            "access_settings.js",
            "schedule_settings.js",
        )
    )
    return _node(  # type: ignore[no-any-return]
        f"""
        globalThis.window = globalThis;
        {_DOM}
        globalThis._adminUsers = [];
        const kept = {{ turnstone_permissions: {json.dumps(rights)}, "ts.user_id": {json.dumps(me)} }};
        globalThis.sessionStorage = {{ getItem: (k) => kept[k] }};
        const said = [], sent = [], opened = [], heads = [];
        globalThis.showToast = (t) => said.push(t);
        globalThis.confirm = () => true;
        const known = {json.dumps(known)};
        globalThis.authFetch = async (url, o) => {{
          if (o.method !== "GET") sent.push([o.method, url, o.body ? JSON.parse(o.body) : null]);
          const bad = o.method !== "GET" && {json.dumps(refuse)} && url.includes({json.dumps(refuse)});
          return {{ ok: !bad, json: async () => (bad ? {{ error: "No, not this" }} : known[url] || {{}}) }};
        }};
        window.TS_SHELL = {{
          settings: {{ open: (id) => opened.push(id), describe: (_, d) => heads.push(d.label) }},
          openAdmin: (...a) => opened.push(a),
        }};
        {_menu()}
        window.TS_ADMIN = {{ meta: _adminTabMeta }};
        {_PAGES.read_text("utf-8")}
        {code}
        const wait = () => new Promise((done) => setTimeout(done, 5));
        const root = new El("div");
        const shown = () => root.all().filter((e) => !e.hidden);
        const press = async (name) => {{
          const b = shown().find((e) => e.tag === "button" && (e.attrs["aria-label"] || e.own) === name);
          if (!b) throw new Error("no button " + name);
          b.on.click();
          await wait();
        }};
        const row = (label) => root.all().find((e) => e.tag === "label" && e.text().includes("|" + label + "|"));
        const tick = (label) => {{
          const input = row(label).all().find((e) => e.tag === "input");
          input.checked = !input.checked;
          input.on.change?.();
        }};
        const pick = (value) => root.all().find((e) => e.type === "radio" && e.value === value).on.change();
        const fill = (label, value) => {{
          const input = root.all().find((e) => e.tag === "label" && e.kids[0].own === label).kids[1];
          input.value = value;
          input.on.input?.();
        }};
        (async () => {{
          TS_SETTINGS.find({json.dumps(page)})?.render(root);
          await wait();
          {steps}
          console.log(JSON.stringify({{ sent, said, opened, heads, text: root.text() }}));
        }})();
        """
    )


# ----- one person -----
def test_a_persons_page_shows_everything() -> None:
    page = _run("user-ben")
    assert page["heads"] == ["Ben"] and not page["sent"]
    for words in (
        "Operator",
        "May use all models",
        "May use all speech engines",
        "May use all personas",
        "|code|",
        "Not linked",
        "Not used",
        "2 active",
        "Discord linked",
    ):
        assert words in page["text"]


def test_pages_of_one_person_or_role_need_the_right() -> None:
    probe = (
        "const ids = ['user-ben', 'tokens-ben', 'chat-apps-ben', 'role-op', 'channels', 'roles'];"
    )
    probe += "said.push(ids.filter((id) => TS_SETTINGS.find(id)));"
    for rights, open_ in (
        ("read", []),
        ("read,admin.users", ["user-ben", "tokens-ben", "chat-apps-ben", "channels"]),
        ("read,admin.roles", ["role-op", "roles"]),
    ):
        assert _run("users", probe, rights=rights)["said"][0] == open_


def test_all_of_them_is_sent_as_an_empty_list() -> None:
    out = _run(
        "user-ben",
        "await press('Change: Models'); pick('all'); await press('Save');",
        models=_ANSWERS[f"{_BEN}/models"] | {"aliases": ["big"]},
    )
    assert out["sent"] == [["PUT", f"{_BEN}/models", {"aliases": []}]]


def test_only_these_with_nothing_ticked_is_not_sent() -> None:
    """An empty list would allow everything."""
    out = _run("user-ben", "await press('Change: Models'); pick('some'); await press('Save');")
    assert out["sent"] == [] and "Choose at least one" in out["text"]


def test_a_stored_model_that_is_off_now_stays() -> None:
    models = _ANSWERS[f"{_BEN}/models"] | {"aliases": ["gone"]}
    out = _run("user-ben", "await press('Change: Models'); await press('Save');", models=models)
    assert out["sent"] == [["PUT", f"{_BEN}/models", {"aliases": ["gone"]}]]


def test_speech_engines_are_not_among_the_models() -> None:
    assert "|speaks|" not in _run("user-ben", "await press('Change: Models');")["text"]
    models = _ANSWERS[f"{_BEN}/models"] | {"aliases": ["speaks"]}
    text = _run("user-ben", "await press('Change: Models');", models=models)["text"]
    assert "|speaks|" in text and "Not available now" not in text


def test_only_the_default_persona() -> None:
    change = "await press('Change: Personas'); pick('some');"
    out = _run("user-ben", change + "await press('Save');")
    assert out["sent"] == [["PUT", f"{_BEN}/personas", {"persona_ids": ["std"]}]]
    out = _run("user-ben", change + "tick('Pirate'); await press('Save');")
    assert out["sent"] == [["PUT", f"{_BEN}/personas", {"persona_ids": ["pirate"]}]]


def test_roles_new_ones_first() -> None:
    steps = "await press('Change: Roles'); tick('Operator'); tick('Own'); await press('Save');"
    out = _run("user-ben", steps)
    assert out["sent"] == [
        ["POST", f"{_BEN}/roles", {"role_id": "own"}],
        ["DELETE", f"{_BEN}/roles/op", None],
    ]
    assert out["said"] == ["Roles saved"]
    out = _run("user-ben", steps, refuse="/roles")
    assert len(out["sent"]) == 1 and out["said"] == ["No, not this"]


_BOSS = _ROLES[1] | {"role_id": "boss", "display_name": "Boss", "effective": ["admin.users"]}
_MADE = "2026-03-05T12:00:00"
_BENS_TOKENS = [
    {"name": name, "token_prefix": name[:4], "expires": end, "scopes": scopes, "created": _MADE}
    for name, end, scopes in (
        ("laptop", None, "read,write,approve"),
        ("script", None, "read, write"),
        ("viewer", None, "read"),
        ("report", None, "skills.report"),
        ("gone", "2001-01-01T00:00:00", "approve"),
    )
]
_LINKS = [{"channel_type": "discord", "channel_user_id": "123"}]


def _give(role: str, yes: bool = True, **answers: Any) -> dict[str, Any]:
    known = _ANSWERS["/v1/api/admin/roles"]
    _ANSWERS["/v1/api/admin/roles"] = {"roles": [*_ROLES, _BOSS]}
    ask = f"globalThis.confirm = (t) => {{ said.push(t); return {json.dumps(yes)}; }};"
    try:
        return _run(
            "user-ben",
            ask + f"await press('Change: Roles'); tick('{role}'); await press('Save');",
            **({"tokens": {"tokens": _BENS_TOKENS}, "channels": {"channels": _LINKS}} | answers),
        )
    finally:
        _ANSWERS["/v1/api/admin/roles"] = known


def test_an_administration_role_first_shows_who_else_gets_it() -> None:
    out = _give("Boss")
    lines = out["said"][0].splitlines()
    assert "administration rights" in lines[0] and len(lines) == 6
    assert re.fullmatch(r"API token: laptop \(lapt…, made .*2026.*\)", lines[2])
    assert lines[3] == "Discord: 123"
    assert out["sent"] == [["POST", f"{_BEN}/roles", {"role_id": "boss"}]]
    out = _give("Boss", yes=False)
    assert len(out["said"]) == 1 and out["sent"] == []


def test_nothing_to_ask_about() -> None:
    assert _give("Own")["said"] == ["Roles saved"]  # no administration
    out = _give("Boss", tokens={"tokens": []}, channels={"channels": []})
    assert out["said"] == ["Roles saved"]
    has = {"roles": [{"role_id": "boss", "display_name": "Boss"}]}
    assert _give("Own", roles=has)["said"] == ["Roles saved"]  # has it already


def test_an_unknown_answer_about_tokens_gives_no_role() -> None:
    assert _give("Boss", channels={})["sent"] == []


def test_an_extra_right_asks_too_when_one_is_added() -> None:
    def change(label: str, yes: bool = True) -> dict[str, Any]:
        return _run(
            "user-ben",
            f"globalThis.confirm = (t) => {{ said.push(t); return {json.dumps(yes)}; }};"
            f"await press('Change: Extra rights'); tick('{label}'); await press('Save');",
            tokens={"tokens": _BENS_TOKENS},
            channels={"channels": _LINKS},
        )

    out = change("full")
    assert [line.split(" (")[0] for line in out["said"][0].splitlines()[2:5]] == [
        "API token: laptop",
        "API token: script",
        "Discord: 123",
    ]
    assert "extra rights" in out["said"][0] and out["sent"][0][2] == {
        "capabilities": ["code", "full"]
    }
    assert change("full", yes=False)["sent"] == []
    out = change("code")  # taken away
    assert out["said"] == ["Saved"] and len(out["sent"]) == 1


def test_an_extra_right_the_page_does_not_offer_is_kept() -> None:
    state = _ANSWERS[f"{_BEN}/capabilities"] | {"capabilities": ["code", "other"]}
    steps = "await press('Change: Extra rights'); tick('full'); await press('Save');"
    out = _run("user-ben", steps, capabilities=state)
    assert out["sent"][0][2] == {"capabilities": ["code", "full", "other"]}


@pytest.mark.parametrize(
    ("who", "why"),
    [
        ({"me": "ben"}, "Somebody else has to change your own"),
        ({"rights": "read,admin.users"}, "you need the right for roles"),
    ],
)
def test_who_cannot_change_these_roles(who: dict[str, str], why: str) -> None:
    out = _run("user-ben", "said.push(shown().map((e) => e.attrs['aria-label']));", **who)
    assert why in out["text"] and "Change: Roles" not in out["said"][0]


def test_nobody_removes_themselves() -> None:
    assert "You cannot remove yourself" in _run("user-ben", me="ben")["text"]
    out = _run("user-ben", "await press('Remove');")
    assert out["sent"] == [["DELETE", _BEN, None]] and out["opened"] == ["users"]
    out = _run("user-ben", "await press('Remove');", refuse=_BEN)
    assert out["said"] == ["No, not this"] and out["opened"] == []


def test_a_token_for_somebody_else_goes_to_their_route() -> None:
    steps = "await press('Link for them: GitHub');"
    steps += "const form = root.all().find((e) => e.tag === 'form');"
    steps += "form.all().find((e) => e.tag === 'input').value = 'ghp_x';"
    steps += "form.on.submit({ preventDefault() {} }); await wait();"
    (sent,) = _run("user-ben", steps)["sent"]
    assert sent[:2] == ["PUT", f"{_BEN}/git"]
    assert sent[2] == {"token": "ghp_x", "accept_wide_scopes": False, "host": "git.example"}


def test_their_tokens_and_chat_apps_open_at_the_person() -> None:
    steps = "await press('Show: API tokens'); await press('Show: Chat apps');"
    assert _run("user-ben", steps)["opened"] == ["tokens-ben", "chat-apps-ben"]


def test_a_part_that_does_not_load_can_not_be_changed() -> None:
    steps = "said.push(shown().map((e) => e.attrs['aria-label']));"
    out = _run("user-ben", steps, models={}, personas={})
    assert out["text"].count("Could not load this") == 2
    assert "Change: Models" not in out["said"][0] and "Change: Roles" in out["said"][0]


def test_add_a_person() -> None:
    steps = "await press('Add a person'); fill('Name', 'Cleo'); fill('Password', '12345678');"
    steps += "fill('User name, to sign in with', ' cleo '); fill('Password again', 'other');"
    steps += "await press('Add');"
    out = _run("users", steps)
    assert out["sent"] == [] and "not the same" in out["text"]
    out = _run("users", steps + "fill('Password again', '12345678'); await press('Add');")
    body = {"username": "cleo", "display_name": "Cleo", "password": "12345678"}
    assert out["sent"] == [["POST", "/v1/api/admin/users", body]]


# ----- one role -----
def test_a_built_in_role_sends_only_what_differs() -> None:
    out = _run("role-op", "tick('Write and change'); tick('Usage'); await press('Save');")
    url = "/v1/api/admin/roles/op/overrides"
    assert out["sent"] == [["PUT", url, {"grant": ["admin.usage"], "revoke": ["write"]}]]
    assert "write, changed: usually on" in out["text"]
    assert "admin.usage, changed: usually off" in out["text"]


def test_a_right_the_page_does_not_know_is_kept() -> None:
    (sent,) = _run("role-own", "tick('Usage'); await press('Save');")["sent"]
    assert sent[2]["display_name"] == "Own"
    assert set(sent[2]["permissions"].split(",")) == {"read", "admin.usage", "future.right"}


def test_a_new_role() -> None:
    steps = "fill('Name', 'Night Shift!'); tick('Read'); await press('Add');"
    (sent,) = _run("role-new", steps)["sent"]
    assert sent[2] == {"name": "night-shift", "display_name": "Night Shift!", "permissions": "read"}


# ----- API tokens and chat apps -----
_TOKENS = {
    "tokens": [
        {
            "token_id": "t1",
            "token_prefix": "ts_ab",
            "name": "Old script",
            "scopes": "write, read",
            "created": "2001-01-01T00:00:00",
            "expires": "2002-01-01T00:00:00",
        },
        {
            "token_id": "t2",
            "token_prefix": "ts_cd",
            "name": "",
            "scopes": "read,special",
            "created": "2001-01-01T00:00:00",
            "expires": None,
        },
    ]
}
_FOR = "fill('What it is for', ' backup ');"


@pytest.mark.parametrize("entry", ["tokens", "chat-apps"])
def test_choose_a_person_first(entry: str) -> None:
    steps = "shown().filter((e) => e.tag === 'button')[1].on.click();"
    assert _run(entry, steps)["opened"] == [f"{entry}-ben"]


def test_tokens_in_plain_words() -> None:
    out = _run("tokens-ben", "await press('Revoke: Old script');", tokens=_TOKENS)
    assert out["heads"][0] == "Ben"
    assert "Read and write, ts_ab" in out["text"] and "ended " in out["text"]
    assert "read,special, ts_cd" in out["text"] and "never ends" in out["text"]
    assert out["sent"] == [["DELETE", "/v1/api/admin/tokens/t1", None]]


def test_the_servers_times_are_utc() -> None:
    """Read as local time, a token would end hours too early or too late."""
    end = (datetime.now(UTC) + timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M:%S")
    token = _TOKENS["tokens"][1] | {"expires": end}
    steps = (
        "process.env.TZ = 'Asia/Tokyo'; TS_SETTINGS.find('tokens-ben').render(root); await wait();"
    )
    out = _run("tokens-ben", steps, tokens={"tokens": [token]})
    assert "ends " in out["text"]


def test_a_new_token_may_only_read_and_ends_by_itself() -> None:
    steps = "await press('Make a token');" + _FOR + "await press('Make it');"
    out = _run("tokens-ben", steps, tokens={"tokens": [], "token": "ts_once"})
    body = {"name": "backup", "scopes": "read", "expires_days": 90}
    assert out["sent"] == [["POST", f"{_BEN}/tokens", body]]
    steps = "await press('Make a token'); pick('read,write,approve'); pick('');" + _FOR
    out = _run("tokens-ben", steps + "await press('Make it');", tokens={"tokens": []})
    assert out["sent"][0][2] == {"name": "backup", "scopes": "read,write,approve"}
    out = _run("tokens-ben", "await press('Make a token'); await press('Make it');")
    assert out["sent"] == [] and "Say what it is for" in out["text"]


_MAKE = "await press('Make a token');" + _FOR + "await press('Make it');"
_SEEN = "document.body.all().some((e) => e.value === 'ts_once')"
_ONCE: dict[str, Any] = {"tokens": [], "token": "ts_once"}


def test_a_new_token_is_shown_once() -> None:
    done = "document.body.all().find((e) => e.own === 'Done').on.click();"
    see = f"said.push({_SEEN}, document.body.text().includes('New token: backup'));"
    # The page below is drawn again, as when it is opened a second time.
    again = "TS_SETTINGS.find('tokens-ben').render(root); await wait();"
    out = _run("tokens-ben", _MAKE + see + again + see + done + see, tokens=_ONCE)
    assert out["said"] == [True, True, True, True, False, False]
    assert "Make a token" in _run("tokens-ben", _MAKE, tokens=_ONCE)["text"]  # not the form
    assert "No tokens yet" in out["text"] and "ts_once" not in out["text"]


@pytest.mark.parametrize("event", ["keydown", "cancel"])
def test_escape_does_not_close_a_new_token(event: str) -> None:
    """The key itself as well: Chrome lets a page refuse "cancel" only sometimes."""
    steps = f"""
        const box = document.body.all().find((e) => e.tag === "dialog");
        const refused = (key) => {{
          let stopped = false;
          box.on["{event}"]({{ key, preventDefault: () => (stopped = true) }});
          return stopped;
        }};
        said.push(refused("Escape"));
        if ("{event}" === "keydown") said.push(refused("Tab"));
    """
    said = _run("tokens-ben", _MAKE + steps, tokens=_ONCE)["said"]
    assert said == ([True, False] if event == "keydown" else [True])


def _late(meanwhile: str) -> Any:
    """Somebody does *meanwhile* before the server answers."""
    slow = (
        "const fast = authFetch, held = []; globalThis.authFetch = async (url, o) => {"
        "if (o.method === 'POST') await new Promise((go) => held.push(go)); return fast(url, o); };"
    )
    steps = slow + _MAKE + meanwhile + "held[0](); await wait();" + f"said.push({_SEEN});"
    return _run("tokens-ben", steps, tokens=_ONCE)["said"]


def test_a_new_token_is_shown_on_whatever_page_one_is_by_then() -> None:
    other = "root.replaceChildren(); TS_SETTINGS.find('users').render(root); await wait();"
    assert _late(other) == [True]


def test_a_new_token_is_not_for_who_signs_in_next() -> None:
    assert _late("fire('pebble:signed-out');") == [False]
    steps = _MAKE + f"fire('pebble:signed-out'); said.push({_SEEN});"
    assert _run("tokens-ben", steps, tokens=_ONCE)["said"] == [False]


def test_chat_apps() -> None:
    account = {"channel_type": "discord", "channel_user_id": "1/2", "created": "2001-01-01"}
    known = {"channels": [account]}
    ask_ = "globalThis.confirm = (t) => { said.push(t); return true; };"
    out = _run("chat-apps-ben", ask_ + "await press('Unlink: Discord 1/2');", channels=known)
    assert out["said"][0].startswith("Unlink Discord 1/2?")
    assert out["sent"] == [["DELETE", "/v1/api/admin/channels/discord/1%2F2", None]]
    steps = "await press('Link an account'); pick('slack');"
    steps += "fill('Their user ID in that app', ' U1 '); await press('Link');"
    out = _run("chat-apps-ben", steps, channels=known)
    body = {"channel_type": "slack", "channel_user_id": "U1"}
    assert out["sent"] == [["POST", f"{_BEN}/channels", body]]
    out = _run("chat-apps-ben", steps, channels=known, refuse="/channels")
    assert "No, not this" in out["text"] and out["said"] == []


@pytest.mark.parametrize("page", ["tokens-gone", "chat-apps-gone"])
def test_a_person_who_is_gone(page: str) -> None:
    gone = "/v1/api/admin/users/gone"
    _ANSWERS.setdefault(f"{gone}/tokens", {"tokens": []})
    _ANSWERS.setdefault(f"{gone}/channels", {"channels": []})
    assert "not there any more" in _run(page)["text"]


def test_removing_a_person_says_what_goes() -> None:
    ask = "globalThis.confirm = (t) => { said.push(t); return false; };"
    out = _run("user-ben", ask + "await press('Remove');")
    assert out["sent"] == [] and len(out["said"]) == 1
    for part in (
        "API tokens",
        "extra rights",
        "GitHub token",
        "switches off their schedules and watches",
    ):
        assert part in out["said"][0]
