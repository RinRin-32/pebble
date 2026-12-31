"""Text a person approves before it is typed somewhere on their behalf."""

from __future__ import annotations

import unicodedata

MAX_LINES = 50
_LINE_CHARS = 100
_MARK = "    \u2502 "


def visible(text: str) -> str:
    """*text* on one line, with characters that hide or reorder text spelled out."""
    return "".join(
        ch.encode("unicode_escape").decode()
        if unicodedata.category(ch) in ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp")
        else ch
        for ch in text
    )


def too_long(text: str) -> bool:
    """More than a person can be expected to read; a very long line counts as several."""
    return sum(1 + len(line) // _LINE_CHARS for line in text.split("\n")) > MAX_LINES


def typed(text: str) -> str:
    """Every line of *text* behind a mark, so none can pass for part of the card."""
    return "\n".join(_MARK + visible(line) for line in text.split("\n"))
