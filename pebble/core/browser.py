"""Client for the sandboxed browser container behind the ``browser`` tool.

The container (``pebble/deploy/browser``) holds one Chromium session per chat.
Looking around is separate from acting: ``click``, ``fill``, ``select`` and
``press`` change things on someone's behalf, so they carry the page and element
that were shown for approval and the container refuses if either changed.
"""

from __future__ import annotations

import base64
import re
from typing import Any
from urllib.parse import unquote, unquote_plus, urlsplit

import httpx

from pebble.core import secret_cipher
from pebble.core.config import get_browser_headers, get_browser_url

VIEW_ACTIONS = ("open", "look", "read", "scroll", "back", "close")
ACT_ACTIONS = ("click", "fill", "select", "press")
ACTIONS = VIEW_ACTIONS + ACT_ACTIONS

_ELEMENTS_CHARS = 8_000  # without the addresses of links
_ELEMENTS_CHARS_IN_ALL = 16_000
_TEXT_CHARS = 6_000
_READ_CHARS = 30_000


def browser_url(config_store: Any) -> str:
    """Address of the browser container, or "" when there is none."""
    if config_store is not None and "tools.browser_url" in config_store.stored_keys():
        return str(config_store.get("tools.browser_url") or "").strip()
    return get_browser_url()


class BrowserUnavailableError(Exception):
    """The browser refused or could not be reached; the message is for the model."""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


def _post(url: str, body: dict[str, Any], timeout: float) -> dict[str, Any]:
    try:
        resp = httpx.post(url, json=body, headers=get_browser_headers(), timeout=timeout)
        data = resp.json()
    except (httpx.HTTPError, ValueError) as e:
        raise BrowserUnavailableError(f"the browser is not reachable ({type(e).__name__})") from e
    if not isinstance(data, dict):
        raise BrowserUnavailableError("the browser gave no answer")
    if resp.status_code != 200:
        raise BrowserUnavailableError(
            str(data.get("error") or f"HTTP {resp.status_code}"), resp.status_code
        )
    return data


def logins_of(user_id: str) -> dict[str, str] | None:
    """What opens a user's saved logins in the container; None without a secret key.

    Both parts come from pebble's secret key, so no other service can name or
    read somebody's logins.
    """
    profile = secret_cipher.derive(f"browser-logins:profile:{user_id}") if user_id else None
    key = secret_cipher.derive(f"browser-logins:key:{user_id}")
    if profile is None or key is None:
        return None
    return {"profile": profile.hex(), "key": base64.urlsafe_b64encode(key).decode()}


def call_logins(base_url: str, logins: dict[str, str], action: str, site: str) -> dict[str, Any]:
    """``status``, ``on``, ``off`` or ``forget`` (one site): the user's saved logins."""
    return _post(f"{base_url.rstrip('/')}/logins/{action}", {**logins, "site": site}, 20)


class BrowserClient:
    """One chat's browser.  *logins* (``logins_of``) only when it is the owner's alone."""

    def __init__(
        self,
        base_url: str,
        session: str,
        timeout: float = 90,
        logins: dict[str, str] | None = None,
    ) -> None:
        self._base = base_url
        self._url = f"{base_url.rstrip('/')}/v1/{session}"
        self._timeout = timeout
        self._logins = {"logins": logins} if logins else {}

    def call(self, action: str, **body: Any) -> dict[str, Any]:
        return _post(f"{self._url}/{action}", {**body, **self._logins}, self._timeout)

    def signed_in(self) -> bool:
        """Whether this browser has saved logins, also before its first page.

        When that cannot be told, it has.
        """
        if not self._logins:
            return False
        try:
            saved = call_logins(self._base, self._logins["logins"], "status", "")
        except BrowserUnavailableError:
            return True
        return bool(saved.get("on") and saved.get("sites"))

    def personal(self) -> bool:
        """Whether the open page may know who is using it: somebody typed there.

        When that cannot be told, it may.
        """
        try:
            return self.call("state").get("personal") is not False
        except BrowserUnavailableError as e:
            return e.status != 409  # 409: no page is open yet


_DATA = re.compile(
    r"(?=[A-Za-z+=]*\d)[A-Za-z0-9+=]{20}"  # a long run with digits, like a key
    r"|[^\s/@=&?]+@[^\s/@]+\.\w"  # a mail address
    r"|[\x00-\x1f\x7f]|%[0-9A-Fa-f]{2}"  # control characters, or encoded twice
)
# A long run without digits.  Paths have words like that, such as names of classes.
_RUN = re.compile(r"[A-Za-z+=]{30}")
_RUN_IN_PATH = re.compile(r"[A-Za-z]{61}|(?=[A-Za-z]*[+=])[A-Za-z+=]{30}")
# Phone and card numbers.  In a path only in their usual form, since the names of
# papers, books and posts are full of digits.
_NUMBER = re.compile(r"\d[\d .-]{10,}\d")
_NUMBER_IN_PATH = re.compile(
    r"\+\d[\d .-]{8,}\d|(?<![\w.-])0\d{1,3}[ -]\d{3,4}[ -]\d{4}(?!\d)"
    r"|\d{4}[ -]\d{4}[ -]\d{4}[ -]\d{3,4}(?!\d)|(?<![A-Za-z\d])\d{15,16}(?!\d)"
)

