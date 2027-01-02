"""Starlette web-request helpers shared across HTTP servers."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs

from starlette.datastructures import MutableHeaders
from starlette.staticfiles import StaticFiles

from pebble.core.log import get_logger
from pebble.core.workstream import WorkstreamKind

log = get_logger(__name__)

if TYPE_CHECKING:
    from starlette.middleware import Middleware
    from starlette.requests import HTTPConnection, Request
    from starlette.responses import JSONResponse, Response
    from starlette.types import ASGIApp, Message, Receive, Scope, Send


class FrameProtectionMiddleware:
    """Keep other sites from showing our pages in a frame (clickjacking).

    A page that brings its own policy is left as it is.  Browsers ignore
    ``X-Frame-Options`` once there is a ``frame-ancestors``, so adding ours next
    to a ``DENY`` would loosen it.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def protected(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                if (
                    headers.get("content-type", "").lower().startswith("text/html")
                    and "content-security-policy" not in headers
                    and "x-frame-options" not in headers
                ):
                    headers["Content-Security-Policy"] = "frame-ancestors 'self'"
                    headers["X-Frame-Options"] = "SAMEORIGIN"
            await send(message)

        await self.app(scope, receive, protected if scope["type"] == "http" else send)


class UIFiles(StaticFiles):
    """The web UI's files: kept by the browser if versioned, else revalidated.

    Without ``Cache-Control`` a browser guesses how long a file stays fresh, per
    file.  After an upgrade it then mixes old and new modules, and one missing
    export stops the whole UI from starting.  Unchanged files cost a 304.

    A URL whose ``?v=`` names exactly this content (:func:`version_html`) can
    never mean anything else, so it needs no request at all.  Any other
    ``?v=`` is revalidated: during an upgrade the page may be newer or older
    than this server's files.
    """

    def file_response(
        self,
        full_path: str | os.PathLike[str],
        stat_result: os.stat_result,
        scope: Any,
        status_code: int = 200,
    ) -> Response:
        response = super().file_response(full_path, stat_result, scope, status_code)
        asked = parse_qs(scope.get("query_string", b"").decode("latin-1")).get("v")
        versioned = asked == [asset_stamp(Path(full_path), stat_result)]
        response.headers["Cache-Control"] = (
            "public, max-age=31536000, immutable" if versioned else "no-cache"
        )
        return response


def asset_stamp(path: Path, stat: os.stat_result) -> str:
    """``?v=`` of a UI file: the release plus a digest of what is in the file."""
    from pebble import __version__

    return f"{__version__}-{_digest(path, stat.st_mtime_ns, stat.st_size)}"


@lru_cache(maxsize=512)
def _digest(path: Path, _mtime_ns: int, _size: int) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


def byte_range(header: str, size: int) -> tuple[int, int] | None:
    """The ``(start, stop)`` one ``Range`` header asks for, or ``None``.

    ``None`` means "send everything", which HTTP allows for any range, so a
    malformed, multiple or unsatisfiable one gets that.
    """
    match = re.fullmatch(r"bytes=([0-9]{0,15})-([0-9]{0,15})", header.strip())
    if not match or not any(match.groups()):
        return None
    first, last = match.groups()
    if not first:
        start, stop = max(0, size - int(last)), size
    else:
        start, stop = int(first), min(size, int(last) + 1) if last else size
    return (start, stop) if start < stop else None


def latin1_safe_filename(name: str, *, fallback: str = "attachment") -> str:
    """A ``Content-Disposition`` ``filename`` value that is safe on the wire.

    The value is emitted as ``filename="<this>"``, and three independent
    hazards bite filenames derived from user uploads or fetched-page titles:

    * Starlette encodes header values as latin-1 and raises on anything
      outside it, so a CJK / em-dash name would 500 the serving route.
    * The HTTP server layer rejects control characters in a header value even
      when they are latin-1 encodable (h11 rejects NUL / CR / LF / FF / VT;
      httptools is stricter still), so a stray control byte 500s there.
    * ``"`` and ``\\`` are the quoted-string metacharacters — ``\\`` is the
      RFC 6266 quoted-pair escape — so either would break out of or corrupt
      the value (a trailing ``\\`` escapes the closing quote).

    Drop every non-printable character (covers CR / LF / TAB / NUL / DEL, the
    C0 / C1 control ranges, and zero-width / bidi format chars) and both
    quoted-string metacharacters, then fold any surviving non-ASCII codepoint
    to ``?``.  The result is pure printable ASCII with no ``"`` or ``\\`` —
    latin-1 clean, control-free, and safely quotable.  ``fallback`` is run
    through the same cleaning (so a caller can't reintroduce the crash via an
    unsafe fallback), backed by a safe constant if even that is empty — the
    return is always wire-safe and never ``filename=""``.
    """

    def _clean(s: str) -> str:
        kept = "".join(c for c in s if c.isprintable() and c not in '"\\')
        return kept.encode("ascii", errors="replace").decode("ascii")

    return _clean(name) or _clean(fallback) or "download"


def skill_summary_rows(storage: Any) -> list[dict[str, Any]]:
    """Build the public picker payload for ``/v1/api/skills``.

    Shared between ``turnstone/server.py`` (standalone node) and
    ``turnstone/console/server.py`` (console-managed cluster), both of
    which expose ``/v1/api/skills`` to user-facing UI.  Bodies were
    character-identical before #571 added the ``hidden_from_menu``
    filter — extraction here keeps the two surfaces from drifting on
    every future spec-uplift field (#572's ``argument_hint`` for
    autocomplete is the next likely caller).

    Filters:
    * ``enabled=False`` rows are dropped.
    * ``hidden_from_menu=True`` rows are dropped (SKILL.md spec
      ``user-invocable: false`` — model still sees the skill via the
      ``skills`` tool, but the user picker hides it).

    Filtering happens in Python rather than SQL to match the
    pre-existing ``enabled`` pattern; pushing to SQL would be a
    separate change to ``list_prompt_templates``.
    """
    rows = storage.list_prompt_templates()
    skills: list[dict[str, Any]] = []
    for r in rows:
        if not r.get("enabled", True):
            continue
        if r.get("hidden_from_menu"):
            continue
        tags: list[str] = []
        with contextlib.suppress(ValueError, TypeError):
            tags = json.loads(r.get("tags", "[]"))
        skills.append(
            {
                "name": r["name"],
                "category": r.get("category", ""),
                "description": r.get("description", ""),
                "tags": tags,
                "is_default": r.get("is_default", False),
                "activation": r.get("activation", "named"),
                "origin": r.get("origin", "manual"),
                "author": r.get("author", ""),
                "version": r.get("version", "1.0.0"),
            }
        )
    return skills


async def read_json_or_400(request: Request) -> dict[str, Any] | JSONResponse:
    """Parse a JSON request body, returning a 400 response on failure.

    Callers should check ``isinstance(result, JSONResponse)`` and return
    it early when the parse fails::

        body = await read_json_or_400(request)
        if isinstance(body, JSONResponse):
            return body
    """
    from starlette.responses import JSONResponse as _JSONResponse

    try:
        body: dict[str, Any] = await request.json()
        return body
    except (ValueError, json.JSONDecodeError):
        return _JSONResponse({"error": "Invalid JSON body"}, status_code=400)
    except Exception:
        import structlog

        structlog.get_logger(__name__).warning("read_json_or_400.unexpected", exc_info=True)
        return _JSONResponse({"error": "Failed to read request body"}, status_code=500)


async def read_multipart_create_or_400(
    request: Request,
    *,
    meta_field: str = "meta",
    file_field: str = "file",
    max_files: int = 10,
    max_per_file_bytes: int | None = None,
    max_total_bytes: int | None = None,
) -> tuple[dict[str, Any], list[tuple[str, str, bytes]]] | JSONResponse:
    """Parse a multipart create-with-attachments body.

    Expects one ``meta`` field (JSON-encoded object with create metadata)
    and zero-or-more ``file`` parts (standard UploadFile objects).  Returns
    ``(meta_dict, [(filename, content_type, bytes), ...])`` on success or a
    ``JSONResponse`` (400/413) on failure.

    Enforces a cheap ``Content-Length`` pre-check against *max_total_bytes*
    when the header is sensible, and (when ``max_per_file_bytes`` is set) a
    generic per-file cap as a defense-in-depth gate.  The caller still
    classifies each file and applies any kind-specific cap on top.
    """
    from starlette.datastructures import UploadFile
    from starlette.responses import JSONResponse as _JSONResponse

    if max_total_bytes is not None:
        cl_raw = request.headers.get("content-length")
        if cl_raw:
            try:
                cl = int(cl_raw)
            except ValueError:
                cl = -1
            if cl > int(max_total_bytes * 1.1):
                return _JSONResponse(
                    {
                        "error": (
                            f"Request body too large ({cl:,} bytes by Content-Length); "
                            f"cap is {max_total_bytes:,} bytes."
                        ),
                        "code": "too_large",
                    },
                    status_code=413,
                )

    try:
        form = await request.form()
    except Exception:
        import structlog

        structlog.get_logger(__name__).warning(
            "read_multipart_create_or_400.parse_failed", exc_info=True
        )
        return _JSONResponse({"error": "Invalid multipart body"}, status_code=400)

    meta_raw = form.get(meta_field)
    if not isinstance(meta_raw, str):
        return _JSONResponse({"error": f"Missing '{meta_field}' JSON field"}, status_code=400)
    try:
        meta: dict[str, Any] = json.loads(meta_raw)
    except (ValueError, json.JSONDecodeError):
        return _JSONResponse({"error": f"'{meta_field}' field must be valid JSON"}, status_code=400)
    if not isinstance(meta, dict):
        return _JSONResponse({"error": f"'{meta_field}' must be a JSON object"}, status_code=400)

    uploads = [v for v in form.getlist(file_field) if isinstance(v, UploadFile)]
    if len(uploads) > max_files:
        return _JSONResponse(
            {
                "error": (f"Too many files ({len(uploads)}); max {max_files} per request"),
                "code": "too_many",
            },
            status_code=400,
        )

    files: list[tuple[str, str, bytes]] = []
    running_total = 0
    try:
        for upload in uploads:
            filename = upload.filename or ""
            content_type = upload.content_type or "application/octet-stream"
            try:
                data = await upload.read()
            except Exception:
                return _JSONResponse({"error": "Failed to read upload"}, status_code=400)
            if max_per_file_bytes is not None and len(data) > max_per_file_bytes:
                return _JSONResponse(
                    {
                        "error": (
                            f"File too large ({len(data):,} bytes); "
                            f"cap is {max_per_file_bytes:,} bytes."
                        ),
                        "code": "too_large",
                    },
                    status_code=413,
                )
            running_total += len(data)
            if max_total_bytes is not None and running_total > max_total_bytes:
                return _JSONResponse(
                    {
                        "error": (
                            f"Request body too large ({running_total:,} bytes total); "
                            f"cap is {max_total_bytes:,} bytes."
                        ),
                        "code": "too_large",
                    },
                    status_code=413,
                )
            files.append((filename, content_type, data))
    finally:
        for upload in uploads:
            await upload.close()

    return meta, files


async def read_multipart_file_or_400(
    request: Request,
    field: str = "file",
    max_bytes: int | None = None,
) -> tuple[str, str, bytes] | JSONResponse:
    """Parse a single multipart-upload file field.

    Returns ``(filename, content_type, bytes)`` on success or a
    ``JSONResponse`` (400/413) on failure.  When ``max_bytes`` is set
    and a sensible ``Content-Length`` header arrives, a 413 is returned
    before the body is parsed (cheap gate against grossly oversized
    uploads).  Otherwise the body is fully buffered (Starlette spools
    large uploads to disk beyond ~1 MiB) and re-checked against
    ``max_bytes`` post-read.
    """
    from starlette.datastructures import UploadFile
    from starlette.responses import JSONResponse as _JSONResponse

    # Cheap pre-read gate: if Content-Length grossly exceeds max_bytes,
    # reject without parsing the body.  A 10% slack absorbs multipart
    # framing overhead.  Missing / malformed Content-Length falls through
    # to the post-read check.
    if max_bytes is not None:
        cl_raw = request.headers.get("content-length")
        if cl_raw:
            try:
                cl = int(cl_raw)
            except ValueError:
                cl = -1
            if cl > int(max_bytes * 1.1):
                return _JSONResponse(
                    {
                        "error": (
                            f"File too large ({cl:,} bytes by Content-Length); "
                            f"cap is {max_bytes:,} bytes."
                        ),
                        "code": "too_large",
                    },
                    status_code=413,
                )

    try:
        form = await request.form()
    except Exception:
        import structlog

        structlog.get_logger(__name__).warning(
            "read_multipart_file_or_400.parse_failed", exc_info=True
        )
        return _JSONResponse({"error": "Invalid multipart body"}, status_code=400)

    upload = form.get(field)
    if not isinstance(upload, UploadFile):
        return _JSONResponse({"error": f"Missing '{field}' file field"}, status_code=400)

    filename = upload.filename or ""
    content_type = upload.content_type or "application/octet-stream"
    try:
        data = await upload.read()
    except Exception:
        return _JSONResponse({"error": "Failed to read upload"}, status_code=400)
    finally:
        await upload.close()

    if max_bytes is not None and len(data) > max_bytes:
        return _JSONResponse(
            {
                "error": (f"File too large ({len(data):,} bytes); cap is {max_bytes:,} bytes."),
                "code": "too_large",
            },
            status_code=413,
        )

    return filename, content_type, data


def require_storage_or_503(
    request: Request,
) -> tuple[Any, JSONResponse | None]:
    """Return ``(storage, None)`` or ``(None, JSONResponse(503))``.

    Usage::

        storage, err = require_storage_or_503(request)
        if err:
            return err
    """
    from starlette.responses import JSONResponse as _JSONResponse

    storage = getattr(request.app.state, "auth_storage", None)
    if storage is None:
        return None, _JSONResponse({"error": "Storage not available"}, status_code=503)
    return storage, None


def auth_user_id(request: Request) -> str:
    """Return the authenticated user's id (empty string when absent).

    Reads ``request.state.auth_result.user_id`` set by
    :class:`AuthMiddleware`. Both node and console processes carry the
    same ``AuthResult`` shape, so this helper is kind-agnostic — useful
    for handlers lifted into :mod:`pebble.core.session_routes`.
    """
    auth = getattr(getattr(request, "state", None), "auth_result", None)
    return str(getattr(auth, "user_id", "") or "")


def person_id(request: Request) -> str:
    """The user's id when they are at it themselves, else ``""``.

    A coordinator session and pebble's own services act under a user's id too.
    What only that person may do has to tell them apart.
    """
    auth = getattr(getattr(request, "state", None), "auth_result", None)
    if getattr(auth, "token_source", "") == "coordinator":
        return ""
    if "service" in (getattr(auth, "scopes", None) or ()):
        return ""
    return auth_user_id(request)


def is_service(request: Request) -> bool:
    """Whether pebble's own machinery asks, such as the Discord and Slack bots."""
    auth = getattr(getattr(request, "state", None), "auth_result", None)
    return "service" in (getattr(auth, "scopes", None) or ())


def writes_for(request: Request, body: Any) -> str | None:
    """Whom a service passes a message on for: ``""`` if it does not say.

    None if it is no service: then the person is whoever asks.  The bots name only an
    account that its author linked themselves, never that of a whole server.
    """
    if not is_service(request):
        return None
    writer = body.get("writer") if isinstance(body, dict) else None
    return writer.strip() if isinstance(writer, str) else ""


def signed_in_person(request: Request) -> str:
    """The user's id when they signed in as themselves, else ``""``.

    Stricter than :func:`person_id`: an API token carries its owner's id too,
    but whoever holds it may be a script.
    """
    auth = getattr(getattr(request, "state", None), "auth_result", None)
    if getattr(auth, "token_source", "") not in ("password", "oidc"):
        return ""
    return person_id(request)


def owns_workstream(request: HTTPConnection, ws_id: str, mgr: Any) -> bool:
    """Whether the caller is the chat's recorded owner, in person.

    Nobody owns an unowned one.  Taking over needs what approving a tool does.
    """
    return request.state.auth_result.has_scope("approve") and is_owner(request, ws_id, mgr)


def is_owner(request: HTTPConnection, ws_id: str, mgr: Any) -> bool:
    """The same without a word on what they may do there."""
    from pebble.core.memory import get_workstream_row

    live = mgr.get(ws_id)
    owner = live.user_id if live else (get_workstream_row(ws_id) or {}).get("user_id")
    return bool(owner) and owner == person_id(request)  # type: ignore[arg-type]


def may_delete_chat(request: Request, ws_id: str) -> bool:
    """Whether the caller may delete a chat for good: its owner, also through a
    coordinator of theirs, or an administrator.  Raises if the database does not answer."""
    from pebble.core.auth import require_permission
    from pebble.core.storage import get_storage

    if require_permission(request, "admin.users") is None:
        return True
    owner = (get_storage().get_workstream(ws_id) or {}).get("user_id")
    return bool(owner) and owner == auth_user_id(request)


# A connection that stays open asks this often whether the person may still read the chat.
RECHECK_SECONDS = 60.0
ASK_AGAIN_SECONDS = 5.0  # so that one failed look at the database ends nothing


def may_still_read(request: Request, ws_id: str, mgr: Any) -> bool | None:
    """The project check of ``resolve_workstream_owner``; None if the database does not
    answer."""
    from pebble.core.auth import WorkstreamProjectVisibility
    from pebble.core.storage import get_storage

    storage = getattr(request.app.state, "auth_storage", None) or get_storage()
    visibility = WorkstreamProjectVisibility.for_request(request, storage=storage)
    ws = mgr.get(ws_id)
    if ws is not None:
        return visibility.pane_visibility(ws)
    row = storage.get_workstream(ws_id)
    if row is None:
        return False
    return visibility.ws_visibility(row.get("project_id"), ws_owner=row.get("user_id") or "")


async def until_no_access(request: Request, ws_id: str, mgr: Any) -> bool | None:
    """Return once the person may not read the chat any more (False), or once it could not
    be found out twice in a row (None)."""

    async def ask() -> bool | None:
        try:
            return await asyncio.to_thread(may_still_read, request, ws_id, mgr)
        except Exception:
            log.warning("access.recheck_failed ws=%s", ws_id[:8], exc_info=True)
            return None

    while True:
        await asyncio.sleep(RECHECK_SECONDS)
        answer = await ask()
        if answer is None:
            await asyncio.sleep(ASK_AGAIN_SECONDS)
            answer = await ask()
        if answer is not True:
            return answer


def not_now() -> JSONResponse:
    from starlette.responses import JSONResponse as _JSONResponse

    return _JSONResponse(
        {"error": "The database does not answer. Try again in a moment."}, status_code=503
    )


def resolve_workstream_owner(
    request: Request,
    ws_id: str,
    *,
    mgr: Any | None = None,
    not_found_label: str = "Workstream not found",
) -> tuple[str, JSONResponse | None]:
    """Resolve ``ws_id`` to its owner; 404 when the row doesn't exist.

    Turnstone is a trusted-team tool: scope-level auth (e.g.
    ``admin.coordinator``) is the primary gate and row-level OWNERSHIP
    is still not enforced here. The one row-level check this performs
    is PROJECT tenancy: a workstream attached to a *private* project is
    only reachable by the project's owner/members, the workstream's own
    creator, and service-scope callers — everyone else, admins included,
    gets a 403 (see
    :class:`pebble.core.auth.WorkstreamProjectVisibility`). Returns
    ``(owner_user_id, None)`` on success — the persisted owner id,
    which attachments should be filed under so existing storage shape
    is preserved. Falls back to the caller's own uid when the row has
    no recorded owner.

    When ``mgr`` is provided and the workstream is live in memory,
    trust its cached ``user_id`` / ``project_id`` instead of
    round-tripping storage for the ROW — but note the project gate
    itself may still hit storage (one memoized ``get_project`` +
    membership lookup when the row names a project). Project-less
    workstreams keep the zero-storage fast path.

    A storage failure, for the row or for the project gate, lets nobody
    in, but it is no refusal: the answer is a 503, so that a client comes
    back. It takes a 403 or 404 for final.

    ``not_found_label`` is the message body the 404 carries — the
    interactive surface uses "Workstream not found"; coord uses
    "coordinator not found" so error strings stay readable per kind.
    """
    from starlette.responses import JSONResponse as _JSONResponse

    from pebble.core.auth import WorkstreamProjectVisibility

    caller = auth_user_id(request)
    visibility = WorkstreamProjectVisibility.for_request(request)
    ws_mem = mgr.get(ws_id) if mgr is not None else None
    if ws_mem is not None:
        owner = ws_mem.user_id or ""
        visible = visibility.pane_visibility(ws_mem)
    else:
        # Not in memory — storage resolves persisted-but-not-loaded rows.
        from pebble.core.storage import get_storage

        try:
            row = get_storage().get_workstream(ws_id)
        except Exception:
            log.warning("access.lookup_failed ws=%s", ws_id[:8], exc_info=True)
            return "", not_now()
        if row is None:
            return "", _JSONResponse({"error": not_found_label}, status_code=404)
        owner = row.get("user_id") or ""
        visible = visibility.ws_visibility(row.get("project_id"), ws_owner=owner)

    if visible is None:
        return "", not_now()
    if not visible:
        return "", _JSONResponse(
            {"error": "Forbidden: workstream belongs to a private project"},
            status_code=403,
        )

    return owner or caller, None


def readable_workstream(
    request: Request,
    name: str,
    *,
    person: str = "",
    kind: WorkstreamKind | str = WorkstreamKind.INTERACTIVE,
) -> dict[str, Any] | None:
    """The row of the chat that *name* (id, start of an id, or alias) means, to copy, go on
    with or delete.  Go by this row and do not read it again: a second look may fail.

    None if there is none, and just the same if the caller could not open it: both must
    look alike.  *person* is who a service asks for, if it is not the caller.
    """
    from pebble.core.auth import WorkstreamProjectVisibility
    from pebble.core.memory import get_workstream_row, resolve_workstream

    ws_id = resolve_workstream(name)
    row = get_workstream_row(ws_id) if ws_id else None
    if not ws_id or row is None or row.get("state") == "deleted" or row.get("kind") != kind:
        return None
    if person and person != auth_user_id(request):
        visibility = WorkstreamProjectVisibility(person)
    else:
        visibility = WorkstreamProjectVisibility.for_request(request)
    owner = row.get("user_id") or ""
    return row if visibility.ws_visible(row.get("project_id"), ws_owner=owner) else None


def readable_workstreams(
    request: Request,
    *,
    limit: int,
    kind: WorkstreamKind | str | None,
    state: str | None = None,
) -> list[Any]:
    """The *limit* latest chats with messages that the caller may read.

    Rows as from ``list_workstreams_with_history``.  The filter runs after the query, so
    this reads on, page by page, until there are enough; 1000 rows at most.
    """
    from pebble.core.auth import WorkstreamProjectVisibility
    from pebble.core.memory import list_workstreams_with_history

    visibility = WorkstreamProjectVisibility.for_request(request)
    visible: list[Any] = []
    page, most = 50, 1000
    for offset in range(0, most, page):
        batch = list_workstreams_with_history(
            limit=page, kind=kind, user_id=None, state=state, offset=offset
        )
        visible += [r for r in batch if visibility.ws_visible(r[15], ws_owner=r[16] or "")]
        if len(visible) >= limit or len(batch) < page:
            return visible[:limit]
    log.info("ws.saved.visibility_scan_capped kind=%s visible=%d", kind, len(visible))
    return visible


def parse_cors_origins() -> list[str] | None:
    """Parse ``PEBBLE_CORS_ORIGINS`` env var into a list of origin strings.

    Returns ``None`` when the variable is unset or empty (meaning: no CORS
    middleware, same-origin only).
    """
    cors_env = os.environ.get("PEBBLE_CORS_ORIGINS", "").strip()
    if not cors_env:
        return None
    return [o.strip() for o in cors_env.split(",") if o.strip()]


def cors_middleware(origins: list[str]) -> Middleware:
    """Build a Starlette ``CORSMiddleware`` entry for the given *origins*."""
    from starlette.middleware import Middleware as _Middleware
    from starlette.middleware.cors import CORSMiddleware

    return _Middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization"],
    )


