"""Keep other processes of the same user out of the server's memory.

Agents' commands run as the same user as the server, so without this they can
read its secrets from ``/proc/<pid>/environ``.  A process marked as not
dumpable has no readable ``environ``, ``mem`` or ``fd`` there, cannot be
traced, and leaves no core dump.

This is a stopgap: such a command can still send signals to the server.
"""

from __future__ import annotations

import ctypes
import sys

from pebble.core.log import get_logger

log = get_logger(__name__)

_PR_SET_DUMPABLE = 4


def protect_process() -> bool:
    """Protect this process.  Linux only; returns whether it worked."""
    if sys.platform != "linux":
        return False
    try:
        ok = ctypes.CDLL(None, use_errno=True).prctl(_PR_SET_DUMPABLE, 0, 0, 0, 0) == 0
    except (OSError, AttributeError):
        ok = False
    if not ok:
        log.warning("Commands of agents may be able to read this server's secrets (prctl failed)")
    return ok
