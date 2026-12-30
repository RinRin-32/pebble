"""UI files must never be mixed between versions (stale browser caches)."""

from __future__ import annotations

from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.routing import Mount
from starlette.testclient import TestClient

import pebble
from pebble.core.web_helpers import UIFiles

_ROOT = Path(pebble.__file__).parent


def test_every_ui_file_is_revalidated(tmp_path: Path) -> None:
    (tmp_path / "a.js").write_text("export {};")
    client = TestClient(Starlette(routes=[Mount("/shared", app=UIFiles(directory=tmp_path))]))
    first = client.get("/shared/a.js")
    assert first.headers["Cache-Control"] == "no-cache"
    again = client.get("/shared/a.js", headers={"If-None-Match": first.headers["ETag"]})
    assert again.status_code == 304
    assert again.headers["Cache-Control"] == "no-cache"


@pytest.mark.parametrize("server", ["server.py", "console/server.py"])
def test_servers_mount_the_revalidated_files(server: str) -> None:
    source = (_ROOT / server).read_text()
    assert source.count("app=UIFiles(directory=") == 2
    assert "app=StaticFiles(" not in source


@pytest.mark.parametrize("page", ["console/static/index.html", "ui/static/index.html"])
def test_a_ui_that_did_not_start_refetches_itself_once(page: str) -> None:
    html = (_ROOT / page).read_text()
    # Inline: a separate file could itself be the stale one.
    repair = html[html.index("pebble.ui.refetched") - 600 :]
    assert "window.TS_SHELL" in repair
    assert 'cache: "reload"' in repair
    assert html.index("pebble.ui.refetched") < html.index('src="/shared/shell.js"')