# ---------------------------------------------------------------------------
# Static asset cache-busting
# ---------------------------------------------------------------------------

# Matches src="/static/..." and href="/shared/..." (and vice-versa) but skips
# vendored libraries whose directory names already contain a version number
# (e.g. katex-0.16.44/, hljs-11.11.1/) and URLs that already have a query
# string (prevents double-append if called twice).
_ASSET_RE = re.compile(
    r'(?P<attr>(?:src|href)=")'
    r"(?P<path>/(?:static|shared)/)"
    r"(?!(?:katex|hljs|hls|mermaid)-\d)"
    r'(?P<file>[^"?]+)"'
)


def version_html(
    html: str,
    *,
    static_dir: Path | None = None,
    shared_dir: Path | None = None,
) -> str:
    """Inject a cache-busting ``?v=`` into ``/static/`` and ``/shared/`` URLs.

    The stamp is the release version plus a short digest of the asset's own
    content, so editing a file changes its URL.  Versioning on the release alone
    is not enough: within a release — every development rebuild, and any patch
    that ships an asset fix without bumping the version — the URL stays
    identical and a browser keeps serving the copy it already has.  That is a
    silent failure: the deploy succeeds, the server has the new file, and the
    user still sees the old one.

    When the directories are not supplied, or a file cannot be stat'd, this
    falls back to the bare release version — the previous behaviour, which is
    correct-if-coarse rather than wrong.

    Vendored libraries with version-bearing directory names are skipped, as are
    URLs that already carry a query string.  Called once at startup.
    """
    from pebble import __version__

    roots = {"/static/": static_dir, "/shared/": shared_dir}

    def _repl(m: re.Match[str]) -> str:
        path, file = m.group("path"), m.group("file")
        stamp = __version__
        root = roots.get(path)
        if root is not None:
            with contextlib.suppress(OSError):
                stamp = asset_stamp(root / file, (root / file).stat())
        return f'{m.group("attr")}{path}{file}?v={stamp}"'

    return _ASSET_RE.sub(_repl, html)
