"""Settings, MCP servers: what the pages show and what a change sends, run in node."""

from __future__ import annotations

import json
import shutil
from typing import Any

import pytest

from tests.settings_page import open_page
from tests.test_settings_js import _ROOT

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")

_CODE = _ROOT / "console/static/mcp_settings.js"
_SERVERS = "/v1/api/admin/mcp-servers"
_REGISTRY = "/v1/api/admin/mcp-registry"
_UP = {"connected": True, "tools": 3, "resources": 0, "prompts": 1, "has_error": False}
_DOWN = {"connected": False, "tools": 0, "resources": 0, "prompts": 0, "has_error": True}


def _server(name: str = "files", **more: Any) -> dict[str, Any]:
    return {
        "server_id": name + "1",
        "name": name,
        "transport": "stdio",
        "command": "npx",
        "args": '["-y", "files"]',
        "url": "",
        "headers": "{}",
        "env": "{}",
        "auto_approve": False,
        "enabled": True,
        "auth_type": "static",
        "status": {"one": _UP},
    } | more


def _remote(**more: Any) -> dict[str, Any]:
    address = {"transport": "streamable-http", "command": "", "args": "[]"}
    return _server(**(address | {"url": "https://mcp.example.com/a"} | more))


def _run(
    page: str,
    steps: str = "",
    *servers: dict[str, Any],
    real: dict[str, Any] | None = None,
    replies: dict[str, Any] | None = None,
    rights: str = "admin.mcp",
    **more: Any,
) -> dict[str, Any]:
    """*real* is a server's answer with its secret values in it."""
    answers = {
        _SERVERS: {"servers": [*servers]},
        _SERVERS + "/files1?reveal=true": real or {},
        _SERVERS + "/reload": {"results": {"one": {"status": "ok"}}},
    } | (replies or {})
    return open_page(_CODE, page, steps, replies=answers, rights=rights, **more)


def _saved(server: dict[str, Any], steps: str = "", **more: Any) -> dict[str, Any]:
    """Opens the server, does *steps*, saves; the body that was sent."""
    run = _run("mcp-files1", steps + 'await press("Save");', server, **more)
    ((method, url, body),) = run["sent"]
    assert (method, url) == ("PUT", _SERVERS + "/files1")
    assert run["opened"] == ["mcp"]
    return body  # type: ignore[no-any-return]


# ----- the entry with its tabs -----


def test_the_tabs_of_the_entry_are_those_one_may_open() -> None:
    steps = "out.now = root.all().filter((e) => e.attrs['aria-current']).map((e) => e.own);"
    run = _run("mcp", steps, rights="admin.mcp,admin.skills")
    assert run["now"] == ["MCP servers"]
    assert "|Skills|MCP servers|" in run["text"]
    assert "|MCP servers|" not in _run("mcp")["text"]  # one alone needs no tabs


def test_the_entry_itself_opens_the_first_tab_one_may_open() -> None:
    assert "Add a server" in _run("tools")["text"]
    steps = """
        window.loadSkills = (box) => box.append(new El("p"));
        root.replaceChildren();
        TS_SETTINGS.find("tools").render(root);
        out.now = root.all().filter((e) => e.attrs["aria-current"]).map((e) => e.own);
    """
    run = _run("mcp", steps, rights="admin.mcp,admin.skills")
    assert run["now"] == ["Skills"] and "Add a server" not in run["text"]


@pytest.mark.parametrize("page", ["mcp", "mcp-new", "mcp-files1", "mcp-find", "mcp-import"])
def test_without_the_right_there_is_nothing(page: str) -> None:
    run = _run(page, rights="admin.skills")
    assert run["read"] == [] and run["text"] == ""


# ----- the list -----


@pytest.mark.parametrize(
    ("server", "words"),
    [
        (_server(), "Connected, 3 tools, 1 prompt"),
        (_server(status={"one": _UP, "two": _DOWN}), "1 prompt, but not on every node"),
        (_server(status={"one": _DOWN}), "Does not work"),
        (_server(status={}), "Not connected"),
        (_server(enabled=False), "Switched off"),
        (_remote(auth_type="oauth_user", status={}), "Connects when somebody uses it"),
        (_server(source="config", server_id=""), "from the server's config file"),
        (_server(registry_name="io.x/files"), "from the public list"),
    ],
)
def test_the_list_says_how_a_server_goes(server: dict[str, Any], words: str) -> None:
    assert words in _run("mcp", "", server)["text"]


