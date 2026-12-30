"""Voice settings: the engine for each language and the voice of each engine.

Everyone edits their own; operators also edit the defaults for everyone and
which engines a user may use.  Resolution is in ``core/speech.py``.
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any

from starlette.responses import JSONResponse, Response

from pebble.core import speech
from pebble.core.audio import AudioBackendError, AudioUnavailableError, synthesize
from pebble.core.storage import get_storage
from pebble.core.web_helpers import auth_user_id, read_json_or_400

if TYPE_CHECKING:
    from starlette.requests import Request

_SAMPLES = {
    "en": "Hi! This is how I sound. Shall we talk about your day?",
    "ja": "こんにちは。こんな声で話します。今日はどんな一日でしたか。",
    "fr": "Bonjour ! Voici ma voix. On parle de votre journée ?",
    "de": "Hallo! So klinge ich. Wollen wir über deinen Tag sprechen?",
    "es": "¡Hola! Así es como sueno. ¿Hablamos de tu día?",
    "it": "Ciao! Ecco la mia voce. Parliamo della tua giornata?",
    "pt": "Olá! É assim que eu falo. Vamos falar sobre o seu dia?",
    "nl": "Hallo! Zo klink ik. Zullen we het over je dag hebben?",
    "th": "สวัสดี นี่คือเสียงของฉัน วันนี้เป็นอย่างไรบ้าง",
    "zh": "你好，这就是我的声音。今天过得怎么样？",
    "ko": "안녕하세요. 제 목소리는 이렇습니다. 오늘 하루 어떠셨어요?",
}


def _error(message: str, status: int) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


async def get_settings(request: Request) -> JSONResponse:
    """GET /v1/api/voice/settings — the engines on offer, and the choices made."""
    from pebble.core.audio import resolve_role_alias
    from pebble.core.auth import require_permission

    user_id = auth_user_id(request)
    registry = getattr(request.app.state, "coord_registry", None)
    config = getattr(request.app.state, "config_store", None)
    storage = get_storage()

    def _read() -> dict[str, Any]:
        engines = speech.engines(registry, storage, user_id) if registry else []
        return {
            "engines": [
                {"alias": e.alias, "languages": e.languages, "voices": e.voices} for e in engines
            ],
            "default_engine": resolve_role_alias(config_store=config, registry=registry, role="tts")
            or "",
            "mine": speech.load_choices(storage, user_id) if user_id else speech.parse_choices({}),
            "everyone": speech.load_choices(storage, ""),
        }

    body = await asyncio.to_thread(_read)
    body["can_edit_everyone"] = require_permission(request, "admin.models") is None
    return JSONResponse(body)


async def _save(request: Request, user_id: str) -> JSONResponse:
    body = await read_json_or_400(request)
    if isinstance(body, JSONResponse):
        return body
    try:
        choices = speech.parse_choices(body)
    except ValueError as exc:
        return _error(str(exc), 400)
    await asyncio.to_thread(get_storage().set_voice_settings, user_id, json.dumps(choices))
    return JSONResponse(choices)


async def set_settings(request: Request) -> JSONResponse:
    """PUT /v1/api/voice/settings — the caller's own choices."""
    user_id = auth_user_id(request)
    if not user_id:
        return _error("Voice settings need a user account", 403)
    return await _save(request, user_id)


async def set_everyone(request: Request) -> JSONResponse:
    """PUT /v1/api/admin/voice/settings — the defaults for everyone."""
    from pebble.core.auth import require_permission

    err = require_permission(request, "admin.models")
    return err or await _save(request, "")


async def preview(request: Request) -> Response:
    """POST /v1/api/voice/preview — a sample of ``{engine, voice, language}``."""
    body = await read_json_or_400(request)
    if isinstance(body, JSONResponse):
        return body
    engine, voice = str(body.get("engine") or ""), str(body.get("voice") or "")
    language = str(body.get("language") or "en")
    registry = getattr(request.app.state, "coord_registry", None)
    allowed = (
        await asyncio.to_thread(
            speech.allowed_aliases, registry, get_storage(), auth_user_id(request)
        )
        if registry
        else []
    )
    if engine not in allowed:
        return _error("That engine is not available to you", 403)
    try:
        clip = await asyncio.to_thread(
            synthesize,
            registry=registry,
            alias=engine,
            text=_SAMPLES.get(language, _SAMPLES["en"]),
            voice=voice[:128],
            language=language,
        )
    except (AudioUnavailableError, AudioBackendError):
        return _error("The engine could not speak", 502)
    return Response(clip.audio_bytes, media_type=clip.media_type)


async def get_user_tts(request: Request) -> JSONResponse:
    """GET /v1/api/admin/users/{user_id}/tts — engines a user may use (empty: any)."""
    from pebble.core.auth import require_permission

    err = require_permission(request, "admin.users")
    if err:
        return err
    registry = getattr(request.app.state, "coord_registry", None)
    storage = get_storage()
    return JSONResponse(
        {
            "aliases": storage.list_user_allowed_tts(request.path_params["user_id"]),
            "available": speech.allowed_aliases(registry, storage, "") if registry else [],
        }
    )


async def set_user_tts(request: Request) -> JSONResponse:
    """PUT /v1/api/admin/users/{user_id}/tts — replace that list."""
    from pebble.core.audit import record_audit
    from pebble.core.auth import require_permission

    err = require_permission(request, "admin.users")
    if err:
        return err
    storage = get_storage()
    user_id = request.path_params["user_id"]
    if storage.get_user(user_id) is None:
        return _error("User not found", 404)
    body = await read_json_or_400(request)
    if isinstance(body, JSONResponse):
        return body
    raw = body.get("aliases")
    if not isinstance(raw, list):
        return _error("aliases must be a list", 400)
    aliases = [str(a).strip() for a in raw if str(a).strip()]
    storage.set_user_allowed_tts(user_id, aliases)
    record_audit(
        storage,
        auth_user_id(request),
        "user.tts.set",
        "user",
        user_id,
        {"count": len(aliases)},
        request.client.host if request.client else "",
    )
    return JSONResponse({"aliases": storage.list_user_allowed_tts(user_id)})
