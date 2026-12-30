"""Multilingual text-to-speech behind the OpenAI ``/v1/audio/speech`` protocol.

Two small CPU engines, each a model of its own (``GET /v1/models`` lists their
languages and voices):

* ``kyutai-tts`` — Kyutai Pocket TTS: English, French, German, Spanish, Italian,
  Portuguese, Dutch
* ``chibi-tts`` — Japanese
* ``pebble-tts`` — both, picked by language

The language comes from ``[[lang:xx]]`` tags in the text, else the request's
``language`` field, else a guess (Japanese when there is kana, or
``TTS_DEFAULT_LANGUAGE``).  Text may switch language part-way; each run is
spoken by its own engine and the audio is joined.  A language the model does
not speak is refused with ``unsupported_language``, never read by the wrong voice.

``response_format=pcm`` streams 24 kHz mono s16le as it is generated; the other
formats are returned whole.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import platform
import re
import threading
from collections import OrderedDict
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, Protocol

import numpy as np
from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Iterator

    from starlette.requests import Request

log = logging.getLogger("voice-tts")

SAMPLE_RATE = 24_000
MAX_CHARS = 8_000
POCKET_LANGUAGES = {
    "en": "english",
    "fr": "french",
    "de": "german",
    "es": "spanish",
    "it": "italian",
    "pt": "portuguese",
    "nl": "dutch",
}
LANGUAGES = (*POCKET_LANGUAGES, "ja")
# Voice: median pitch in Hz, measured on one sentence, to tell low from high.
POCKET_VOICES = {
    "alba": 127, "anna": 193, "azelma": 214, "bill_boerst": 120, "caro_davy": 167,
    "charles": 76, "cosette": 189, "daan": 95, "eponine": 157, "estelle": 224,
    "eve": 186, "fantine": 198, "george": 117, "giovanni": 101, "jane": 212,
    "javert": 78, "jean": 103, "juergen": 91, "lola": 207, "marius": 205,
    "mary": 180, "michael": 92, "paul": 113, "peter_yearsley": 89, "rafael": 139,
    "stuart_bell": 151, "vera": 174,
}  # fmt: skip
CHIBI_VOICES = {"mio": 273, "yamato": 173}
MODELS: dict[str, tuple[tuple[str, ...], dict[str, int]]] = {
    "kyutai-tts": (tuple(POCKET_LANGUAGES), POCKET_VOICES),
    "chibi-tts": (("ja",), CHIBI_VOICES),
    "pebble-tts": (LANGUAGES, POCKET_VOICES | CHIBI_VOICES),
}
CHIBI_TTS = ("simulacra-inc/chibi-tts", "f1d97065f3bd87586e2af41aef24e9acc8569c95")
CHIBI_YOMI = ("simulacra-inc/chibi-yomi", "d76d99c3c193db5bdd3086cb1723e80fb70749fd")

_TAG = re.compile(r"\[\[lang:([A-Za-z]{2,3})(?:-[A-Za-z0-9]+)*\]\]")
_KANA = re.compile(r"[\u3040-\u30ff\uff66-\uff9f]")
_SPEAKABLE = re.compile(r"\w")
_MEDIA = {"mp3": "audio/mpeg", "wav": "audio/wav", "flac": "audio/flac", "pcm": "audio/pcm"}


class UnsupportedLanguageError(ValueError):
    pass


class Engine(Protocol):
    def stream(self, text: str, voice: str) -> Iterator[np.ndarray]: ...


def split_languages(
    text: str, language: str = "", default: str = "en", spoken: tuple[str, ...] = LANGUAGES
) -> list[tuple[str, str]]:
    """``[(language, text)]`` for tagged, declared or untagged text."""
    parts = _TAG.split(text)
    declared = language.lower().split("-")[0]
    runs: list[tuple[str, str]] = []
    for i in range(0, len(parts), 2):
        body = parts[i].strip()
        if not _SPEAKABLE.search(body):
            continue
        lang = parts[i - 1].lower() if i else declared
        lang = lang or ("ja" if _KANA.search(body) else default)
        if lang not in spoken:
            raise UnsupportedLanguageError(lang)
        runs.append((lang, body))
    return runs


def pick_voice(voice: str, language: str) -> str:
    """``voice`` is one name, or ``en=alba,ja=mio``.  "" means the language's default."""
    if "=" not in voice:
        return voice.strip()
    pairs = (item.split("=", 1) for item in voice.split(",") if "=" in item)
    return {k.strip().lower(): v.strip() for k, v in pairs}.get(language, "")


