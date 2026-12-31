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

from pebble.core.env import has_secrets
from pebble.core.log import get_logger

log = get_logger(__name__)

_PR_SET_DUMPABLE = 4

FIX = (
    "Commands of agents can read this. Compare your compose file with compose.yaml: "
    "start with `exec pebble-server`, without --api-key, and use cleanenv in the health check."
)


def exposed_secrets(proc: Path = Path("/proc"), pid: str = "[0-9]*") -> list[str]:
    """Other processes whose secrets this user can read.  Names, never values."""
    found = []
    for folder in proc.glob(pid):
        if folder.name == str(os.getpid()):
            continue
        try:
            command = (folder / "cmdline").read_bytes().split(b"\0")
            name = Path(os.fsdecode(command[0])).name or "?"
            if any(arg == b"--api-key" or arg.startswith(b"--api-key=") for arg in command):
                found.append(f"process {folder.name} ({name}) has the API key on its command line")
            entries = os.fsdecode((folder / "environ").read_bytes()).split("\0")
        except OSError:
            continue
        if has_secrets(dict(e.split("=", 1) for e in entries if "=" in e)):
            found.append(f"the environment of process {folder.name} ({name}) is readable")
    return found


def warn_about_exposed_secrets() -> None:
    """Say so when the way pebble was started undoes the protection."""
    if any(arg.split("=")[0] == "--api-key" for arg in sys.argv):
        log.warning("The API key is on the command line, which every process here can read. " + FIX)
    # An old compose file leaves a shell with everything as the parent.
    for problem in exposed_secrets(pid=str(os.getppid())):
        log.warning(f"{problem}. {FIX}")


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
