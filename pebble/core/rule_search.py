"""Search for a judge rule's pattern without holding up the node.

Python searches a pattern without letting any other thread run, and
``curl.*-o.*&&.*sh`` tries every way to split a long line: 2,500 characters
can take seconds, in which no chat of the node gets a turn.  The built-in
patterns that do this have a twin here that finds **exactly the same** in time
that grows with the length only.  The rules keep their patterns, which say
what is meant; ``tests/test_rule_search.py`` compares the two.

Rules an admin writes are searched as they are, see docs/judge.md.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable


def _chain(*steps: str) -> Callable[[str], bool]:
    """Search for ``step.*step.*step``: one after the other, on one line.

    Instead of trying every split, it keeps the stretches of text where the
    next step may start, and goes through the text once per step.

    A step that takes in blanks may end in several places, and a blank can be
    a new line.  ``<`` and ``>`` in it mark its first and its last end.
    """
    compiled = []
    for step in steps:
        body = step if "<" in step else step + "<>"
        # In a lookahead, so that steps that overlap are all found.
        compiled.append(re.compile(f"(?=(?:{body.replace('<', '()').replace('>', '()')}))"))

    def search(text: str) -> bool:
        may_start = [(0, len(text))]
        for step in compiled:
            found: list[tuple[int, int]] = []
            i = 0
            line_end = -1
            for match in step.finditer(text):
                while i < len(may_start) and may_start[i][1] < match.start():
                    i += 1
                if i == len(may_start):
                    break
                if match.start() < may_start[i][0]:
                    continue
                first, last = match.start(1), match.start(2)
                if last > line_end:
                    line_end = text.find("\n", last)
                    line_end = len(text) if line_end < 0 else line_end
                if found and first <= found[-1][1]:
                    found[-1] = (found[-1][0], max(found[-1][1], line_end))
                else:
                    found.append((first, line_end))
            if not found:
                return False
            may_start = found
        return True

    return search


def _cloud(text: str) -> bool:
    """A cloud program, and one of the words anywhere after it."""
    program = re.search(r"\b(?:az|gcloud)\s", text)
    words = re.compile(r"\s(?:apply|create|delete|destroy|scale|deploy|remove)\b")
    return program is not None and words.search(text, program.end() - 1) is not None


def _curl_method(text: str) -> bool:
    """``curl``, only options, then ``-X POST``."""
    options = re.compile(r"curl\s+(?:-[a-zA-Z]*\s+)*")
    wanted = re.compile(r"curl\s+(?:-[a-zA-Z]*\s+)*-X\s+(?:POST|PUT|DELETE|PATCH)")
    at = 0
    while run := options.search(text, at):
        if wanted.match(text, run.start()):
            return True
        at = run.end()  # a curl among these options would end at the same place
    return False


def _same(pattern: str) -> Callable[[str], bool]:
    compiled = re.compile(pattern)
    return lambda text: compiled.search(text) is not None


_GET = r"(?:curl|wget)"
_RM = r"rm\s+(?:-(?=[a-z]*f)[a-z]*\s+)?/"
_RUNS = r"(?:python3?|node|ruby|perl|php|jq)\b"
_BROWSER = r"(?:playwright|puppeteer|selenium|browser\.use)"

#: By the pattern as the rule has it.
_TWINS: dict[str, Callable[[str], bool]] = {
    r"(curl|wget).*\|\s*(ba)?sh": _chain(_GET, r"\|\s*(?:ba)?sh"),
    r"(curl|wget)\s+.*-o\s+\S+.*&&.*(chmod\s+\+x|bash|sh|python3?|node)(\s|$)": _chain(
        _GET + r"\s<\s*>",
        r"-o\s+\S",
        r"&&",
        r"(?:chmod\s+\+x|bash|sh|python3?|node)(?:\s|$)",
    ),
    r"(curl|wget)\s+\S+.*&&\s*(bash|sh|python3?|node)(\s|$)": _chain(
        _GET + r"\s+\S", r"&&\s*(?:bash|sh|python3?|node)(?:\s|$)"
    ),
    r"(curl|wget)\s+\S+.*\|\s*(python3?|node|ruby|perl|php|jq)\b": _chain(
        _GET + r"\s+\S", r"\|\s*" + _RUNS
    ),
    r"(curl|wget)\s+\S+.*-O\s*-\s*\|\s*(python3?|node|ruby|perl|php|jq)\b": _chain(
        _GET + r"\s+\S", r"-O\s*-\s*\|\s*" + _RUNS
    ),
    r"(playwright|puppeteer|selenium|browser\.use).*(cookie|session|profile|export|sync|token)": (
        _chain(_BROWSER, r"(?:cookie|session|profile|export|sync|token)")
    ),
    r"(cookie|session|profile|export).*(playwright|puppeteer|selenium|browser\.use)": _chain(
        r"(?:cookie|session|profile|export)", _BROWSER
    ),
    r"curl\s+(-[a-zA-Z]*\s+)*-X\s+(POST|PUT|DELETE|PATCH)": _curl_method,
    r"\b(az|gcloud)\s+(?:\S+\s+)*(apply|create|delete|destroy|scale|deploy|remove)\b": _cloud,
    r"rm\s+(-[a-z]*f[a-z]*\s+)?/(etc|usr|var|home|opt|root|boot|lib|bin|sbin|dev|proc|sys)\b": (
        _same(_RM + r"(?:etc|usr|var|home|opt|root|boot|lib|bin|sbin|dev|proc|sys)\b")
    ),
    r"rm\s+(-[a-z]*f[a-z]*\s+)?/\s": _same(_RM + r"\s"),
    r"rm\s+(-[a-z]*f[a-z]*\s+)?/$": _same(_RM + r"$"),
}


def found(pattern: str, text: str) -> bool:
    """Like ``re.search(pattern, text) is not None``."""
    twin = _TWINS.get(pattern)
    return twin(text) if twin else re.search(pattern, text) is not None
