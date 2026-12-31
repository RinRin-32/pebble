"""Find a person's own CLI folders that are mounted writable into a node.

A command in the node can then add a hook to ``~/.claude/settings.json``, and
it runs on the host, as that person, the next time they start Claude Code.
Coding agents get a folder of their own instead (docs/coding-dispatch.md).
"""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath

#: Settings in these can start programs.
_CLI_HOMES = (".claude", ".claude.json", ".codex", ".config/opencode")

FIX = (
    "Give the coding agents a folder of their own with only their login in it, "
    "for example ~/.pebble-claude. See 'Authentication' in docs/coding-dispatch.md."
)

# "- source:target[:options]", the short form of a compose volume.  The source
# may hold a "${HOME:-...}".
_COMPOSE_VOLUME = re.compile(
    r"""^\s*-\s*["']?(?P<source>(?:\$\{[^}]*\}|[^:"'\s])+):(?P<target>/[^:"'\s]+)"""
    r"""(?::(?P<options>[\w,]+))?["']?\s*(?:\#.*)?$"""
)


def _cli_home(source: str, target: str) -> bool:
    """Both sides are the CLI's usual place, so *source* is somebody's own."""
    return any(
        source.rstrip("/").endswith("/" + home) and target.rstrip("/").endswith("/" + home)
        for home in _CLI_HOMES
    )


def in_compose(text: str) -> list[str]:
    """Sources of such mounts in a compose file."""
    found = []
    for line in text.splitlines():
        m = _COMPOSE_VOLUME.match(line)
        if (
            m
            and "ro" not in (m["options"] or "").split(",")
            and _cli_home(m["source"], m["target"])
        ):
            found.append(m["source"])
    return list(dict.fromkeys(found))


def in_mountinfo(text: str) -> list[str]:
    """Mount points of such mounts, from ``/proc/self/mountinfo``."""
    found = []
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 6:
            continue
        # Fields: id, parent, device, folder on that device, mount point, options.
        source, target, options = fields[3], fields[4], fields[5].split(",")
        if "ro" not in options and _cli_home(source, target):
            found.append(target)
    return list(dict.fromkeys(found))


def compose_files_with_overrides(files: list[Path]) -> list[Path]:
    """*files* plus the override file that Compose merges into each."""
    out = []
    for f in files:
        out.append(f)
        name = PurePosixPath(f.name)
        out += [
            o
            for ext in (".yaml", ".yml")
            if (o := f.with_name(f"{name.stem}.override{ext}")).is_file()
        ]
    return list(dict.fromkeys(out))
