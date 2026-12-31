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
MAX_OFFERED = 20
UNUSED_SECONDS = 180 * 24 * 3600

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
                self.profile, self._sent, self._key = profile, key, Fernet(key)
                self._path = DIR / f"{profile}.bin"
                self.sites: dict[str, int] = {}
                self.cookies: list[dict[str, Any]] = []
                self.on = False
                self._load()
                return
        raise ValueError("bad key")

    def _load(self) -> None:
        try:
            raw = self._path.read_bytes()
        except FileNotFoundError:
            return
        self.on = True
        try:
            data = json.loads(self._key.decrypt(raw))
        except (ValueError, InvalidToken):
            return  # the key changed: nobody can read it any more
        self.sites = {str(k): int(v) for k, v in data["sites"].items()}
        self.cookies = [c for c in data["cookies"] if isinstance(c, dict)]

    def fresh(self) -> Logins:
        """The same as the file says now: somebody may have forgotten a site since."""
        return Logins(self.profile, self._sent)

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
            parts = urlsplit(url)
            if parts.scheme in ("http", "https") and parts.hostname:
                return any(related(parts.hostname.lower(), site) for site in self.sites)
        # Such as an empty window, which belongs to the page that opened it.
        return bool(self.sites)

    def update(self, cookies: list[dict[str, Any]], used: set[str]) -> None:
        """Take over the browser's cookies.  *used*: hosts a person logged in on.

        Sites forgotten since stay forgotten, and nothing is written once this is
        switched off.
        """
        now = self.fresh()
        self.on, self.sites = now.on, now.sites
        if not self.on:
            self.cookies = []
            return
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

    def others(self, cookies: list[dict[str, Any]], visited: set[str]) -> list[str]:
        """Sites among *visited* that may be signed in too, but are not saved.

        By the look of it: a login is a cookie that scripts of the page cannot read.
        """
        locked = [c for c in cookies if c.get("httpOnly")]
        found = {site for host in visited if (site := site_of(host, locked))}
        new = [f for f in found if not any(_within(f, s) for s in self.sites)]
        return sorted(new)[:MAX_OFFERED]

    def _keep_listed(self, cookies: list[dict[str, Any]]) -> None:
        self.cookies = [c for c in cookies if any(_within(_domain(c), s) for s in self.sites)][
            :MAX_COOKIES
        ]

    def for_browser(self) -> list[dict[str, Any]]:
        """The cookies as Chromium wants them back."""
        out = []
        for c in self.cookies:
            cookie = {k: c[k] for k in _COOKIE_FIELDS if c.get(k) is not None}
            # Without it Chromium sends a cookie along with forms of other sites
            # for two minutes after it was set, so after each start.
            cookie.setdefault("sameSite", "Lax")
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


def forget_unused(in_use: set[str]) -> None:
    """Delete the files of people who had no browser with them for months.

    Also what is left of deleted users whose file could not be reached then.
    """
    for file in DIR.glob("*.*"):
        with suppress(OSError):
            if file.stem not in in_use and time.time() - file.stat().st_mtime > UNUSED_SECONDS:
                file.unlink()


def folder(pid: int) -> Path:
    """The profile folder of the browser that process *pid* started."""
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
                    return Path(arg.split("=", 1)[1])
    raise OSError("no browser")


def strays(
    open_now: set[str], suspects: set[int], proc: Path = Path("/proc")
) -> tuple[dict[int, Path | None], set[int]]:
    """Browsers without a session among *open_now*: process ids, with the folder.

    One that was still starting when its session was closed can outlive that.
    Whatever agent-browser starts for a session has its name in the environment.

    Second, the suspects for the next time: a Chromium of an open session that
    nothing drives.  A living one looks like that for a moment while it starts, so
    it counts only if it was among the *suspects* already.
    """
    found: dict[int, Path | None] = {}
    alone: set[int] = set()
    for p in proc.glob("[0-9]*"):
        with suppress(OSError, ValueError, IndexError):
            env = dict(v.partition("=")[::2] for v in _strings(p / "environ"))
            if env.get("AGENT_BROWSER_DAEMON") != "1":
                continue
            argv = _strings(p / "cmdline")
            of = [a.split("=", 1)[1] for a in argv if a.startswith("--user-data-dir=")]
            chromium = of and "crashpad" not in argv[0] and "--type=" not in " ".join(argv)
            parent = int((p / "stat").read_text().rsplit(")", 1)[1].split()[1])
            pid = int(p.name)
            if chromium and parent == 1:
                alone.add(pid)
            closed = env.get("AGENT_BROWSER_SESSION") not in open_now
            if closed or (pid in alone and pid in suspects):
                found[pid] = Path(of[0]) if chromium else None
    return found, alone


def _strings(file: Path) -> list[str]:
    return file.read_bytes().decode(errors="replace").split("\0")


def control(pid: int) -> str:
    """Chromium's own control address.  Another one after each start."""
    lines = (folder(pid) / "DevToolsActivePort").read_text().split()
    if len(lines) != 2:
        raise OSError("no browser")
    return f"ws://127.0.0.1:{int(lines[0])}{lines[1]}"


class RefusedError(OSError):
    """Chromium answered no."""


async def chromium(address: str, method: str, **params: Any) -> dict[str, Any]:
    """One command to Chromium itself; the agent's commands cannot do this."""
    async with connect(address, max_size=64 * 1024 * 1024, proxy=None) as ws:
        await ws.send(json.dumps({"id": 1, "method": method, "params": params}))
        async for raw in ws:
            reply = json.loads(raw)
            if reply.get("id") == 1:
                if "error" in reply:
                    raise RefusedError(f"{method} failed")
                result = reply.get("result")
                return result if isinstance(result, dict) else {}
    raise OSError("the browser closed")
