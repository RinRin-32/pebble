"""The browser container (``pebble/deploy/browser``) without a browser."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import subprocess
import sys
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml
from starlette.testclient import TestClient

from pebble.core.browser import ACTIONS

if TYPE_CHECKING:
    from collections.abc import Iterator

ROOT = Path(__file__).resolve().parent.parent
DIR = ROOT / "pebble/deploy/browser"


sys.path.append(str(DIR))  # the container's files import each other


def _load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(f"browser_{name}", DIR / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up
    spec.loader.exec_module(module)
    return module


gateway = _load("gateway")
server = _load("server")


@pytest.mark.parametrize(
    "addr",
    [
        "127.0.0.1", "10.0.0.1", "172.18.0.2", "192.168.1.1", "169.254.169.254",
        "100.87.3.102", "0.0.0.0", "224.0.0.1", "::1", "fe80::1%eth0", "fd00::1",
        "::ffff:192.168.1.1", "64:ff9b::c0a8:101", "2002:c0a8:101::", "2001:0:1::1", "nonsense",
    ],
)  # fmt: skip
def test_private_addresses_are_not_public(addr: str) -> None:
    assert not gateway.is_public(addr)


@pytest.mark.parametrize("addr", ["1.1.1.1", "2606:4700:4700::1111", "64:ff9b::101:101"])
def test_public_addresses(addr: str) -> None:
    assert gateway.is_public(addr)


def test_a_name_with_any_private_address_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    async def go(addrs: list[str], port: int = 443) -> list[str]:
        async def fake(*_a: Any, **_k: Any) -> list[Any]:
            return [(0, 0, 0, "", (a, port)) for a in addrs]

        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", fake)
        return list(await gateway.resolve("host.example", port))

    assert asyncio.run(go(["1.1.1.1"])) == ["1.1.1.1"]
    with pytest.raises(gateway.RefusedError):
        asyncio.run(go(["1.1.1.1", "192.168.1.1"]))
    with pytest.raises(gateway.RefusedError):
        asyncio.run(go(["1.1.1.1"], port=22))


def test_plain_requests_are_rewritten() -> None:
    host, port, head = gateway.rewrite_plain(
        b"GET http://a.example/x?y=1 HTTP/1.1\r\nHost: a.example\r\n"
        b"Proxy-Connection: keep-alive\r\nConnection: keep-alive\r\n\r\n"
    )
    assert (host, port) == ("a.example", 80)
    assert head == b"GET /x?y=1 HTTP/1.1\r\nHost: a.example\r\nConnection: close\r\n\r\n"
    with pytest.raises(ValueError):
        gateway.rewrite_plain(b"GET /v1/x HTTP/1.1\r\n\r\n")


class _Fake:
    """Stands in for the agent-browser command."""

    def __init__(self) -> None:
        self.url, self.name = "https://a.example/", "Buy"
        self.log: list[tuple[str, ...]] = []

    async def run(self, session: str, *args: str) -> dict[str, Any]:
        self.log.append((session, *args))
        if args[0] == "open":
            self.url = args[1]
        if args[0] == "snapshot":
            return {"snapshot": "- button", "refs": {"e1": {"role": "button", "name": self.name}}}
        return {"get url": {"url": self.url}, "get title": {"title": "A"}}.get(
            " ".join(args[:2]), {"text": "words"}
        )


@pytest.fixture
def box(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, _Fake]]:
    fake = _Fake()
    monkeypatch.setattr(server, "run", fake.run)
    monkeypatch.setattr(server, "unsandboxed", lambda: False)
    server.sessions.clear()
    monkeypatch.setattr(server, "_slots", asyncio.Lock())
    with TestClient(server.app) as client:
        yield client, fake


BUY = {"url": "https://a.example/", "ref": "e1", "expect": {"role": "button", "name": "Buy"}}


def _open(client: TestClient, session: str = "one") -> Any:
    return client.post(f"/v1/{session}/open", json={"url": "https://a.example/"})


def test_click_what_was_shown(box: tuple[TestClient, _Fake]) -> None:
    client, fake = box
    page = _open(client).json()
    assert page["text"] == "words" and page["elements"] == "- button"
    assert client.post("/v1/one/click", json=BUY).status_code == 200
    assert ("one", "click", "@e1") in fake.log


@pytest.mark.parametrize("change", ["page", "element", "claimed page", "ref"])
def test_a_changed_page_is_not_clicked(box: tuple[TestClient, _Fake], change: str) -> None:
    client, fake = box
    _open(client)
    body: dict[str, Any] = dict(BUY)
    if change == "page":
        fake.url = "https://evil.example/"
    elif change == "element":
        body["expect"] = {"role": "button", "name": "Cancel"}
    elif change == "claimed page":
        body["url"] = "https://other.example/"
    else:
        body["ref"] = "e1 --headed"
    assert client.post("/v1/one/click", json=body).status_code == 409
    assert not any(entry[1] == "click" for entry in fake.log)


def test_values_cannot_become_options(box: tuple[TestClient, _Fake]) -> None:
    client, fake = box
    _open(client)
    assert client.post("/v1/one/fill", json={**BUY, "value": "--state"}).status_code == 400
    assert client.post("/v1/one/press", json={**BUY, "value": "--state"}).status_code == 400
    assert client.post("/v1/one/open", json={"url": "file:///etc/passwd"}).status_code == 400
    assert not any("--state" in entry for entry in fake.log)


def test_one_chat_at_a_time(box: tuple[TestClient, _Fake], monkeypatch: pytest.MonkeyPatch) -> None:
    client, _ = box
    _open(client)
    assert _open(client, "two").status_code == 409
    monkeypatch.setattr(server, "YIELD_SECONDS", 0)
    assert _open(client, "two").status_code == 200
    assert list(server.sessions) == ["two"]


def test_closing_ends_the_browser_itself(
    box: tuple[TestClient, _Fake], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # policy.json denies agent-browser's own close command.
    browser = subprocess.Popen(["sleep", "60"])
    threading.Thread(target=browser.wait, daemon=True).start()
    (tmp_path / "one.pid").write_text(str(browser.pid))
    monkeypatch.setattr(server, "state_file", lambda name, kind: tmp_path / f"{name}.{kind}")
    client, _ = box
    _open(client)
    assert client.post("/v1/one/close", json={}).json() == {"closed": True}
    assert browser.poll() is not None and not server.sessions


def test_refuses_to_run_without_the_sandbox(
    box: tuple[TestClient, _Fake], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = box
    monkeypatch.setattr(server, "unsandboxed", lambda: True)
    assert _open(client).status_code == 500
    assert not server.sessions


def test_wrapper_keeps_the_sandbox_and_the_proxy(tmp_path: Path) -> None:
    script = (DIR / "chromium-sandboxed").read_text().replace("/usr/bin/chromium", "printf '%s\\n'")
    script = script.replace("exec printf", "printf")
    out = subprocess.run(
        ["bash", "-c", script, "x", "--no-sandbox", "--proxy-server=direct://", "--headless=new"],
        env={"BROWSER_PROXY": "http://gw:3128", "PATH": "/usr/bin:/bin"},
        capture_output=True, text=True, check=True,
    ).stdout.splitlines()  # fmt: skip
    assert "--headless=new" in out and "--proxy-server=http://gw:3128" in out
    assert "--no-sandbox" not in out and "--proxy-server=direct://" not in out


def test_compose_keeps_the_browser_shut_in() -> None:
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text())
    box = compose["services"]["browser"]
    assert compose["networks"]["browser-net"]["internal"] is True
    assert box["networks"] == ["browser-net"]
    assert box["cap_drop"] == ["ALL"] and box["read_only"] is True
    assert "ports" not in box and "ports" not in compose["services"]["browser-gateway"]
    assert not any("unconfined" in o for o in box["security_opt"])
    policy = json.loads((DIR / "policy.json").read_text())
    assert policy["default"] == "deny" and set(policy) == {"default", "allow"}
    # For the server alone, see the next test.  No other tab command.
    assert [a for a in policy["allow"] if a.startswith("tab")] == ["tab_switch"]
    assert json.loads((DIR / "seccomp.json").read_text())["defaultAction"] == "SCMP_ACT_ERRNO"


@pytest.mark.parametrize("action", ["tab", "tab_switch", "tab_new", "tab_close", "window"])
def test_an_agent_cannot_switch_windows(box: tuple[TestClient, _Fake], action: str) -> None:
    client, fake = box
    _open(client)
    for body in ({"value": "t2"}, {"ref": "t2"}, {**BUY, "value": "t2"}):
        assert client.post(f"/v1/one/{action}", json=body).status_code == 404
    assert not any(entry[1].startswith("tab") for entry in fake.log)
    assert action not in ACTIONS  # nor does the tool offer it


@pytest.mark.parametrize(
    ("line", "shown"),
    [
        ('- link "A" [ref=e1, url=https://a.example/x?y=[1]]', None),
        ('- link "A" [ref=e1, url=https://a.example/] hint="menu"', None),
        ('- link "A" [ref=e1, url=https://a.example/]: words', None),
        ('- link "A" [ref=e1, url=javascript:pay(1, 2)]', '- link "A" [ref=e1]'),
        ('- link "A" [ref=e1, url=mailto:a@b.example]', '- link "A" [ref=e1]'),
        ('- link "A" [ref=e1, url=]', '- link "A" [ref=e1]'),
        (f'- link "A" [ref=e1, url=https://a.example/{"x" * 300}]', '- link "A" [ref=e1]'),
        ('- button "url=https://a.example/" [ref=e1]', None),
    ],
)
def test_only_addresses_that_open_can_follow_are_listed(line: str, shown: str | None) -> None:
    assert server.with_links(f"- main\n  {line}") == f"- main\n  {shown or line}"


def test_a_long_list_loses_addresses_before_elements() -> None:
    url = "https://a.example/" + "x" * 200
    lines = [f'- link "{i}" [ref=e{i}, url={url}{i}]' for i in range(1500)]
    lines.append('- button "Next" [ref=e9000]')
    bare = [f'- link "{i}" [ref=e{i}]' for i in range(1500)]
    shown = server.fit("\n".join(lines)).splitlines()
    assert len(shown) == len(lines) and shown[-1] == lines[-1] and shown[0] == lines[0]
    assert set(shown) <= {*lines, *bare} and len("\n".join(shown)) <= server.MAX_ELEMENTS
    # Even without addresses there may be too much; then it ends with a whole line.
    many = [f'- button "{"y" * 60}" [ref=e{i}]' for i in range(5000)]
    shown = server.fit("\n".join(many)).splitlines()
    assert 1000 < len(shown) < 5000 and set(shown) <= set(many)


def test_a_look_shows_no_more_than_fits(
    box: tuple[TestClient, _Fake], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, fake = box
    rows = "\n".join(f'- button "{i}" [ref=e{i}]' for i in range(100))
    real = fake.run

    async def run(session: str, *args: str) -> dict[str, Any]:
        return (
            {"snapshot": rows, "refs": {}} if args[0] == "snapshot" else await real(session, *args)
        )

    monkeypatch.setattr(server, "run", run)
    monkeypatch.setattr(server, "MAX_ELEMENTS", 500)
    shown = _open(client).json()["elements"]
    assert 400 < len(shown) <= 500 and rows.startswith(shown + "\n")


def test_links_are_asked_for(box: tuple[TestClient, _Fake]) -> None:
    client, fake = box
    _open(client)
    assert ("one", "snapshot", "-c", "-i", "--urls") in fake.log


def _personal(client: TestClient) -> Any:
    return client.post("/v1/one/state", json={}).json()["personal"]


@pytest.mark.parametrize(
    ("action", "value", "after"),
    [
        ("click", None, False),
        ("press", "Enter", False),
        ("press", "a", True),
        ("press", "Shift+A", True),
        ("press", "Control+a", False),
        ("press", "Control+Shift+a", False),
        ("fill", "ann", True),
    ],
)
def test_typing_makes_a_browser_personal_until_it_is_closed(
    box: tuple[TestClient, _Fake], action: str, value: Any, after: bool
) -> None:
    client, _ = box
    _open(client)
    assert _personal(client) is False
    body = {
        "url": "https://a.example/",
        "ref": "e1",
        "expect": {"role": "button", "name": "Buy"},
        "value": value,
    }
    assert client.post(f"/v1/one/{action}", json=body).status_code == 200
    _open(client)
    assert _personal(client) is after
    client.post("/v1/one/close", json={})
    _open(client)
    assert _personal(client) is False


def test_a_take_over_makes_it_personal(box: tuple[TestClient, _Fake]) -> None:
    client, fake = box
    _open(client)
    server.sessions["one"].turn = 1
    assert _personal(client) is True
    # What was judged before that does not run any more.
    body = {"url": "https://a.example/logout", "personal": False}
    assert client.post("/v1/one/open", json=body).status_code == 409
    assert fake.url == "https://a.example/"
    assert client.post("/v1/one/open", json={**body, "personal": True}).status_code == 200
