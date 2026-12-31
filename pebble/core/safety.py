"""Command safety guards — soft guardrails against destructive commands."""

import re
from bisect import bisect_left

# Soft guardrail — catches common accidental destructive commands but is
# trivially bypassable (e.g. extra spaces, shell variable expansion).
# The user approval prompt is the primary security boundary.
BLOCKED_PATTERNS = [
    "rm -rf /",
    "rm -rf /*",
    "mkfs",
    "shutdown",
    "reboot",
    "halt",
    "poweroff",
    "of=/dev/sd",
    "of=/dev/nvme",
    "of=/dev/vd",
    "of=/dev/xvd",
    "of=/dev/hd",
    "of=/dev/dm-",
    "of=/dev/md",
    "of=/dev/loop",
    "of=/dev/disk/",
    ":(){ :|:& };:",  # fork bomb
    "> /dev/sd",
    "> /dev/nvme",
    "> /dev/vd",
    "> /dev/xvd",
    "> /dev/hd",
    "> /dev/dm-",
    "> /dev/md",
    "> /dev/disk/",
    "mv / ",
    "chmod -R 777 /",
    "chown -R ",
    # Credential exfiltration via procfs
    "/proc/1/environ",
    "/proc/self/environ",
]


def sanitize_command(cmd: str) -> str:
    """Replace common unicode look-alikes that break the shell."""
    return (
        cmd.replace("\u2018", "'")  # left single curly quote
        .replace("\u2019", "'")  # right single curly quote
        .replace("\u201c", '"')  # left double curly quote
        .replace("\u201d", '"')  # right double curly quote
        .replace("\u2013", "-")  # en dash
        .replace("\u2014", "-")  # em dash
    )


#: Patterns that are plain words.  They match on word boundaries only, so
#: "halt" does not fire on "asphalt" and "shutdown" not on "graceful_shutdown".
_WORD_PATTERNS = frozenset({"mkfs", "shutdown", "reboot", "halt", "poweroff"})

#: The parts of a quoted heredoc (no shell expansion) fed to ``cat``/``tee``: its
#: body is file CONTENT being written, not commands being run.  Searched one by
#: one: a single pattern over all of it tries every pair of ``cat`` and ``<<``,
#: and holds up every chat of the node for seconds on a long command.
_WRITER = re.compile(r"\b(?:cat|tee)\b")
_HEREDOC = re.compile(r"(?=<<-?\s*(['\"])(?P<tag>[A-Za-z_][A-Za-z0-9_]*)(?P<end>\1))")
_CLOSING_LINE = re.compile(r"^[ \t]*(?P<tag>[A-Za-z_][A-Za-z0-9_]*)[ \t]*$", re.MULTILINE)

_BLOCK_HINT = (
    "If this is a false positive (the text is data, not a command you meant "
    "to run), tell the user; do not rephrase the command to avoid the match."
)


def _strip_data_heredocs(cmd: str) -> str:
    """Drop the bodies of quoted ``cat``/``tee`` heredocs.

    A session writing a test file whose CONTENT mentions "shutdown" (e.g.
    matching a server's log line) was blocked twice, and the model then
    assembled the word at runtime to slip past the guard.  The body of a
    quoted heredoc into cat/tee is never executed by this shell, so it is
    exempt; heredocs fed to an interpreter (``bash <<EOF``, ``python3 <<EOF``)
    and unquoted ones (which expand ``$(...)``) are still scanned.
    """
    if "<<" not in cmd:
        return cmd
    closing: dict[str, list[tuple[int, int]]] = {}
    for line in _CLOSING_LINE.finditer(cmd):
        closing.setdefault(line["tag"], []).append(line.span())
    writers = [m.span() for m in _WRITER.finditer(cmd)]

    kept = []
    done = 0  # up to here the command is dealt with
    line_start = seen = 0
    w = 0
    for heredoc in _HEREDOC.finditer(cmd):
        at = heredoc.start()
        line_start = max(line_start, cmd.rfind("\n", seen, at) + 1)
        seen = at
        # The first cat or tee before it, on the same line.
        while w < len(writers) and writers[w][0] < max(done, line_start):
            w += 1
        if w == len(writers) or writers[w][1] > at:
            continue
        ends = closing.get(heredoc["tag"], [])
        body = cmd.find("\n", heredoc.end("end")) + 1 if ends else 0
        i = bisect_left(ends, (body, 0))
        if not body or i == len(ends):
            continue
        start = writers[w][0]
        body_end, end = ends[i]
        kept.append(cmd[done:start])
        kept.append(cmd[start:end].replace(cmd[body:body_end], ""))
        done = end
    kept.append(cmd[done:])
    return "".join(kept)


def is_command_blocked(cmd: str) -> str | None:
    """Return reason string if command is blocked, None otherwise."""
    cmd_stripped = _strip_data_heredocs(cmd.strip())
    for pattern in BLOCKED_PATTERNS:
        if pattern in _WORD_PATTERNS:
            hit = re.search(rf"(?<![\w-]){re.escape(pattern)}(?![\w-])", cmd_stripped)
        else:
            hit = pattern in cmd_stripped  # type: ignore[assignment]
        if hit:
            return f"Blocked: command matches dangerous pattern '{pattern}'. {_BLOCK_HINT}"
    return None