def test_two_nodes_do_not_double_the_tools() -> None:
    assert "3 tools" in _run("mcp", "", _server(status={"one": _UP, "two": _UP}))["text"]


def test_sending_to_the_nodes_names_those_that_did_not_take_it() -> None:
    bad = {_SERVERS + "/reload": {"results": {"one": {"error": "x"}, "two": {"status": "ok"}}}}
    steps = 'await press("Send: to the nodes");'
    assert _run("mcp", steps, _server())["said"] == ["All nodes have it"]
    assert _run("mcp", steps, _server(), replies=bad)["said"] == ["This did not work on one"]


# ----- one server -----


def test_a_server_from_the_config_file_can_only_be_looked_at() -> None:
    server = _server("a.b", server_id="", source="config")
    page = _run(
        "mcp", 'root.all().find((e) => e.text().includes("a.b") && e.on.click).on.click();', server
    )
    (opened,) = page["opened"]
    run = _run(opened, 'await press("Connect");', server)
    assert run["heads"][0]["label"] == "a.b"
    assert "npx -y files" in run["text"]
    assert "Save" not in run["text"] and "Delete" not in run["text"]
    assert run["sent"] == [["POST", _SERVERS + "/a.b/reconnect", None]]


def test_reading_the_tools_again_names_the_nodes_that_failed() -> None:
    url = _SERVERS + "/files/refresh"
    replies = {url: {"results": {"one": {"status": "ok"}, "two": {"error": "500"}}}}
    run = _run("mcp-files1", 'await press("Read");', _server(), replies=replies)
    assert run["sent"] == [["POST", url, None]]
    assert run["said"] == ["This did not work on two"]


@pytest.mark.parametrize(
    ("results", "said"),
    [({}, "No node answered"), ({"one": {"status": "skipped"}}, "Busy with it already: one")],
)
def test_what_no_node_did_is_not_called_done(results: dict[str, Any], said: str) -> None:
    replies = {_SERVERS + p: {"results": results} for p in ("/files/refresh", "/reload")}
    assert _run("mcp-files1", 'await press("Read");', _server(), replies=replies)["said"] == [said]
    assert _run("mcp", 'await press("Send: to the nodes");', _server(), replies=replies)[
        "said"
    ] == [said]


def test_taking_back_the_accounts_asks_and_says_what_it_does() -> None:
    server = _remote(auth_type="oauth_user", consented_users_count=2)
    run = _run("mcp-files1", 'await press("Take back");', server)
    assert run["sent"] == [["POST", _SERVERS + "/files/bulk-revoke", None]]
    assert "sign in there again" in run["asked"][0]
    assert _run("mcp-files1", 'await press("Take back");', server, agree=False)["sent"] == []
    assert "Take back" not in _run("mcp-files1", "", server | {"consented_users_count": 0})["text"]


def test_forgetting_single_sign_on_access_does_not_claim_to_lock_out() -> None:
    server = _remote(auth_type="oauth_obo", consented_users_count=1)
    run = _run("mcp-files1", 'await press("Forget");', server)
    assert "does not lock anybody out" in run["text"]
    assert "at your sign-in provider" in run["asked"][0]


def test_signing_in_there_opens_a_window_that_comes_back() -> None:
    run = _run("mcp-files1", 'await press("Sign in ↗");', _remote(auth_type="oauth_user"))
    assert run["windows"] == [
        "/v1/api/mcp/oauth/start?server=files"
        "&return_url=https%3A%2F%2Fpebble.example.com%2F%23settings%2Fx"
    ]


def test_deleting_asks_first() -> None:
    assert _run("mcp-files1", 'await press("Delete");', _server(), agree=False)["sent"] == []
    run = _run("mcp-files1", 'await press("Delete");', _server())
    assert run["sent"] == [["DELETE", _SERVERS + "/files1", None]] and run["opened"] == ["mcp"]