# Ids that belong into the addresses of large sites, which show nobody who asked
# for what.  Each only in its usual place.
_COMMIT = r"(?<=/)[0-9a-f]{40}(?=[/?#]|$)"
_IDS = {
    site: re.compile(ids)
    for sites, ids in (
        ("github.com raw.githubusercontent.com api.github.com gitlab.com", _COMMIT),
        (
            "gist.github.com gist.githubusercontent.com",
            rf"(?<=/)[0-9a-f]{{32}}(?=[/?#]|$)|{_COMMIT}",
        ),
        ("git.kernel.org", rf"(?<=[?&;]id=)[0-9a-f]{{40}}(?=[&;#]|$)|{_COMMIT}"),
        ("news.yahoo.co.jp", r"(?<=/articles/)[0-9a-f]{40}(?=[/?#]|$)"),
        ("semanticscholar.org api.semanticscholar.org", _COMMIT),
        ("files.pythonhosted.org", r"(?<=/packages/)[0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]{60}(?=/)"),
        (
            "youtube.com m.youtube.com music.youtube.com youtu.be",
            r"(?<=[?&]list=)[\w-]{10,50}(?=[&#]|$)",
        ),
        (
            "docs.google.com drive.google.com",
            r"(?:(?<=/d/)|(?<=/d/e/)|(?<=/folders/))[\w-]{25,100}(?=[/?#]|$)",
        ),
        ("notion.so notion.site", r"(?:(?<=[/-])|(?<=[?&]v=))[0-9a-f]{32}(?=[/?&#]|$)"),
    )
    for site in sites.split()
}


def _without_known_ids(url: str, host: str) -> str:
    site = host.removeprefix("www.")
    if site.endswith(".notion.site"):
        site = "notion.site"
    return _IDS[site].sub("", url) if site in _IDS else url


def carries_data(url: str) -> bool:
    """Whether *url* is long or odd enough to carry something out of the chat.

    A floor, not a promise: a few plain words fit into any address.
    """
    try:
        host = urlsplit(url).hostname or ""
        parts = urlsplit(_without_known_ids(url, host))
    except ValueError:
        return True
    path = unquote(parts.path)
    rest = unquote_plus(f"{parts.query} {parts.fragment}")
    return bool(
        "@" in parts.netloc
        or len(url) > 300
        or len(parts.query) + len(parts.fragment) > 100
        or len(host) > 80
        or any(len(label) > 30 for label in host.split("."))
        or any(_DATA.search(part) for part in (host, path, rest))
        or _RUN_IN_PATH.search(path)
        or _RUN.search(rest)
        or _NUMBER_IN_PATH.search(path)
        or _NUMBER.search(rest)
    )


# What looks like data in a search, but is not: react@18.2.0, and years or dates in a row.
_VERSION = re.compile(r"@v?\d+(?:\.\d+)+(?![\w.])")
_DATE = r"(?:19|20)\d\d(?:[-.]\d\d?){0,2}"
_DATES = re.compile(rf"{_DATE}(?:[ .-]+{_DATE})*")
_MAX_SEARCH = 300


def search_carries_data(query: str) -> bool:
    """Whether a web search is long or odd enough to carry something out of the chat.

    Looser than :func:`carries_data`: long names of classes and years are ordinary here.
    """
    if len(query) > _MAX_SEARCH:
        return True
    query = _VERSION.sub(" ", query)
    return bool(
        _DATA.search(query)
        or _RUN_IN_PATH.search(query)
        or any(not _DATES.fullmatch(found[0]) for found in _NUMBER.finditer(query))
    )


# Many small addresses carry as much as a long one.
MAX_PER_SITE = 10
# Large sites that show nobody who asked for what.
_LARGE = frozenset(
    [
        "wikipedia.org",
        "wikimedia.org",
        "github.com",
        "githubusercontent.com",
        "gitlab.com",
        "arxiv.org",
        "doi.org",
        "stackoverflow.com",
        "stackexchange.com",
        "python.org",
        "pypi.org",
        "pythonhosted.org",
        "mozilla.org",
        "kernel.org",
        "nih.gov",
        "nature.com",
        "semanticscholar.org",
        "youtube.com",
    ]
)


