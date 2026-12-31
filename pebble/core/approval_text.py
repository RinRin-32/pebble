"""Text a person approves before it is typed somewhere on their behalf."""

from __future__ import annotations

import re
import unicodedata

MAX_LINES = 50
_LINE_CHARS = 100
_MARK = "    \u2502 "
# Characters that count as letters, marks or symbols but show nothing.
INVISIBLE = re.compile(
    "[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\ufe00-\ufe0e\uffa0\U000e0100-\U000e01ef]"
)


def visible(text: str) -> str:
    """*text* on one line, with characters that hide or reorder text spelled out."""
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
