"""Client for the sandboxed browser container behind the ``browser`` tool.

The container (``pebble/deploy/browser``) holds one Chromium session per chat.
Looking around is separate from acting: ``click``, ``fill``, ``select`` and
``press`` change things on someone's behalf, so they carry the page and element
that were shown for approval and the container refuses if either changed.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import unquote, unquote_plus, urlsplit

import httpx

from pebble.core.config import get_browser_headers, get_browser_url

VIEW_ACTIONS = ("open", "look", "read", "scroll", "back", "close")
ACT_ACTIONS = ("click", "fill", "select", "press")
ACTIONS = VIEW_ACTIONS + ACT_ACTIONS

_ELEMENTS_CHARS = 8_000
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


class BrowserClient:
    def __init__(self, base_url: str, session: str, timeout: float = 90) -> None:
        self._url = f"{base_url.rstrip('/')}/v1/{session}"
        self._timeout = timeout

    def call(self, action: str, **body: Any) -> dict[str, Any]:
        try:
            resp = httpx.post(
                f"{self._url}/{action}",
                json=body,
                headers=get_browser_headers(),
                timeout=self._timeout,
            )
            data = resp.json()
        except (httpx.HTTPError, ValueError) as e:
            raise BrowserUnavailableError(
                f"the browser is not reachable ({type(e).__name__})"
            ) from e
        if not isinstance(data, dict):
            raise BrowserUnavailableError("the browser gave no answer")
        if resp.status_code != 200:
            raise BrowserUnavailableError(
                str(data.get("error") or f"HTTP {resp.status_code}"), resp.status_code
            )
        return data

    def personal(self) -> bool:
        """Whether the open page may know who is using it: somebody typed there.

        When that cannot be told, it may.
        """
        try:
            return self.call("state").get("personal") is not False
        except BrowserUnavailableError as e:
            return e.status != 409  # 409: no page is open yet


_DATA = re.compile(
    r"[A-Za-z0-9+=]{30}"  # one long run of characters
    r"|(?=[A-Za-z+=]*\d)[A-Za-z0-9+=]{20}"  # or a shorter one with digits, like a key
    r"|[^\s/@=&?]+@[^\s/@]+\.\w"  # a mail address
    r"|[\x00-\x1f\x7f]|%[0-9A-Fa-f]{2}"  # control characters, or encoded twice
)
# Phone and card numbers.  In a path only in their usual form, since the names of
# papers, books and posts are full of digits.
_NUMBER = re.compile(r"\d[\d .-]{10,}\d")
_NUMBER_IN_PATH = re.compile(
    r"\+\d[\d .-]{8,}\d|(?<![\w.-])0\d{1,3}[ -]\d{3,4}[ -]\d{4}(?!\d)"
    r"|\d{4}[ -]\d{4}[ -]\d{4}[ -]\d{3,4}(?!\d)|(?<![A-Za-z\d])\d{15,16}(?!\d)"
)
_COMMIT = re.compile(r"(?<=/)[0-9a-f]{40}(?=/|$)")
_CODE_HOSTS = ("github.com", "raw.githubusercontent.com", "gitlab.com")


def carries_data(url: str) -> bool:
    """Whether *url* is long or odd enough to carry something out of the chat.

    A floor, not a promise: a few plain words fit into any address.
    """
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
    except ValueError:
        return True
    path = unquote(parts.path)
    rest = unquote_plus(f"{parts.query} {parts.fragment}")
    if host in _CODE_HOSTS:
        path = _COMMIT.sub("", path)
    return bool(
        "@" in parts.netloc
        or len(url) > 300
        or len(parts.query) + len(parts.fragment) > 100
        or len(host) > 80
        or any(len(label) > 30 for label in host.split("."))
        or any(_DATA.search(part) for part in (host, path, rest))
        or _NUMBER_IN_PATH.search(path)
        or _NUMBER.search(rest)
    )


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


def describe_element(ref: str, element: dict[str, str]) -> str:
    """``link "Sign in" (e12)`` — what a person approves instead of a bare ref."""
    name = element.get("name") or "(no label)"
    return f'{element.get("role") or "element"} "{name[:80]}" ({ref})'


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
        f"{_clip(elements, _ELEMENTS_CHARS, 'use find to filter') or '(none)'}"
    )


def filter_elements(page: dict[str, Any], find: str) -> dict[str, Any]:
    """Keep only element lines that contain *find*."""
    needle = find.casefold()
    lines = str(page.get("elements") or "").splitlines()
    kept = [ln for ln in lines if needle in ln.casefold()]
    return {**page, "elements": "\n".join(kept) or f"(nothing matches {find!r})"}
