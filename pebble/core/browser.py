"""Client for the sandboxed browser container behind the ``browser`` tool.

The container (``pebble/deploy/browser``) holds one Chromium session per chat.
Looking around is separate from acting: ``click``, ``fill``, ``select`` and
``press`` change things on someone's behalf, so they carry the page and element
that were shown for approval and the container refuses if either changed.
"""

from __future__ import annotations

import base64
from typing import Any

import httpx

from pebble.core import secret_cipher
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


def _post(url: str, body: dict[str, Any], timeout: float) -> dict[str, Any]:
    try:
        resp = httpx.post(url, json=body, headers=get_browser_headers(), timeout=timeout)
        data = resp.json()
    except (httpx.HTTPError, ValueError) as e:
        raise BrowserUnavailableError(f"the browser is not reachable ({type(e).__name__})") from e
    if not isinstance(data, dict):
        raise BrowserUnavailableError("the browser gave no answer")
    if resp.status_code != 200:
        raise BrowserUnavailableError(str(data.get("error") or f"HTTP {resp.status_code}"))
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
