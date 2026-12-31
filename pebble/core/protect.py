"""Keep other processes of the same user out of the server's memory.

Agents' commands run as the same user as the server, so without this they can
read its secrets from ``/proc/<pid>/environ``.  A process marked as not
dumpable has no readable ``environ``, ``mem`` or ``fd`` there, cannot be
traced, and leaves no core dump.

This is a stopgap: such a command can still send signals to the server.
"""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path
from typing import NamedTuple

from pebble.core.env import has_secrets
from pebble.core.log import get_logger

log = get_logger(__name__)

_PR_SET_DUMPABLE = 4

FIX = (
    "Commands of agents can read this. Compare your compose file with compose.yaml: "
    "start with `exec pebble-server`, without --api-key, and use cleanenv in the health "
    "check and with `docker compose exec`."
)
TOOL_FIX = (
    "Commands of agents can read what an MCP server or a coding agent was given. "
    "Use a token that can do little."
)

_SERVERS = {"pebble-server", "pebble-console", "pebble-channel"}


class Exposed(NamedTuple):
    what: str
    #: Started by pebble (an MCP server, a coding agent), not by Docker.
    tool: bool


def _command(folder: Path) -> list[str]:
    try:
        return os.fsdecode((folder / "cmdline").read_bytes()).split("\0")
    except OSError:
        return []


def _parent(folder: Path) -> str:
    try:
        # "pid (name) state parent ...", and the name may contain anything.
        return (folder / "stat").read_text(errors="replace").rpartition(")")[2].split()[1]
    except (OSError, IndexError):
        return "0"


def _started_by_pebble(proc: Path) -> set[str]:
    """Everything below a server.  Its own start is above it, or beside it."""
    parents = {f.name: _parent(f) for f in proc.glob("[0-9]*")}
    found = {pid for pid in parents if _SERVERS & {Path(a).name for a in _command(proc / pid)[:2]}}
    servers = set(found)
    while more := {pid for pid, parent in parents.items() if parent in found} - found:
        found |= more
    return found - servers


def exposed_secrets(proc: Path = Path("/proc"), pid: str = "[0-9]*") -> list[Exposed]:
    """Other processes whose secrets this user can read.  Names, never values."""
    found = []
    by_pebble = _started_by_pebble(proc)
    for folder in proc.glob(pid):
        if folder.name == str(os.getpid()):
            continue
        command = _command(folder)
        name = Path(command[0]).name if command and command[0] else "?"
        tool = folder.name in by_pebble
        kind = "MCP server, coding agent or other tool" if tool else "not started by pebble"
        process = f"process {folder.name} ({name}, {kind})"
        if any(arg.split("=")[0] == "--api-key" for arg in command):
            found.append(Exposed(f"{process} has an API key on its command line", tool))
        try:
            entries = os.fsdecode((folder / "environ").read_bytes()).split("\0")
        except OSError:
            continue
        if has_secrets(dict(e.split("=", 1) for e in entries if "=" in e)):
            found.append(Exposed(f"{process} shows its environment", tool))
    return found


def warn_about_exposed_secrets() -> None:
    """Say so when the way pebble was started undoes the protection."""
    if any(arg.split("=")[0] == "--api-key" for arg in sys.argv):
        log.warning("The API key is on the command line, which every process here can read. " + FIX)
    # An old compose file leaves a shell with everything as the parent.
    for problem in exposed_secrets(pid=str(os.getppid())):
        log.warning(f"{problem.what}. {FIX}")


def protect_process() -> bool:
    """Protect this process.  Linux only; returns whether it worked."""
    if sys.platform != "linux":
        return False
    try:
        ok = bool(ctypes.CDLL(None).prctl(_PR_SET_DUMPABLE, 0, 0, 0, 0) == 0)
    except (OSError, AttributeError):
        ok = False
    if not ok:
        log.warning("Commands of agents may be able to read this server's secrets (prctl failed)")
    warn_about_exposed_secrets()
    return ok
