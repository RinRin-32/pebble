"""UI files must never be mixed between versions (stale browser caches)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.routing import Mount
from starlette.testclient import TestClient

import pebble
from pebble.core.web_helpers import UIFiles, version_html

_ROOT = Path(pebble.__file__).parent


def test_every_ui_file_is_revalidated(tmp_path: Path) -> None:
    (tmp_path / "a.js").write_text("export {};")
    client = TestClient(Starlette(routes=[Mount("/shared", app=UIFiles(directory=tmp_path))]))
    first = client.get("/shared/a.js")
    assert first.headers["Cache-Control"] == "no-cache"
    again = client.get("/shared/a.js", headers={"If-None-Match": first.headers["ETag"]})
    assert again.status_code == 304
    assert again.headers["Cache-Control"] == "no-cache"


def test_a_file_asked_for_by_its_content_is_kept(tmp_path: Path) -> None:
    file = tmp_path / "a.js"
    file.write_text("export {};")
    client = TestClient(Starlette(routes=[Mount("/shared", app=UIFiles(directory=tmp_path))]))
    page = version_html('<script src="/shared/a.js"></script>', shared_dir=tmp_path)
    url = re.search(r'src="([^"]+)"', page)[1]
    assert "immutable" in client.get(url).headers["Cache-Control"]
    # The release alone, another version, or a file changed since then.
    assert client.get(url.rsplit("-", 1)[0]).headers["Cache-Control"] == "no-cache"
    file.write_text("export const changed = 1;")
    assert client.get(url).headers["Cache-Control"] == "no-cache"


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


_RUN = """
const events = {}, timers = [], fetched = [], store = {};
let reloads = 0;
const window = { addEventListener: (name, run) => (events[name] = run) };
const location = { origin: "http://x", reload: () => reloads++ };
const performance = { getEntriesByType: () => [{ name: "http://x/shared/shell.js" }, { name: "http://x/v1/api/a" }] };
const sessionStorage = { getItem: (k) => store[k] ?? null, setItem: (k, v) => (store[k] = v) };
const setTimeout = (run) => timers.push(run);
const fetch = async (url) => (fetched.push(url), { blob: async () => {} });
SCRIPT
(async () => {
  for (let load = 0; load < 2; load++) {
    events.load();
    if (SHELL_COMES) window.TS_SHELL = {};
    timers.splice(0).forEach((run) => run());
    await new Promise((done) => setImmediate(done));
  }
  console.log(JSON.stringify({ fetched, reloads }));
})();
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.parametrize("page", ["console/static/index.html", "ui/static/index.html"])
@pytest.mark.parametrize("shell_comes", [True, False])
def test_repair_waits_for_a_shell_that_comes_after_load(page: str, shell_comes: bool) -> None:
    html = (_ROOT / page).read_text()
    start = html.rindex("<script>", 0, html.index("pebble.ui.refetched")) + len("<script>")
    script = html[start : html.index("</script>", start)]
    code = _RUN.replace("SCRIPT", script).replace("SHELL_COMES", json.dumps(shell_comes))
    done = subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True)
    expected = (
        {"fetched": [], "reloads": 0}
        if shell_comes
        else {"fetched": ["http://x/shared/shell.js"], "reloads": 1}
    )
    assert json.loads(done.stdout) == expected