class PocketEngine:
    def __init__(self, language: str) -> None:
        from pocket_tts import TTSModel
        from pocket_tts.default_parameters import get_default_voice_for_language
        from pocket_tts.utils.utils import _ORIGINS_OF_PREDEFINED_VOICES

        self._model = TTSModel.load_model(language=language)
        if self._model.sample_rate != SAMPLE_RATE:
            raise RuntimeError(f"unexpected sample rate {self._model.sample_rate}")
        self._default = get_default_voice_for_language(language)
        # Only catalogue names: a voice is otherwise a path or URL to fetch.
        self._names = frozenset(_ORIGINS_OF_PREDEFINED_VOICES)
        self._states: dict[str, Any] = {}
        self._state(self._default)

    def _state(self, voice: str) -> Any:
        if voice not in self._states:
            self._states[voice] = self._model.get_state_for_audio_prompt(voice)
        return self._states[voice]

    def stream(self, text: str, voice: str) -> Iterator[np.ndarray]:
        state = self._state(voice if voice in self._names else self._default)
        for chunk in self._model.generate_audio_stream(state, text):
            yield chunk.detach().cpu().numpy().reshape(-1)


class ChibiEngine:
    def __init__(self) -> None:
        import chibi_tts
        from chibi_tts.text import reader
        from huggingface_hub import snapshot_download

        tts = snapshot_download(
            CHIBI_TTS[0], revision=CHIBI_TTS[1], allow_patterns=["config.json", "model.safetensors"]
        )
        yomi = snapshot_download(
            CHIBI_YOMI[0],
            revision=CHIBI_YOMI[1],
            allow_patterns=["config.json", "model.safetensors", "words.tsv"],
        )
        self._speak = chibi_tts.speak
        self._model = chibi_tts.load(tts)
        self._reader = reader(yomi, os.path.join(yomi, "words.tsv"))

    def stream(self, text: str, voice: str) -> Iterator[np.ndarray]:
        from chibi_tts.infer import NothingToSay
        from chibi_tts.text import finished, sentences

        # The lower voice, nearer to alba, so a reply that changes language does not
        # seem to change speaker.
        name = voice if voice in CHIBI_VOICES else "yamato"
        for sentence in sentences(finished(text)):
            try:
                wave, _ = self._speak(self._model, self._reader, sentence, name)
            except NothingToSay:
                continue
            yield wave.numpy()


def _avoid_arm_jit_crash() -> None:
    """Turn oneDNN off on Arm.

    Pocket TTS generates and decodes in two threads.  On aarch64 both can be
    compiling oneDNN kernels at once, which aborts the process ("Xbyak_aarch64:
    label is redefined", torch 2.16).  Without it: ~6x real time on a DGX Spark.
    """
    if platform.machine() in ("aarch64", "arm64"):
        import torch

        torch.backends.mkldnn.set_flags(False)


def _load_engine(language: str) -> Engine:
    _avoid_arm_jit_crash()
    if language == "ja":
        return ChibiEngine()
    return PocketEngine(POCKET_LANGUAGES[language])


class Engines:
    """Loaded engines, least recently used evicted.  Neither model is
    thread-safe, so each has a lock held for a whole run."""

    def __init__(self, load: Callable[[str], Engine] = _load_engine, limit: int = 3) -> None:
        self._load = load
        self._limit = max(1, limit)
        self._loaded: OrderedDict[str, tuple[Engine, threading.Lock]] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, language: str) -> tuple[Engine, threading.Lock]:
        with self._lock:
            if language not in self._loaded:
                log.info("loading %s", language)
                self._loaded[language] = (self._load(language), threading.Lock())
                while len(self._loaded) > self._limit:
                    log.info("unloading %s", self._loaded.popitem(last=False)[0])
            self._loaded.move_to_end(language)
            return self._loaded[language]

    def speak(self, runs: list[tuple[str, str]], voice: str) -> Iterator[np.ndarray]:
        for language, text in runs:
            engine, lock = self.get(language)
            with lock:
                yield from engine.stream(text, pick_voice(voice, language))


