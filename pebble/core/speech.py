"""Which text-to-speech model and voice a user hears, per language.

Every model able to do text-to-speech is a swappable engine.  For one piece of
text the engine is, in order: the user's choice for its language, the choice
made for everyone, the default (``audio.tts_model_alias``), then any other that
lists the language.  Engines outside the user's allow-list, or that do not
speak the language, are passed over.

Choices are JSON, ``{"engines": {"ja": alias}, "voices": {alias: voice}}``, kept
per user, with user id ``""`` for everyone's defaults.
"""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pebble.core.audio import (
    AudioUnavailableError,
    SpeechResult,
    UnsupportedSpeechLanguageError,
    model_supports_role,
    resolve_role_alias,
    synthesize,
    synthesize_stream,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

_LANGUAGE = re.compile(r"[a-z]{2,3}")
_MAX_CHOICES = 64
_SCRIPTS = (
    ("ja", re.compile(r"[\u3040-\u30ff\uff66-\uff9f]")),
    ("ko", re.compile(r"[\uac00-\ud7af]")),
    ("th", re.compile(r"[\u0e00-\u0e7f]")),
    ("zh", re.compile(r"[\u4e00-\u9fff]")),
)
_CATALOGUE_SECONDS = 300.0
_RETRY_SECONDS = 15.0
_catalogue: dict[tuple[str, str], tuple[float, tuple[str, ...], tuple[dict[str, Any], ...]]] = {}
_catalogue_lock = threading.Lock()


@dataclass(frozen=True)
class Engine:
    alias: str
    languages: tuple[str, ...]  # empty: the backend does not say
    voices: tuple[dict[str, Any], ...]

    def speaks(self, language: str) -> bool:
        return not self.languages or language in self.languages


def guess_language(text: str) -> str:
    """For text without a ``[[lang:xx]]`` tag."""
    return next((lang for lang, script in _SCRIPTS if script.search(text)), "en")


def _describe(registry: Any, alias: str) -> Engine:
    """What the engine says about itself at ``GET /models/{model}``.

    ``languages`` and ``voices`` are not part of the OpenAI protocol: the bundled
    server sends them, and for any other the ``speech_languages`` and
    ``speech_voices`` capabilities can.
    """
    client, model, cfg = registry.resolve(alias)
    caps = getattr(cfg, "capabilities", None) or {}
    if "speech_languages" in caps or "speech_voices" in caps:
        voices = tuple({"id": str(v)} for v in caps.get("speech_voices") or ())
        return Engine(alias, tuple(caps.get("speech_languages") or ()), voices)
    key = (str(getattr(cfg, "base_url", "")), model)
    with _catalogue_lock:
        known = _catalogue.get(key)
    if known is None or known[0] < time.monotonic():
        languages: tuple[str, ...] = ()
        described: tuple[dict[str, Any], ...] = ()
        keep = _CATALOGUE_SECONDS
        try:
            info = client.with_options(timeout=3.0, max_retries=0).models.retrieve(model)
            extra = getattr(info, "model_extra", None) or {}
            languages = tuple(str(x) for x in extra.get("languages") or ())
            described = tuple(v for v in extra.get("voices") or () if isinstance(v, dict))
        except Exception as exc:
            # A backend without the endpoint answers; one that is starting does not.
            if getattr(exc, "status_code", None) is None:
                keep = _RETRY_SECONDS
        known = (time.monotonic() + keep, languages, described)
        with _catalogue_lock:
            _catalogue[key] = known
    return Engine(alias, known[1], known[2])


def allowed_aliases(registry: Any, storage: Any, user_id: str) -> list[str]:
    """Text-to-speech aliases this user may use."""
    allowed = set(storage.list_user_allowed_tts(user_id)) if user_id else set()
    return [
        alias
        for alias in sorted(registry.list_aliases())
        if model_supports_role(registry.get_config(alias), "tts")
        and (not allowed or alias in allowed)
    ]


def engines(registry: Any, storage: Any, user_id: str) -> list[Engine]:
    return [_describe(registry, alias) for alias in allowed_aliases(registry, storage, user_id)]


def load_choices(storage: Any, user_id: str) -> dict[str, dict[str, str]]:
    try:
        return parse_choices(json.loads(storage.get_voice_settings(user_id) or "{}"))
    except ValueError:
        return {"engines": {}, "voices": {}}


def parse_choices(raw: Any) -> dict[str, dict[str, str]]:
    """Validated choices; raises ``ValueError``.  Empty values mean "no choice"."""
    if not isinstance(raw, dict):
        raise ValueError("settings must be an object")
    out: dict[str, dict[str, str]] = {}
    for part in ("engines", "voices"):
        given = raw.get(part, {})
        if not isinstance(given, dict) or len(given) > _MAX_CHOICES:
            raise ValueError(f"{part} must be an object with at most {_MAX_CHOICES} entries")
        out[part] = {}
        for key, value in given.items():
            if not isinstance(value, str) or len(key) > 128 or len(value) > 128:
                raise ValueError(f"{part} must map names to names")
            if part == "engines" and not _LANGUAGE.fullmatch(key):
                raise ValueError(f"{key!r} is not a language code")
            if value.strip():
                out[part][key] = value.strip()
    return out


class Speech:
    """Speaks for one user.  Settings are read per utterance, so a change is
    heard at the next sentence."""

    def __init__(self, *, registry: Any, config_store: Any, storage: Any, user_id: str) -> None:
        self._registry = registry
        self._config = config_store
        self._storage = storage
        self._user = user_id

    def available(self) -> bool:
        """Whether text-to-speech is on, and this user may use an engine."""
        default = self._default()
        return bool(default and allowed_aliases(self._registry, self._storage, self._user))

    def _default(self) -> str | None:
        return resolve_role_alias(config_store=self._config, registry=self._registry, role="tts")

    def choose(self, language: str) -> tuple[str, str]:
        """``(alias, voice)`` for *language*."""
        default = self._default()
        usable = allowed_aliases(self._registry, self._storage, self._user) if default else []
        if not default or not usable:
            raise AudioUnavailableError("Text-to-speech is not available")
        mine = load_choices(self._storage, self._user) if self._user else parse_choices({})
        everyone = load_choices(self._storage, "")
        alias = ""
        for wanted in (mine["engines"].get(language), everyone["engines"].get(language), default):
            if wanted in usable and _describe(self._registry, wanted).speaks(language):
                alias = wanted
                break
        if not alias:
            # Only one that says it speaks this: anything else may be a paid
            # service nobody chose.
            for other in usable:
                if language in _describe(self._registry, other).languages:
                    alias = other
                    break
        if not alias:
            raise UnsupportedSpeechLanguageError(f"no voice for language {language!r}")
        voice = mine["voices"].get(alias) or everyone["voices"].get(alias) or ""
        if not voice and alias == default:
            voice = str(self._config.get("audio.tts_voice") or "").strip()
        return alias, voice

    def stream(self, text: str, language: str = "") -> Iterator[bytes]:
        """24 kHz mono s16le PCM."""
        language = language or guess_language(text)
        alias, voice = self.choose(language)
        yield from synthesize_stream(
            registry=self._registry, alias=alias, text=text, voice=voice, language=language
        )

    def clip(self, text: str, voice: str = "") -> SpeechResult:
        """One MP3 of *text*, whose language may change at ``[[lang:xx]]`` tags."""
        from pebble.core.voice import split_lang_tags

        clips = []
        for tagged, run in split_lang_tags(text):
            language = tagged or guess_language(run)
            alias, chosen = self.choose(language)
            clips.append(
                synthesize(
                    registry=self._registry,
                    alias=alias,
                    text=run,
                    voice=voice or chosen,
                    language=language,
                )
            )
        if not clips:
            raise AudioUnavailableError("There is nothing to say")
        return SpeechResult(
            audio_bytes=b"".join(clip.audio_bytes for clip in clips),
            media_type=clips[0].media_type,
            model_alias=clips[0].model_alias,
            model=clips[0].model,
        )
