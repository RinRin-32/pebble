"""Which engine and voice a user hears (core/speech.py), and the settings behind it."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.routing import Route
from starlette.testclient import TestClient

from pebble.console import voice_settings
from pebble.core import speech
from pebble.core.audio import (
    AudioUnavailableError,
    SpeechResult,
    UnsupportedSpeechLanguageError,
)
from pebble.core.auth import AuthResult, required_scope


class _Backend:
    """An OpenAI client that only answers ``models.retrieve``."""

    def __init__(self, extra: dict[str, Any] | Exception) -> None:
        self.extra, self.calls = extra, 0
        self.models = self

    def with_options(self, **_kw: Any) -> _Backend:
        return self

    def retrieve(self, _model: str) -> Any:
        self.calls += 1
        if isinstance(self.extra, Exception):
            raise self.extra
        return SimpleNamespace(model_extra=self.extra)


class _Registry:
    def __init__(self) -> None:
        self.backends = {
            "kyutai": _Backend({"languages": ["en", "fr"], "voices": [{"id": "alba"}]}),
            "chibi": _Backend({"languages": ["ja"], "voices": [{"id": "mio"}, {"id": "yamato"}]}),
            "cloud": _Backend(RuntimeError("no such endpoint")),
            "llm": _Backend({}),
        }

    def list_aliases(self) -> list[str]:
        return list(self.backends)

    def has_alias(self, alias: str) -> bool:
        return alias in self.backends

    def get_config(self, alias: str) -> Any:
        model = alias if alias == "llm" else f"{alias}-tts"
        return SimpleNamespace(
            model=model, base_url=f"http://{alias}", capabilities={}, provider="openai-compatible"
        )

    def resolve(self, alias: str) -> tuple[Any, str, Any]:
        cfg = self.get_config(alias)
        return self.backends[alias], cfg.model, cfg


@pytest.fixture(autouse=True)
def _fresh_catalogue() -> None:
    speech._catalogue.clear()


@pytest.fixture
def registry() -> _Registry:
    return _Registry()


@pytest.fixture
def config() -> dict[str, str]:
    return {"audio.tts_model_alias": "kyutai", "audio.tts_voice": "alba"}


@pytest.fixture
def speaker(registry: _Registry, config: dict[str, str], backend: Any) -> speech.Speech:
    return speech.Speech(registry=registry, config_store=config, storage=backend, user_id="u1")


def _choose(backend: Any, user: str, **parts: dict[str, str]) -> None:
    backend.set_voice_settings(user, json.dumps(parts))


def test_default_then_an_engine_that_speaks_the_language(speaker: speech.Speech) -> None:
    assert speaker.choose("en") == ("kyutai", "alba")
    assert speaker.choose("ja") == ("chibi", "")


def test_unknown_engine_is_never_used_unasked(speaker: speech.Speech, backend: Any) -> None:
    with pytest.raises(UnsupportedSpeechLanguageError):
        speaker.choose("th")
    _choose(backend, "", engines={"th": "cloud"})
    assert speaker.choose("th") == ("cloud", "")


def test_own_choice_beats_the_choice_for_everyone(speaker: speech.Speech, backend: Any) -> None:
    _choose(backend, "", engines={"en": "cloud"}, voices={"chibi": "mio", "cloud": "carina"})
    assert speaker.choose("en") == ("cloud", "carina")
    assert speaker.choose("ja") == ("chibi", "mio")
    _choose(backend, "u1", engines={"en": "kyutai"}, voices={"chibi": "yamato"})
    assert speaker.choose("en") == ("kyutai", "alba")
    assert speaker.choose("ja") == ("chibi", "yamato")


def test_choice_that_cannot_speak_the_language_is_passed_over(
    speaker: speech.Speech, backend: Any
) -> None:
    _choose(backend, "u1", engines={"ja": "kyutai", "en": "deleted"})
    assert speaker.choose("ja")[0] == "chibi"
    assert speaker.choose("en")[0] == "kyutai"


def test_allow_list_limits_engines(speaker: speech.Speech, backend: Any) -> None:
    backend.set_user_allowed_tts("u1", ["chibi"])
    _choose(backend, "u1", engines={"en": "cloud"})
    assert speaker.available()
    assert speaker.choose("ja")[0] == "chibi"
    with pytest.raises(UnsupportedSpeechLanguageError):
        speaker.choose("en")
    backend.set_user_allowed_tts("u1", ["gone"])
    assert not speaker.available()
    with pytest.raises(AudioUnavailableError):
        speaker.choose("ja")


def test_allow_list_does_not_touch_chat_models(backend: Any) -> None:
    backend.set_user_allowed_tts("u1", ["chibi", "chibi"])
    assert backend.list_user_allowed_tts("u1") == ["chibi"]
    assert backend.list_user_allowed_models("u1") == []


def test_speech_is_off_without_a_default(speaker: speech.Speech, config: dict[str, str]) -> None:
    config["audio.tts_model_alias"] = ""
    assert not speaker.available()


def test_catalogue_is_cached(registry: _Registry, backend: Any) -> None:
    for _ in range(3):
        speech.engines(registry, backend, "")
    assert registry.backends["kyutai"].calls == 1


def test_clip_switches_engine_with_the_language(
    speaker: speech.Speech, monkeypatch: pytest.MonkeyPatch
) -> None:
    said = []

    def _say(*, alias: str, text: str, voice: str, language: str, **_kw: Any) -> SpeechResult:
        said.append((alias, language, text.strip()))
        return SpeechResult(alias.encode(), "audio/mpeg", alias, alias)

    monkeypatch.setattr(speech, "synthesize", _say)
    clip = speaker.clip("[[lang:en]]Cat is [[lang:ja]]ねこ")
    assert said == [("kyutai", "en", "Cat is"), ("chibi", "ja", "ねこ")]
    assert clip.audio_bytes == b"kyutaichibi"
    said.clear()
    speaker.clip("こんにちは")
    assert said == [("chibi", "ja", "こんにちは")]


@pytest.mark.parametrize(
    "raw",
    [
        [],
        {"engines": []},
        {"engines": {"Japanese!": "x"}},
        {"voices": {"a": 1}},
        {"voices": {"a": "x" * 200}},
        {"voices": {str(i): "x" for i in range(65)}},
    ],
)
def test_bad_choices_are_refused(raw: Any) -> None:
    with pytest.raises(ValueError):
        speech.parse_choices(raw)


def test_damaged_settings_read_as_none(backend: Any) -> None:
    backend.set_voice_settings("u1", "{oops")
    assert speech.load_choices(backend, "u1") == {"engines": {}, "voices": {}}


def _client(
    registry: _Registry, config: dict[str, str], user: str, permissions: frozenset[str]
) -> TestClient:
    class _Auth(BaseHTTPMiddleware):
        async def dispatch(self, request: Any, call_next: Any) -> Any:
            request.state.auth_result = AuthResult(
                user_id=user,
                scopes=frozenset({"read", "write", "approve"}),
                token_source="test",
                permissions=permissions,
            )
            return await call_next(request)

    v = voice_settings
    app = Starlette(
        routes=[
            Route("/settings", v.get_settings),
            Route("/settings", v.set_settings, methods=["PUT"]),
            Route("/everyone", v.set_everyone, methods=["PUT"]),
            Route("/preview", v.preview, methods=["POST"]),
            Route("/users/{user_id}/tts", v.get_user_tts),
            Route("/users/{user_id}/tts", v.set_user_tts, methods=["PUT"]),
        ],
        middleware=[Middleware(_Auth)],
    )
    app.state.coord_registry = registry
    app.state.config_store = config
    return TestClient(app)


@pytest.fixture
def _storage(backend: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(voice_settings, "get_storage", lambda: backend)
    return backend


def test_user_sets_only_their_own(
    registry: _Registry, config: dict[str, str], _storage: Any
) -> None:
    client = _client(registry, config, "u1", frozenset())
    _storage.set_user_allowed_tts("u1", ["kyutai", "chibi"])
    body = client.get("/settings").json()
    assert [e["alias"] for e in body["engines"]] == ["chibi", "kyutai"]
    assert body["default_engine"] == "kyutai"
    assert body["can_edit_everyone"] is False
    mine = {"engines": {"ja": "chibi"}, "voices": {"chibi": "mio"}}
    assert client.put("/settings", json=mine).json() == mine
    assert client.get("/settings").json()["mine"] == mine
    assert speech.load_choices(_storage, "")["engines"] == {}
    assert client.put("/settings", json={"engines": 3}).status_code == 400
    assert client.put("/everyone", json=mine).status_code == 403
    assert client.get("/users/u1/tts").status_code == 403
    assert client.put("/users/u1/tts", json={"aliases": []}).status_code == 403
    assert client.post("/preview", json={"engine": "cloud"}).status_code == 403


def test_operator_sets_defaults_and_allow_lists(
    registry: _Registry, config: dict[str, str], _storage: Any
) -> None:
    client = _client(registry, config, "op", frozenset({"admin.models", "admin.users"}))
    everyone = {"engines": {"en": "kyutai"}, "voices": {}}
    assert client.put("/everyone", json=everyone).status_code == 200
    assert speech.load_choices(_storage, "") == everyone
    assert client.put("/users/nobody/tts", json={"aliases": []}).status_code == 404
    _storage.create_user("u1", "u1", "U One", "x")
    assert client.put("/users/u1/tts", json={"aliases": ["chibi"]}).status_code == 200
    assert client.get("/users/u1/tts").json() == {
        "aliases": ["chibi"],
        "available": ["chibi", "cloud", "kyutai"],
    }


def test_preview_speaks_the_chosen_voice(
    registry: _Registry,
    config: dict[str, str],
    _storage: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: dict[str, Any] = {}

    def _say(**kw: Any) -> SpeechResult:
        asked.update(kw)
        return SpeechResult(b"mp3", "audio/mpeg", "chibi", "chibi-tts")

    monkeypatch.setattr(voice_settings, "synthesize", _say)
    client = _client(registry, config, "u1", frozenset())
    r = client.post("/preview", json={"engine": "chibi", "voice": "mio", "language": "ja"})
    assert r.content == b"mp3"
    assert (asked["alias"], asked["voice"], asked["language"]) == ("chibi", "mio", "ja")


def test_deleting_the_user_forgets_their_settings(backend: Any) -> None:
    backend.create_user("u1", "u1", "U One", "x")
    backend.set_user_allowed_tts("u1", ["chibi"])
    _choose(backend, "u1", engines={"ja": "chibi"})
    backend.delete_user("u1")
    assert backend.list_user_allowed_tts("u1") == []
    assert backend.get_voice_settings("u1") == ""


def test_scopes() -> None:
    assert required_scope("PUT", "/v1/api/voice/settings") == "write"
    assert required_scope("POST", "/v1/api/voice/preview") == "write"
    assert required_scope("GET", "/v1/api/voice/settings") == "read"
    assert required_scope("PUT", "/v1/api/admin/voice/settings") == "approve"