@pytest.mark.parametrize(
    ("address", "shown"), [("https://x.example.com", True), ("javascript:alert(1)", False)]
)
def test_only_web_addresses_become_links(address: str, shown: bool) -> None:
    meta = json.dumps({"website_url": address, "description": "Reads files"})
    run = _run("mcp-files1", "", _server(registry_name="io.x/files", registry_meta=meta))
    assert "Reads files" in run["text"]
    assert ("Website" in run["text"]) is shown


# ----- the form -----


def test_saving_without_a_change_sends_no_secrets_and_loads_none() -> None:
    server = _server(env='{"KEY": "***"}')
    run = _run("mcp-files1", 'await press("Save");', server)
    ((_, _, body),) = run["sent"]
    assert body == {
        "name": "files",
        "transport": "stdio",
        "command": "npx",
        "auto_approve": False,
        "enabled": True,
        "auth_type": "static",
    }
    assert not any("reveal" in url for url in run["read"])


def test_a_new_value_beside_a_hidden_one_keeps_the_hidden_one() -> None:
    server = _server(env='{"KEY": "***", "OLD": "***"}')
    real = {"env": '{"KEY": "k1", "OLD": "o1"}'}
    body = _saved(server, 'await set("Environment", "KEY=***\\nNEW=a=b");', real=real)
    assert body["env"] == {"KEY": "k1", "NEW": "a=b"}


def test_a_hidden_value_under_a_new_name_is_not_guessed() -> None:
    server = _server(env='{"KEY": "***"}')
    steps = 'await set("Environment", "OTHER=***"); await press("Save");'
    run = _run("mcp-files1", steps, server, real={"env": '{"KEY": "k1"}'})
    assert run["sent"] == [] and "Write the value of OTHER" in run["text"]


def test_the_values_are_shown_only_on_request() -> None:
    server = _remote(headers='{"Authorization": "***"}')
    steps = 'await press("Show the values: Headers"); out.now = named("Headers").value;'
    run = _run("mcp-files1", steps, server, real={"headers": '{"Authorization": "Bearer t"}'})
    assert run["now"] == "Authorization: Bearer t"


def test_arguments_go_one_per_line() -> None:
    body = _saved(_server(), 'await set("Arguments", "-y\\n\\n two words ");')
    assert body["args"] == ["-y", "two words"]


def test_another_kind_of_sign_in_takes_the_headers_away() -> None:
    server = _remote(headers='{"Authorization": "***"}')
    body = _saved(server, 'await set("Sign-in there", "none");')
    assert body["headers"] == {} and body["auth_type"] == "none"
    assert "oauth_audience" not in body


def test_own_accounts_send_everything_about_the_sign_in() -> None:
    steps = (
        'await set("Sign-in there", "oauth_user"); await set("Client ID", "me");'
        'await set("Scopes", "a b"); await set("How pebble is known there", "dcr");'
    )
    body = _saved(_remote(), steps)
    assert body["oauth_audience"] == "https://mcp.example.com/a"  # the usual one
    assert (body["oauth_client_id"], body["oauth_scopes"]) == ("me", "a b")
    assert body["oauth_registration_mode"] == "dcr"
    assert "oauth_client_secret" not in body
    body = _saved(_remote(), steps + 'await set("Client secret", "s");')
    assert body["oauth_client_secret"] == "s"


def test_audience_and_scopes_do_not_move_to_another_kind_of_sign_in() -> None:
    server = _remote(auth_type="oauth_user", oauth_audience="https://a", oauth_scopes="x")
    steps = 'await set("Sign-in there", "oauth_obo"); await press("Save");'
    run = _run("mcp-files1", steps, server)
    assert run["sent"] == [] and "An audience is needed" in run["text"]
    body = _saved(server, 'await set("Sign-in there", "oauth_obo"); await set("Audience", "api");')
    assert (body["oauth_audience"], body["oauth_scopes"]) == ("api", "")
    # And back again: what is stored is there again.
    back = 'await set("Sign-in there", "oauth_obo"); await set("Sign-in there", "oauth_user");'
    assert _saved(server, back)["oauth_audience"] == "https://a"