# "co.jp" and the like: one more label belongs to the ending.
_SECOND = frozenset(
    ("ac", "co", "com", "ed", "edu", "gob", "gouv", "gov", "go", "gr", "lg", "mil")
    + ("ne", "net", "nom", "or", "org", "sch")
)


class Opened:
    """The addresses a chat opened in one turn, by site."""

    def __init__(self) -> None:
        self._sites: dict[str, set[str]] = {}

    @staticmethod
    def _of(url: str) -> str:
        """The site with all of its subdomains: they can carry something too."""
        try:
            labels = (urlsplit(url).hostname or "").rstrip(".").split(".")
        except ValueError:
            return ""
        short = len(labels) > 2 and len(labels[-1]) == 2 and labels[-2] in _SECOND
        return ".".join(labels[-3 if short else -2 :])

    def often(self, url: str) -> bool:
        """Count *url*; whether these are many for one site that is not a large one."""
        site = self._of(url)
        if site in _LARGE:
            return False
        seen = self._sites.setdefault(site, set())
        seen.add(url)
        return len(seen) > MAX_PER_SITE

    def approved(self, url: str) -> None:
        """A person said yes to one more: count again from the start."""
        self._sites.pop(self._of(url), None)


def _site(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").removeprefix("www.")
    except ValueError:
        return ""


def redirected(asked: str, page: dict[str, Any]) -> str:
    """A line for the model when *asked* led to another site, else ""."""
    now = str(page.get("url") or "")
    if _site(now) == _site(asked):
        return ""
    return f"Note: this address led to another site, {now}\n\n"


def _clip(text: str, limit: int, hint: str) -> str:
    if len(text) <= limit:
        return text
    return f"{text[:limit]}\n... [{len(text) - limit} more characters; {hint}]"


_ADDRESS = re.compile(r"(ref=e\d+), url=\S*\](?=$|[ :])")


def _fit(elements: str) -> str:
    """As many elements as before links had addresses, and more where there is room.

    Whole lines only: half an address is another address.  First what stood there
    without addresses, then buttons and fields from further down, then addresses,
    then more links.
    """
    lines = elements.splitlines()
    if len(elements) <= _ELEMENTS_CHARS_IN_ALL:
        return elements
    bare = [_ADDRESS.sub(r"\1]", line) for line in lines]
    shown: dict[int, str] = {}
    room = _ELEMENTS_CHARS
    for i, line in enumerate(bare):
        room -= len(line) + 1
        if room < 0:
            break
        shown[i] = line
    first = len(shown)
    room = _ELEMENTS_CHARS_IN_ALL - sum(len(line) + 1 for line in shown.values())

    def add(i: int, line: str) -> None:
        nonlocal room
        more = len(line) + 1 - (len(shown[i]) + 1 if i in shown else 0)
        if more <= room:
            shown[i] = line
            room -= more

    rest = range(first, len(lines))
    for i in rest:
        if not re.match(r"\s*- link\b", lines[i]):
            add(i, bare[i])
    for i in range(first):
        add(i, lines[i])
    for i in rest:
        if i not in shown:
            add(i, lines[i])
    notes = []
    if len(shown) < len(lines):
        notes.append(f"{len(lines) - len(shown)} more lines")
    if any(line != lines[i] for i, line in shown.items()):
        notes.append("some links without their address")
    return "\n".join([*(shown[i] for i in sorted(shown)), f"... [{', '.join(notes)}; use find]"])


def describe_element(ref: str, element: dict[str, str]) -> str:
    """``link "Sign in" (e12)`` — what a person approves instead of a bare ref."""
    name = element.get("name") or "(no label)"
    short = name[:80] + ("…" if len(name) > 80 else "")
    return f'{element.get("role") or "element"} "{short}" ({ref})'


def format_page(page: dict[str, Any], action: str) -> str:
    """Page as the model sees it: where it is, the text, what can be used."""
    head = f"Page: {page.get('title') or '(no title)'}\nURL: {page.get('url', '')}"
    text = str(page.get("text") or "").strip()
    if action == "read":
        return f"{head}\n\n{_clip(text, _READ_CHARS, 'the page is longer') or '(no text)'}"
    elements = str(page.get("elements") or "").strip()
    return (
        f"{head}\n\nText:\n{_clip(text, _TEXT_CHARS, 'use action=read') or '(no text)'}"
        f"\n\nElements (use the ref, e.g. e12):\n"
        f"{_fit(elements) or '(none)'}"
    )


def filter_elements(page: dict[str, Any], find: str) -> dict[str, Any]:
    """Keep only element lines that contain *find*."""
    needle = find.casefold()
    lines = str(page.get("elements") or "").splitlines()
    kept = [ln for ln in lines if needle in ln.casefold()]
    return {**page, "elements": "\n".join(kept) or f"(nothing matches {find!r})"}
