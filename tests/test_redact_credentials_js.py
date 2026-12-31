"""The page's search for secrets hides what it did, and does not freeze the tab."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

_MODULE = Path(__file__).resolve().parent.parent / "pebble/shared_static/redact_credentials.js"

# The three patterns as they were, each over the whole of it.
_BEFORE = r"""
const KEY = /\s+(?:RSA\s+|EC\s+|OPENSSH\s+|PGP\s+)?PRIVATE\s+KEY-----/.source;
const PRIVATE_KEY = new RegExp("-----BEGIN" + KEY + "[^]*?-----END" + KEY, "g");
const CONNECTION =
  /((?:postgresql|mysql|mongodb|rediss?|amqps?|sqlite|https?)(?:\+[a-z0-9]*)?:\/\/[^:@\s]+:)[^@\s]+@/gi;
const ENV_LINE = /([A-Z][A-Z_0-9]+)=\S+/g;
const SECRET_NAME =
  /(?:^|_)(?:SECRET|TOKEN|PASSWORD|CREDENTIAL|DSN)(?:_|$)|(?:^|_)KEY(?:_|$)|^(?:DATABASE_URL|PEBBLE_DB_URL|DB_URL)$/i;
const before = (text) => text
  .replace(PRIVATE_KEY, "[REDACTED:private_key]")
  .replace(CONNECTION, "$1[REDACTED:password]@")
  .replace(ENV_LINE, (m, name) => SECRET_NAME.test(name) ? name + "=[REDACTED:secret]" : m);
"""

_KEYS = ["-----BEGIN", "-----END", " PRIVATE KEY-----", " RSA PRIVATE KEY-----", "-----", "\n"]
_KEYS += [
    "-----BEGIN PRIVATE KEY-----",
    "-----END PRIVATE KEY-----",
    "-----END EC PRIVATE KEY-----",
]
_URLS = ["http", "HTTPS", "mysql", "postgresql+psycopg2", "rediss", "+", "+a", "://", ":", "@"]
_URLS += ["u", "/", " ", "\n", "u:p@h", "http://u:p@h", ",", "$1", "$&"]
_NAMES = ["API_KEY", "KEY", "TOKEN", "_", "9", "x", "A", "SECRET_", "DB_URL", "=", "=v", " ", "É"]


def _node(source: str) -> Any:
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    module = _MODULE.read_text("utf-8").replace("export function", "function")
    run = subprocess.run(
        ["node", "-e", module + source], capture_output=True, text=True, timeout=60
    )
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


@pytest.mark.parametrize("pieces", [_KEYS, _URLS, _NAMES, _KEYS + _URLS + _NAMES])
def test_hides_the_same(pieces: list[str]) -> None:
    hidden, different = _node(
        f"""
        {_BEFORE}
        const pieces = {json.dumps(pieces)};
        let seed = 1;
        const rnd = (n) => (seed = (seed * 48271) % 2147483647) % n;
        let hidden = 0;
        const different = [];
        for (let i = 0; i < 30000; i++) {{
          let text = "";
          for (let n = rnd(16) + 1; n; n--) text += pieces[rnd(pieces.length)];
          const now = redactCredentials(text);
          if (now !== before(text)) different.push([text, now, before(text)]);
          if (now !== text) hidden++;
        }}
        console.log(JSON.stringify([hidden, different.slice(0, 3)]));
        """
    )
    assert hidden > 100
    assert different == []


def test_a_long_result_does_not_freeze_the_tab() -> None:
    pieces = ["A", "A_", "9", "API_KEY=", "http://u:", "http://u:p@", '"https://example.com/a",']
    pieces += ["http+", "-----BEGIN PRIVATE KEY-----", "-----END PRIVATE KEY-----", "-----BEGIN "]
    pieces += [" ", '"token":"', "'token':'", "sk-", "sk-proj-", "Bearer ", "token=", "auth="]
    slow = _node(
        f"""
        const slow = [];
        for (const piece of {json.dumps(pieces)}) {{
          const text = piece.repeat(4e5).slice(0, 4e5) + " API_KEY=hunter22";
          const start = performance.now();
          const out = redactCredentials(text);
          const ms = Math.round(performance.now() - start);
          if (ms > 500 || out.includes("hunter22")) slow.push([piece, ms]);
        }}
        console.log(JSON.stringify(slow));
        """
    )
    assert slow == []
