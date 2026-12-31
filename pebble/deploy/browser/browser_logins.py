"""Saved logins: cookies of the sites a person logged in to, one file per user.

Files live on a volume only the browser container mounts, encrypted with a key
that pebble sends along and this container never writes down.  Only cookies of
the sites in the list are kept.  Chromium's own profile is still thrown away.
"""

from __future__ import annotations

import base64
import binascii
import glob
import json
import os
import re
import time
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from cryptography.fernet import Fernet, InvalidToken
from websockets.asyncio.client import connect

DIR = Path(os.environ.get("BROWSER_LOGINS_DIR", "/logins"))
MAX_SITES = 200
MAX_COOKIES = 3000

_PROFILE = re.compile(r"[0-9a-f]{64}")
# What Storage.setCookies takes of what Storage.getCookies gives.
_COOKIE_FIELDS = (
    "name", "value", "path", "secure", "httpOnly", "sameSite", "priority",
    "sourceScheme", "sourcePort", "partitionKey",
)  # fmt: skip


def related(host: str, site: str) -> bool:
    """Whether a login of *site* can count on *host*."""
    return host == site or host.endswith("." + site) or site.endswith("." + host)


def _within(domain: str, site: str) -> bool:
    return domain == site or domain.endswith("." + site)


def _domain(cookie: dict[str, Any]) -> str:
    return str(cookie.get("domain") or "").lstrip(".").lower()


def host_of(url: str) -> str:
    try:
        parts = urlsplit(url)
        return (parts.hostname or "").lower() if parts.scheme == "https" else ""
    except ValueError:
        return ""


def site_of(host: str, cookies: list[dict[str, Any]]) -> str | None:
    """The widest domain that has a cookie for *host*; None without cookies.

    Browsers refuse cookies for ``co.uk`` and the like, so this never spans two
    owners' sites.
    """
    fitting = [d for c in cookies if (d := _domain(c)) and _within(host, d)]
    return min(fitting, key=len) if fitting else None


class Logins:
    """One user's saved logins, read from and written to their file."""

    def __init__(self, profile: str, key: str) -> None:
        if not _PROFILE.fullmatch(profile):
            raise ValueError("bad profile")
        with suppress(binascii.Error):
            if len(base64.urlsafe_b64decode(key)) == 32:
                self.profile, self._key = profile, Fernet(key)
                self._path = DIR / f"{profile}.bin"
                self.sites: dict[str, int] = {}
                self.cookies: list[dict[str, Any]] = []
                self.on = False
                self._load()
                return
        raise ValueError("bad key")

    def _load(self) -> None:
        try:
            data = json.loads(self._key.decrypt(self._path.read_bytes()))
        except FileNotFoundError:
            return
        except (OSError, ValueError, InvalidToken):
            # The key changed: nobody can read it any more.
            self.on = self._path.exists()
            return
        self.on = True
        self.sites = {str(k): int(v) for k, v in data["sites"].items()}
        self.cookies = [c for c in data["cookies"] if isinstance(c, dict)]

    def save(self) -> None:
        self.on = True
        data = json.dumps({"sites": self.sites, "cookies": self.cookies}).encode()
        temp = self._path.with_suffix(".new")
        with open(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
            f.write(self._key.encrypt(data))
            f.flush()
            os.fsync(f.fileno())
        temp.replace(self._path)

    def delete(self) -> None:
        self.on = False
        self.sites, self.cookies = {}, []
        self._path.unlink(missing_ok=True)

    def forget(self, site: str) -> None:
        self.sites.pop(site, None)
        self._keep_listed(self.cookies)
        self.save()

    def covers(self, url: str) -> bool:
        """Whether *url* is a page where a saved login may count."""
        with suppress(ValueError):
            host = (urlsplit(url).hostname or "").lower()
            return any(related(host, site) for site in self.sites)
        return True

    def update(self, cookies: list[dict[str, Any]], used: set[str]) -> None:
        """Take over the browser's cookies.  *used*: hosts a person logged in on."""
        for host in used:
            site = site_of(host, cookies)
            if site is None:
                continue
            for narrower in [s for s in self.sites if _within(s, site)]:
                del self.sites[narrower]
            if not any(_within(site, s) for s in self.sites):
                self.sites[site] = int(time.time())
        while len(self.sites) > MAX_SITES:
            del self.sites[min(self.sites, key=self.sites.__getitem__)]
        self._keep_listed(cookies)
        self.save()

    def _keep_listed(self, cookies: list[dict[str, Any]]) -> None:
        self.cookies = [c for c in cookies if any(_within(_domain(c), s) for s in self.sites)][
            :MAX_COOKIES
        ]

    def for_browser(self) -> list[dict[str, Any]]:
        """The cookies as Chromium wants them back."""
        out = []
        for c in self.cookies:
            cookie = {k: c[k] for k in _COOKIE_FIELDS if c.get(k) is not None}
            if not c.get("session") and isinstance(c.get("expires"), (int, float)):
                if c["expires"] <= time.time():
                    continue
                cookie["expires"] = c["expires"]
            domain = str(c.get("domain") or "")
            if domain.startswith("."):
                cookie["domain"] = domain
            else:  # only for this very host
                scheme = "https" if c.get("secure") or c.get("sourceScheme") == "Secure" else "http"
                cookie["url"] = f"{scheme}://{domain}{c.get('path') or '/'}"
            out.append(cookie)
        return out


def _devtools(pid: int) -> str:
    """Chromium's own control address, for the browser that process *pid* started."""
    family = {pid}
    for stat in sorted(glob.glob("/proc/[0-9]*/stat"), key=lambda p: int(p.split("/")[2])):
        with suppress(OSError, ValueError, IndexError):
            child = int(stat.split("/")[2])
            parent = int(Path(stat).read_text().rsplit(")", 1)[1].split()[1])
            argv = Path(f"/proc/{child}/cmdline").read_bytes().decode(errors="replace").split("\0")
            if parent not in family:
                continue
            family.add(child)
            for arg in argv:
                if arg.startswith("--user-data-dir="):
                    lines = (Path(arg.split("=", 1)[1]) / "DevToolsActivePort").read_text().split()
                    return f"ws://127.0.0.1:{int(lines[0])}{lines[1]}"
    raise OSError("no browser")


async def chromium(pid: int, method: str, **params: Any) -> dict[str, Any]:
    """One command to Chromium itself; the agent's commands cannot do this."""
    async with connect(_devtools(pid), max_size=64 * 1024 * 1024, proxy=None) as ws:
        await ws.send(json.dumps({"id": 1, "method": method, "params": params}))
        async for raw in ws:
            reply = json.loads(raw)
            if reply.get("id") == 1:
                if "error" in reply:
                    raise OSError(f"{method} failed")
                result = reply.get("result")
                return result if isinstance(result, dict) else {}
    raise OSError("the browser closed")