@pytest.mark.parametrize(
    ("steps", "problem"),
    [
        ("", "A name is needed"),
        ('await set("Name", "a b");', "letters, digits"),
        ('await set("Name", "a__b");', "no __"),
        ('await set("Name", "a");', "Which program is it?"),
        (
            'await set("Name", "a"); await set("Where it runs", "streamable-http");',
            "An address is needed",
        ),
        (
            'await set("Name", "a"); await set("Command", "x"); await set("Environment", "K");',
            "one name=value per line",
        ),
    ],
)
def test_what_is_missing_is_said_before_anything_is_sent(steps: str, problem: str) -> None:
    run = _run("mcp-new", steps + 'await press("Add");')
    assert problem in run["text"] and run["sent"] == [] and run["opened"] == []


def test_a_program_on_the_nodes_has_no_sign_in() -> None:
    server = _remote(auth_type="oauth_user", oauth_audience="https://a")
    steps = 'await set("Where it runs", "stdio"); await set("Command", "x");'
    body = _saved(server, steps + 'out.now = named("Sign-in there") ?? null;')
    assert body["auth_type"] == "static" and "oauth_audience" not in body
    assert "Sign-in there" not in _run("mcp-files1", "", _server())["text"]


def test_a_new_server_is_added_and_a_refusal_is_shown() -> None:
    steps = 'await set("Name", "a"); await set("Command", "x"); await tick("Switched on"); await press("Add");'
    run = _run("mcp-new", steps)
    ((method, url, body),) = run["sent"]
    assert (method, url) == ("POST", _SERVERS)
    assert body["args"] == [] and body["enabled"] is False and body["auto_approve"] is False
    run = _run("mcp-new", steps, refuse="POST")
    assert "No, not this" in run["text"] and run["opened"] == []


# ----- import -----


def test_an_import_says_what_happened_to_each_server() -> None:
    url = _SERVERS + "/import"
    answer = {"imported": ["a"], "skipped": ["b"], "errors": ["c d: invalid server name"]}
    steps = """
        await set("The other program's settings", '{"mcpServers": {"a": {}}}');
        await press("Import");
        out.told = root.text();
        root.replaceChildren();
        TS_SETTINGS.find("mcp").render(root);
        await wait();
        out.list = root.text();
    """
    run = _run("mcp-import", steps, replies={url: answer})
    assert run["sent"] == [["POST", url, {"config": {"mcpServers": {"a": {}}}}]]
    for words in ("Added: a", "There already, left as they are: b", "Not added: c d: invalid"):
        assert words in run["told"]
    assert "The nodes do not have the new servers yet" in run["list"]


@pytest.mark.parametrize("text", ["{", "[]", "null", '{"servers": {}}'])
def test_something_else_is_not_imported(text: str) -> None:
    steps = (
        f'await set("The other program\'s settings", {json.dumps(text)}); await press("Import");'
    )
    run = _run("mcp-import", steps)
    assert run["sent"] == [] and 'no JSON with "mcpServers"' in run["text"]


# ----- the public list -----


def _found(**more: Any) -> dict[str, Any]:
    return {
        "name": "io.x/files",
        "title": "Files",
        "description": "Reads files",
        "version": "2.0",
        "repository": {"url": "https://git.example.com/x"},
        "remotes": [],
        "packages": [],
        "installed": False,
    } | more


_REMOTE = {"type": "streamable-http", "url": "https://x", "headers": [], "variables": {}}


def _find(steps: str, *found: dict[str, Any], **replies: Any) -> dict[str, Any]:
    first = _REGISTRY + "/search?limit=20"
    install = {_REGISTRY + "/install": {"name": "files", "server_id": "n1"}}
    answers = {first: {"servers": [*found], "next_cursor": None}} | install
    return _run("mcp-find", steps, replies=answers | replies)


