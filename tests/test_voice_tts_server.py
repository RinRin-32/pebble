"""The bundled speech server (``pebble/deploy/voice-tts/server.py``), without its models."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

np = pytest.importorskip("numpy")

from starlette.testclient import TestClient  # noqa: E402

if TYPE_CHECKING:
    import threading
    from collections.abc import Iterator

_SERVER = Path(__file__).resolve().parent.parent / "pebble/deploy/voice-tts/server.py"


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("voice_tts_server", _SERVER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tts = _load()


class _Engine:
    def __init__(self, language: str, log: list[tuple[str, str, str]]) -> None:
        self.language, self.log = language, log

    def stream(self, text: str, voice: str) -> Iterator[Any]:
        self.log.append((self.language, text, voice))
        for _ in range(2):
            yield np.full(240, 0.5, dtype="f4")


@pytest.fixture
def spoken() -> list[tuple[str, str, str]]:
    return []


@pytest.fixture
def client(spoken: list[tuple[str, str, str]]) -> TestClient:
    return TestClient(tts.create_app(tts.Engines(lambda lang: _Engine(lang, spoken))))


@pytest.mark.parametrize(
    ("text", "language", "expected"),
    [
        ("[[lang:en]]Hi. [[lang:ja]]やあ。", "", [("en", "Hi."), ("ja", "やあ。")]),
        ("[[lang:pt-BR]]Olá", "", [("pt", "Olá")]),
        ("Bonjour", "fr-FR", [("fr", "Bonjour")]),
        ("こんにちは", "", [("ja", "こんにちは")]),
        ("Hello", "", [("en", "Hello")]),
        ("[[lang:ja]]東京", "en", [("ja", "東京")]),
        ("[[lang:en]] ... [[lang:ja]]", "", []),
    ],
)
def test_split_languages(text: str, language: str, expected: list[tuple[str, str]]) -> None:
    assert tts.split_languages(text, language) == expected


def test_each_run_uses_its_own_engine_and_voice(client: TestClient, spoken: list[Any]) -> None:
    r = client.post(
        "/v1/audio/speech",
        json={
            "input": "[[lang:en]]Hi. [[lang:ja]]やあ。",
            "voice": "en=alba, ja=yamato",
            "response_format": "pcm",
        },
    )
    assert r.status_code == 200
    assert spoken == [("en", "Hi.", "alba"), ("ja", "やあ。", "yamato")]
    assert len(r.content) == 4 * 240 * 2
    assert r.headers["x-sample-rate"] == "24000"


def test_unspeakable_language_is_refused(client: TestClient, spoken: list[Any]) -> None:
    r = client.post("/v1/audio/speech", json={"input": "[[lang:th]]สวัสดี"})
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "unsupported_language"
    assert spoken == []


@pytest.mark.parametrize(
    "body",
    [{"input": ""}, {"input": "hi", "response_format": "exe"}, {"input": "x" * 8001}, ["hi"]],
)
def test_bad_requests(client: TestClient, body: Any) -> None:
    assert client.post("/v1/audio/speech", json=body).status_code == 400


def test_least_recently_used_engine_is_unloaded() -> None:
    loads: list[str] = []
    engines = tts.Engines(lambda lang: loads.append(lang) or _Engine(lang, []), limit=2)
    for lang in ("en", "ja", "en", "fr", "en", "ja"):
        engines.get(lang)
    assert loads == ["en", "ja", "fr", "ja"]


def test_abandoned_stream_releases_the_engine() -> None:
    engines = tts.Engines(lambda lang: _Engine(lang, []))
    stream = engines.speak([("en", "one two")], "")
    next(stream)
    lock: threading.Lock = engines.get("en")[1]
    assert lock.locked()
    tts._close(stream)
    assert not lock.locked()


def test_each_engine_is_a_model_with_its_languages_and_voices(client: TestClient) -> None:
    listed = {m["id"]: m for m in client.get("/v1/models").json()["data"]}
    assert set(listed) == {"kyutai-tts", "chibi-tts", "pebble-tts"}
    assert listed["chibi-tts"]["languages"] == ["ja"]
    assert {v["id"] for v in listed["chibi-tts"]["voices"]} == {"mio", "yamato"}
    assert "ja" not in listed["kyutai-tts"]["languages"]
    assert client.get("/v1/models/chibi-tts").json() == listed["chibi-tts"]
    assert client.get("/v1/models/nope").status_code == 404


@pytest.mark.parametrize(
    ("model", "text", "status"),
    [
        ("kyutai-tts", "[[lang:fr]]Bonjour", 200),
        ("kyutai-tts", "こんにちは", 400),
        ("chibi-tts", "[[lang:en]]Hello", 400),
        ("chibi-tts", "東京", 200),  # no kana to guess from: the engine's own language
        ("anything", "こんにちは", 200),
    ],
)
def test_a_model_speaks_only_its_languages(
    client: TestClient, model: str, text: str, status: int
) -> None:
    r = client.post(
        "/v1/audio/speech", json={"model": model, "input": text, "response_format": "pcm"}
    )
    assert r.status_code == status, r.text[:200]


def test_voice_catalogue_matches_the_languages() -> None:
    assert set(tts.POCKET_VOICES).isdisjoint(tts.CHIBI_VOICES)
    assert (*tts.POCKET_LANGUAGES, "ja") == tts.LANGUAGES
