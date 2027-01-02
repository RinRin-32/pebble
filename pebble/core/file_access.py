"""Which files the reading tools open without asking a person.

Commands of every chat run as one user on one disk.  ``read_file``, ``search``,
``diff_file`` and ``open_preview`` therefore ask for what is outside the chat's own
folders, and never open logins, keys and pebble's own settings.  It always goes by the real path, with
links resolved.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from pebble.core.config import settings_file

if TYPE_CHECKING:
    from collections.abc import Iterable

#: Logins and keys in the home folder, those of the coding agents included.
_IN_HOME = (
    ".ssh",
    ".gnupg",
    ".aws",
    ".azure",
    ".kube",
    ".docker",
    ".netrc",
    ".pgpass",
    ".npmrc",
    ".pypirc",
    ".git-credentials",
    ".password-store",
    ".mozilla",
    ".config/gh",
    ".config/gcloud",
    ".config/opencode",
    ".local/share/opencode",
    ".claude",
    ".claude.json",
    ".codex",
    ".gemini",
    "Library/Keychains",
    "Library/Cookies",
    # pebble's own settings, which may hold the login of its database.
    ".config/pebble",
    ".config/turnstone",
)
#: Other processes, devices, and the keys of the machine.
_ANYWHERE = (
    "/proc",
    "/sys",
    "/dev",
    "/root",
    "/run/secrets",
    "/etc/shadow",
    "/etc/gshadow",
    "/etc/sudoers",
    "/etc/ssl/private",
    "/etc/pebble",
    "/etc/turnstone",
)

REFUSED = "logins, keys and other processes are not read with this tool"
TOO_WIDE = "name a folder inside it, this one holds everything"


def _inside(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def never(real: str) -> str:
    """Why nobody opens the real path *real* with these tools, ``""`` if they may."""
    if real == "/":
        return TOO_WIDE
    home = os.path.realpath(os.path.expanduser("~"))
    # Some disks do not tell upper from lower case.
    places = [os.path.join(home, name) for name in _IN_HOME]
    elsewhere = (*_ANYWHERE, str(settings_file()))
    places += [spelt for name in elsewhere for spelt in (name, os.path.realpath(name))]
    low = real.lower()
    return REFUSED if any(_inside(low, place.lower()) for place in places) else ""


def own(real: str, folders: Iterable[str]) -> bool:
    """Whether the real path *real* is in one of the chat's own *folders*, or one of them.

    A folder that became a link is not the chat's own any more.
    """
    return any(
        _inside(real, os.path.realpath(folder))
        for folder in folders
        if folder and not os.path.islink(folder.rstrip("/"))
    )