def test_the_public_list_warns_and_what_needs_nothing_is_added_at_once() -> None:
    run = _find('await press("Add: Files");', _found(remotes=[_REMOTE]))
    assert "nobody of pebble has checked them" in run["text"]
    ((_, url, body),) = run["sent"]
    assert url == _REGISTRY + "/install"
    assert body == {
        "registry_name": "io.x/files",
        "version": "2.0",
        "source": "remote",
        "index": 0,
        "variables": {},
        "env": {},
        "headers": {},
    }
    assert run["opened"] == ["mcp-n1"]


def test_a_program_is_never_added_without_saying_that_it_runs_on_the_nodes() -> None:
    package = {"registry_type": "npm", "identifier": "@x/files", "environment_variables": []}
    found = _found(remotes=[_REMOTE], packages=[package])
    steps = 'await press("Add: Files"); await set("Where it runs", "package-0"); out.asks = root.text();'
    run = _find(steps + 'await press("Add");', found)
    assert "downloads @x/files and runs it with npx on all nodes" in run["asks"]
    assert (run["sent"][0][2]["source"], run["sent"][0][2]["index"]) == ("package", 0)
    assert _find('await press("Add: Files");', _found(packages=[package]))["sent"] == []


def test_the_question_names_the_version_that_runs_and_what_cannot_start_is_left_out() -> None:
    good = {"registry_type": "npm", "identifier": "good", "version": "2.1"}
    bad = {"registry_type": "npm", "identifier": "bad", "problem": "Package needs arguments"}
    steps = 'await press("Add: Files");'
    run = _find(steps, _found(packages=[bad, good]), _found(title="Box", packages=[bad]))
    assert "downloads good 2.1 and" in run["text"]
    assert "Box" not in run["text"] and "bad" not in run["text"]
    assert "Left out: 1 that pebble cannot start from here" in run["text"]
    assert "Left out" not in _find("", _found(packages=[good]))["text"]


def test_only_packages_pebble_can_run_are_offered() -> None:
    kinds = [{"registry_type": k, "identifier": k + "-files"} for k in ("oci", "npm")]
    steps = 'await press("Add: Files"); await press("Add");'
    run = _find(steps, _found(packages=kinds), _found(title="Box", packages=kinds[:1]))
    assert "Box" not in run["text"] and "oci" not in run["text"]
    assert run["sent"][0][2]["index"] == 1  # its place in the whole list


def test_the_questions_of_a_server_are_asked_and_sent_where_they_belong() -> None:
    remote = _REMOTE | {
        "variables": {"region": {"is_required": True, "choices": ["eu", "us"], "default": "us"}},
        "headers": [{"name": "X-Key", "is_required": True, "is_secret": True}, {"name": "X-Log"}],
    }
    steps = 'await press("Add: Files"); await press("Add");'
    run = _find(steps, _found(remotes=[remote]))
    assert "X-Key is needed" in run["text"] and run["sent"] == []
    steps = 'await press("Add: Files"); await set("X-Key", "k"); await press("Add");'
    ((_, _, body),) = _find(steps, _found(remotes=[remote]))["sent"]
    assert body["variables"] == {"region": "us"} and body["headers"] == {"X-Key": "k"}


def test_one_that_is_there_already_can_be_opened_and_a_newer_one_is_named() -> None:
    there = {"installed": True, "installed_server_id": "i9", "installed_version": "1.0"}
    run = _find('await press("Open: Files");', _found(update_available=True, **there))
    assert run["opened"] == ["mcp-i9"] and "you have 1.0" in run["text"]


def test_more_results_are_added_and_can_be_filtered() -> None:
    first = _REGISTRY + "/search?limit=20"
    package = {"registry_type": "pypi", "identifier": "b"}
    replies = {
        first: {"servers": [_found(remotes=[_REMOTE])], "next_cursor": "c 1"},
        first + "&cursor=c+1": {"servers": [_found(title="Notes", packages=[package])]},
    }
    steps = 'await press("Show more"); out.all = root.text(); await set("Kind", "pypi");'
    run = _find(steps, **replies)
    assert "Files" in run["all"] and "Notes" in run["all"]
    assert "1 of 2 shown" in run["text"] and "|Files" not in run["text"]
    assert "Show more" not in run["text"]