def to_s16le(wave: np.ndarray) -> bytes:
    return (np.clip(wave, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()


def encode(wave: np.ndarray, response_format: str) -> bytes:
    if response_format == "pcm":
        return to_s16le(wave)
    import soundfile

    out = io.BytesIO()
    soundfile.write(out, np.clip(wave, -1.0, 1.0), SAMPLE_RATE, format=response_format.upper())
    return out.getvalue()


def _error(message: str, code: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": {"message": message, "code": code}}, status_code=status)


async def speech(request: Request) -> Response:
    try:
        body = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        body = None
    if not isinstance(body, dict):
        return _error("body must be a JSON object", "invalid_request")
    text = str(body.get("input") or "")
    response_format = str(body.get("response_format") or "mp3")
    if response_format not in _MEDIA:
        return _error(f"response_format must be one of {', '.join(_MEDIA)}", "invalid_request")
    if len(text) > MAX_CHARS:
        return _error(f"input is over {MAX_CHARS} characters", "invalid_request")
    # Clients of the single-model version may send any name.
    spoken, _voices = MODELS.get(str(body.get("model") or ""), MODELS["pebble-tts"])
    default = os.environ.get("TTS_DEFAULT_LANGUAGE", "en")
    if default not in spoken:
        default = spoken[0]
    try:
        runs = split_languages(text, str(body.get("language") or ""), default, spoken)
    except UnsupportedLanguageError as exc:
        return _error(
            f"no voice for language {str(exc)!r}; have {', '.join(spoken)}",
            "unsupported_language",
        )
    if not runs:
        return _error("input has nothing to say", "invalid_request")
    chunks = request.app.state.engines.speak(runs, str(body.get("voice") or ""))

    if response_format != "pcm":
        wave = await asyncio.to_thread(lambda: np.concatenate([np.zeros(0, "f4"), *chunks]))
        return Response(encode(wave, response_format), media_type=_MEDIA[response_format])

    # The first chunk is made before the headers go out, so a model that cannot
    # load or speak is a 500 rather than an empty 200.
    first = await asyncio.to_thread(next, chunks, None)
    return StreamingResponse(
        _pcm(first, chunks), media_type=_MEDIA["pcm"], headers={"X-Sample-Rate": str(SAMPLE_RATE)}
    )


async def _pcm(first: np.ndarray | None, chunks: Iterator[np.ndarray]) -> AsyncIterator[bytes]:
    try:
        chunk = first
        while chunk is not None:
            yield to_s16le(chunk)
            chunk = await asyncio.to_thread(next, chunks, None)
    finally:
        # A listener who hangs up must release the engine's lock.
        await asyncio.shield(asyncio.to_thread(_close, chunks))


def _close(chunks: Any) -> None:
    try:
        chunks.close()
    except ValueError:  # still producing a chunk in its worker thread
        threading.Timer(0.2, _close, (chunks,)).start()


def _describe(name: str) -> dict[str, Any]:
    languages, voices = MODELS[name]
    return {
        "id": name,
        "object": "model",
        "languages": list(languages),
        "voices": [{"id": voice, "pitch": pitch} for voice, pitch in voices.items()],
    }


async def models(_request: Request) -> JSONResponse:
    return JSONResponse({"object": "list", "data": [_describe(name) for name in MODELS]})


async def model(request: Request) -> JSONResponse:
    name = request.path_params["model"]
    if name not in MODELS:
        return _error(f"no model {name!r}", "model_not_found", 404)
    return JSONResponse(_describe(name))


async def health(_request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "languages": list(LANGUAGES)})


@asynccontextmanager
async def _lifespan(app: Starlette) -> AsyncIterator[None]:
    for language in filter(None, os.environ.get("TTS_PRELOAD", "en,ja").split(",")):
        await asyncio.to_thread(app.state.engines.get, language.strip())
    yield


def create_app(engines: Engines | None = None) -> Starlette:
    app = Starlette(
        routes=[
            Route("/v1/audio/speech", speech, methods=["POST"]),
            Route("/v1/models", models),
            Route("/v1/models/{model}", model),
            Route("/health", health),
        ],
        lifespan=_lifespan if engines is None else None,
    )
    app.state.engines = engines or Engines(limit=int(os.environ.get("TTS_MAX_LOADED", "3")))
    return app


if __name__ == "__main__":
    import uvicorn

    logging.basicConfig(level=logging.WARNING)
    log.setLevel(logging.INFO)
    uvicorn.run(create_app(), host="0.0.0.0", port=8000, log_level="warning")
