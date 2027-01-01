"""Text a person approves before it is typed somewhere on their behalf."""

from __future__ import annotations

import json
import re
import unicodedata
from typing import Any

MAX_LINES = 50
_LINE_CHARS = 100
_MARK = "    \u2502 "
# Characters that count as letters, marks or symbols but show nothing.
INVISIBLE = re.compile(
    "[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\ufe00-\ufe0e\uffa0\U000e0100-\U000e01ef]"
)


# The colours pebble itself puts into a card for the terminal.
_COLOUR = re.compile("(\x1b\\[(?:0|2|3[123])m)")


def visible(text: str) -> str:
    """*text* on one line, with characters that hide or reorder text spelled out."""
    if text.isprintable() and not INVISIBLE.search(text):
        return text
    return "".join(
        ch.encode("unicode_escape").decode()
        if unicodedata.category(ch) in ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp")
        or INVISIBLE.match(ch)
        else ch
        for ch in text
    )


def too_long(text: str) -> bool:
    """More than a person can be expected to read; a very long line counts as several."""
    return sum(1 + len(line) // _LINE_CHARS for line in text.split("\n")) > MAX_LINES


def typed(text: str) -> str:
    """Every line of *text* behind a mark, so none can pass for part of the card."""
    return "\n".join(_MARK + visible(line) for line in text.split("\n"))


def shown(text: str) -> str:
    """:func:`visible` for a longer text: line breaks and tabs stay."""
    return "\n".join("\t".join(map(visible, line.split("\t"))) for line in text.split("\n"))


def lines(text: str) -> list[str]:
    """The rows of *text*.  A line break at its end makes no row: say it in the card."""
    return shown(text).removesuffix("\n").split("\n")


def recoloured(text: str) -> str:
    """:func:`shown` for a card pebble has coloured.  What others wrote in it must have
    gone through :func:`shown` before, or the colours in it count as pebble's."""
    return "".join(part if i % 2 else shown(part) for i, part in enumerate(_COLOUR.split(text)))


def fields(name: str, value: Any) -> list[str]:
    """Rows that show an argument of a call in full."""
    if isinstance(value, dict) and value:
        return [row for k, v in value.items() for row in fields(f"{name} {k}", v)]
    if isinstance(value, list) and any(isinstance(v, (dict, list)) for v in value):
        return [row for i, v in enumerate(value, 1) for row in fields(f"{name} {i}", v)]
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    name = visible(name)
    if "\n" in text:
        return [f"    {name}:", *(_MARK + line for line in shown(text).split("\n"))]
    return [f"    {name}: {shown(text)}"]
