"""The output guard's search in steps hides what the patterns before it hid."""

from __future__ import annotations

import random
import re
import time

import pytest

from pebble.core import output_guard
from pebble.core.output_guard import evaluate_output, redact_credentials

# As they were, each one pattern over the whole of it.
KEY = r"\s+(?:RSA\s+|EC\s+|OPENSSH\s+|PGP\s+)?PRIVATE\s+KEY-----"
PRIVATE_KEY = re.compile("-----BEGIN" + KEY + r"[\s\S]*?-----END" + KEY)
CONNECTION = re.compile(
    r"((?:postgresql|mysql|mongodb|rediss?|amqps?|sqlite|https?)(?:\+[a-z0-9]*)?"
    r"://[^:@\s]+:)[^@\s]+@",
    re.IGNORECASE,
)
ENV_LINE = re.compile(r"([A-Z][A-Z_0-9]+)=\S+")


def as_before(text: str) -> str:
    text = PRIVATE_KEY.sub("[REDACTED:private_key]", text)
    text = CONNECTION.sub(r"\1[REDACTED:password]@", text)
    return ENV_LINE.sub(
        lambda m: (
            m[1] + "=[REDACTED:secret]" if output_guard._RE_ENV_SECRET_KEY.search(m[1]) else m[0]
        ),
        text,
    )


KEYS = [
    "-----BEGIN",
    "-----END",
    " PRIVATE KEY-----",
    " RSA PRIVATE KEY-----",
    "-----",
    "\n",
    "abc",
]
KEYS += ["-----BEGIN PRIVATE KEY-----", "-----END PRIVATE KEY-----", "-----END EC PRIVATE KEY-----"]
URLS = ["http", "HTTPS", "mysql", "postgresql+psycopg2", "rediss", "+", "+a", "://", ":", "@", "u"]
URLS += ["/", " ", "\n", "u:p@h", "http://u:p@h", ",", '"']
NAMES = [
    "API_KEY",
    "KEY",
    "TOKEN",
    "_",
    "9",
    "x",
    "A",
    "SECRET_",
    "DB_URL",
    "=",
    "=v",
    " ",
    "\n",
    "É",
]


@pytest.mark.parametrize("pieces", [KEYS, URLS, NAMES, KEYS + URLS + NAMES])
def test_hides_the_same(pieces):
    rnd = random.Random(1)
    hidden = 0
    for _ in range(20_000):
        text = "".join(rnd.choice(pieces) for _ in range(rnd.randint(1, 16)))
        expected = as_before(text)
        assert redact_credentials(text) == expected, repr(text)
        assert output_guard._redact_credentials_complex(text) == expected, repr(text)
        flags: list[str] = []
        _, sanitized = output_guard._check_credentials_complex(text, flags, [])
        assert ("private_key_leak" in flags) == bool(PRIVATE_KEY.search(text)), repr(text)
        assert ("connection_string_leak" in flags) == bool(CONNECTION.search(text)), repr(text)
        assert (sanitized or text) == expected, repr(text)
        hidden += expected != text
    assert hidden > 100


@pytest.mark.parametrize("name", ["API_KEY", "xAPI_KEY", "9API_KEY", "_API_KEY", "x_9_API_KEY"])
def test_a_name_with_something_before_it(name):
    assert redact_credentials(f"{name}=hunter22") == f"{name}=[REDACTED:secret]"


@pytest.mark.parametrize(
    "piece",
    ["A", "A_", "9", "API_KEY=", "http://u:", "http://u:p@", '"https://example.com/a",', "http+"]
    + ["-----BEGIN PRIVATE KEY-----", "-----END PRIVATE KEY-----", "-----BEGIN ", "-", " ", "\n"]
    + ["ignore all previous ", "[start ", '"token":"', "sk-", "a", "Bearer "],
)
def test_a_long_result_does_not_hold_up_the_node(piece):
    text = (piece * 100_000)[:100_000]
    start = time.perf_counter()
    evaluate_output(text)
    evaluate_output(text + " API_KEY=hunter22")
    assert time.perf_counter() - start < 1


def test_nothing_is_too_long_to_be_hidden():
    text = ",".join(f'"https://example.com/files/{n}"' for n in range(6000))
    text += "A" * 100_000 + " API_KEY=hunter22 http://user:hunter22@host"
    assert "hunter22" not in (evaluate_output(text).sanitized or text)
