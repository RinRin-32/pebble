"""Settings, Nodes and Certificates: what they show and send, run in node."""

from __future__ import annotations

import shutil
from typing import Any

import pytest

from tests.settings_page import open_page
from tests.test_settings_js import _ROOT

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")

_CODE = _ROOT / "console/static/node_settings.js"
_ALL = "/v1/api/admin/node-metadata"
_ONE = "/v1/api/admin/nodes/node.1/metadata"
_CA = "/v1/api/admin/tls/ca"
_CERTS = "/v1/api/admin/tls/certs"


def _entry(key: str, value: Any, source: str = "auto") -> dict[str, Any]:
    return {"key": key, "value": value, "source": source}


_ENTRIES = [_entry("cpu", {"cores": 8}), _entry("place", "attic", "user")]


def _nodes(nodes: dict[str, Any], steps: str = "", **more: Any) -> dict[str, Any]:
    replies = {_ALL: {"nodes": nodes}, _ONE: {"metadata": [_entry("fresh", 1, "user")]}}
    rights = more.pop("rights", "admin.nodes")
    return open_page(_CODE, "node-metadata", steps, replies=replies, rights=rights, **more)


def test_a_node_shows_what_is_known_and_only_ones_own_can_go() -> None:
    run = _nodes({"node.1": _ENTRIES})
    assert "node.1|2 entries, 1 of them added" in run["text"]
    assert 'cpu|{"cores":8}' in run["text"] and "place|attic" in run["text"]
    assert run["text"].count("Delete") == 1


def test_an_only_node_is_open() -> None:
    look = 'out.open = root.all().filter((e) => e.tag === "details").map((e) => e.open);'
    assert _nodes({"a": []}, look)["open"] == [True]
    assert _nodes({"b": [], "a": []}, look)["open"] == [False, False]


@pytest.mark.parametrize(
    ("typed", "sent"),
    [("attic", "attic"), ("5", 5), ("true", True), ('{\\"a\\":1}', {"a": 1}), ("", "")],
)
def test_an_entry_is_added_as_what_it_is(typed: str, sent: Any) -> None:
    steps = f'await set("Name", " a b "); await set("Value", "{typed}"); await press("Add");'
    run = _nodes({"node.1": _ENTRIES}, steps)
    assert run["sent"] == [["PUT", _ONE + "/a%20b", {"value": sent}]]
    assert run["said"] == ["Saved"] and "fresh|1" in run["text"]


def test_what_cannot_be_added_is_said_before() -> None:
    add = 'await press("Add");'
    assert "Enter a name" in _nodes({"node.1": _ENTRIES}, add)["text"]
    run = _nodes({"node.1": _ENTRIES}, 'await set("Name", "cpu");' + add)
    assert "The node fills this in itself" in run["text"] and run["sent"] == []
    run = _nodes({"node.1": _ENTRIES}, 'await set("Name", "a/b");' + add)
    assert "A name has no / in it" in run["text"] and run["sent"] == []
    run = _nodes({"node.1": _ENTRIES}, 'await set("Name", "x");' + add, refuse="PUT")
    assert "No, not this" in run["text"]


def test_deleting_an_entry_asks_and_draws_only_this_node() -> None:
    nodes = {"node.1": _ENTRIES, "other": [_entry("cpu", 1)]}
    delete = 'await press("Delete: place");'
    run = _nodes(nodes, delete)
    assert run["asked"] == ["Delete place of node.1?"]
    assert run["sent"] == [["DELETE", _ONE + "/place", None]]
    assert run["read"] == [_ALL, _ONE] and "fresh|1" in run["text"] and "other|" in run["text"]
    assert _nodes(nodes, delete, agree=False)["sent"] == []
    assert _nodes(nodes, delete, refuse="DELETE")["said"] == ["No, not this"]


def test_no_node_a_refusal_and_the_right() -> None:
    assert "No node has signed on yet" in _nodes({})["text"]
    assert "Could not load the nodes" in _nodes({}, refuse=_ALL)["text"]
    assert _nodes({}, rights="admin.settings")["read"] == []


# ----- certificates -----


def _cert(domain: str = "n1", year: int = 2990, *others: str) -> dict[str, Any]:
    return {
        "domain": domain,
        "domains": [domain, *others],
        "issued_at": "2020-01-02T10:00:00+00:00",
        "expires_at": f"{year}-01-02T10:00:00+00:00",
    }


def _certs(*certs: dict[str, Any], steps: str = "", on: bool = True, **more: Any) -> dict[str, Any]:
    ca = {"enabled": on, "ca_cn": "pebble CA", "cert_count": len(certs)}
    replies = {_CA: ca, _CERTS: {"certs": [*certs]}}
    rights = more.pop("rights", "admin.settings")
    return open_page(_CODE, "tls", steps, replies=replies, rights=rights, **more)


def test_a_certificate_says_for_what_and_how_long() -> None:
    text = _certs(_cert("n1", 2990, "alias"), _cert("old", 2021))["text"]
    assert "2 certificates, made by pebble CA" in text
    n1, old = text.split("n1|")[1].split("old|")
    assert n1.startswith("also for alias · made ") and "valid until" in n1 and "2990" in n1
    assert "Expired " in old and "valid until" not in old and "also for" not in old


@pytest.mark.parametrize(
    ("button", "method", "path"), [("Renew", "POST", "/renew"), ("Delete", "DELETE", "")]
)
def test_renewing_and_deleting_ask_first(button: str, method: str, path: str) -> None:
    steps = f'await press("{button}: n/1");'
    run = _certs(_cert("n/1"), steps=steps)
    assert len(run["asked"]) == 1 and run["read"].count(_CERTS) == 2
    assert run["sent"] == [[method, _CERTS + "/n%2F1" + path, None]]
    assert _certs(_cert("n/1"), steps=steps, agree=False)["sent"] == []
    assert _certs(_cert("n/1"), steps=steps, refuse=method)["said"] == ["No, not this"]


def test_switched_off_a_refusal_and_the_right() -> None:
    assert "Switch it on under Server settings" in _certs(on=False)["text"]
    assert "Could not load the certificates" in _certs(refuse=_CA)["text"]
    assert _certs(rights="admin.nodes")["read"] == []
