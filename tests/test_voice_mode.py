"""Voice mode: speech chunking, the speaker, and the WebSocket on node and console."""

from __future__ import annotations

import asyncio
import contextlib
import io
import queue
import shutil
import threading
import time
import wave
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest
from starlette.applications import Starlette
from starlette.routing import WebSocketRoute
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from pebble.core import audio, video
from pebble.core.attachment_buffer import get_attachment_buffer
from pebble.core.auth import (
    AUTH_COOKIE_CONSOLE,
    JWT_AUD_CONSOLE,
    JWT_AUD_SERVER,
    create_jwt,
    validate_jwt,
)
from pebble.core.model_registry import ModelConfig, ModelRegistry
from pebble.core.session_ui_base import _ListenerQueue
from pebble.core.storage import get_storage
from pebble.core.voice import (
    VOICE_MODE_PROMPT,
    SpeechChunker,
    Utterance,
    VoiceSpeaker,
    speakable,
    split_lang_tags,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

_SECRET = "voice-mode-test-secret-0123456789abcdef"


def _said(*deltas: str) -> list[tuple[str, str]]:
    chunker = SpeechChunker()
    out = [u for d in deltas for u in chunker.feed(d)] + chunker.flush()
    return [(u.language, u.text) for u in out]


# -- text to sentences --------------------------------------------------------


def test_sentences_are_ready_before_the_reply_ends() -> None:
    chunker = SpeechChunker()
    assert chunker.feed("[[lang:en]]Hi there. How") == [Utterance("en", "Hi there.")]
    assert chunker.feed(" are you?") == []
    assert chunker.flush() == [Utterance("en", "How are you?")]


@pytest.mark.parametrize("size", [1, 2, 3, 7])
def test_result_does_not_depend_on_how_tokens_split(size: int) -> None:
    text = (
        "[[lang:en]]The word is [[lang:ja]]ねこ。[[lang:en]]Dr. Ito paid 3.50 for it!\n"
        "```py\nprint('no. really.')\n```\nSee [the docs](https://x.y/z)."
    )
    assert _said(*[text[i : i + size] for i in range(0, len(text), size)]) == [
        ("en", "The word is"),
        ("ja", "ねこ。"),
        ("en", "Dr. Ito paid 3.50 for it!"),
        ("en", "See the docs."),
    ]


def test_long_unpunctuated_text_is_spoken_in_pieces() -> None:
    said = _said("[[lang:en]]" + "word " * 200)
    assert len(said) > 2
    assert all(len(text) <= 281 for _, text in said)
    assert " ".join(text for _, text in said).split() == ["word"] * 200


@pytest.mark.parametrize(
    ("markdown", "spoken"),
    [
        ("## **Big** news", "Big news"),
        ("- buy `milk` 🥛", "buy milk"),
        ("| a | b |", "a, b,"),
        ("snake_case stays, _this_ does not", "snake_case stays, this does not"),
        ("https://example.com", ""),
    ],
)
def test_speakable(markdown: str, spoken: str) -> None:
    assert speakable(markdown) == spoken


def test_language_comes_from_the_words_and_carries_over() -> None:
    chunker = SpeechChunker()

    def reply(text: str) -> list[tuple[str, str]]:
        said = [(u.language, u.text) for u in chunker.feed(text) + chunker.flush()]
        chunker.reset()
        return said

    assert reply("Paris.") == [("en", "Paris.")]
    assert reply("La capitale est Paris. Paris.") == [
        ("fr", "La capitale est Paris."),
        ("fr", "Paris."),
    ]
    assert reply("富士山です。富士山。") == [("ja", "富士山です。"), ("ja", "富士山。")]
    assert reply("富士山。") == [("ja", "富士山。")]
    assert reply("The word for cat is ねこ.") == [("en", "The word for cat is"), ("ja", "ねこ")]
    # A reply that marks its languages is believed, and only that reply.
    assert reply("[[lang:de]]The end.") == [("de", "The end.")]
    assert reply("It is the end.") == [("en", "It is the end.")]


def test_voice_prompt_does_not_ask_for_words_before_a_tool_call() -> None:
    # A required opening made MiniCPM-o announce searches instead of running them.
    assert "[[lang" not in VOICE_MODE_PROMPT


def test_split_lang_tags() -> None:
    assert split_lang_tags("plain") == [("", "plain")]
    assert split_lang_tags("[[lang:EN-us]]a[[lang:ja]]b") == [("en", "a"), ("ja", "b")]


# -- speaker ------------------------------------------------------------------


class _UI:
    def __init__(self) -> None:
        self.listeners: list[_ListenerQueue] = []

    def _register_listener(self) -> _ListenerQueue:
        self.listeners.append(_ListenerQueue(maxsize=500))
        return self.listeners[-1]

    def _unregister_listener(self, q: Any) -> None:
        with contextlib.suppress(ValueError):
            self.listeners.remove(q)

    def say(self, **event: Any) -> None:
        for q in list(self.listeners):
            q.put_nowait(event)


class _Heard:
    def __init__(self) -> None:
        self.q: queue.Queue[Any] = queue.Queue()

    def until(self, kind: str) -> list[Any]:
        """Everything up to and including the first message of *kind*."""
        got: list[Any] = []
        while True:
            got.append(self.q.get(timeout=5))
            if isinstance(got[-1], dict) and got[-1]["type"] == kind:
                return got


@pytest.fixture
def speaking() -> Iterator[tuple[_UI, _Heard, VoiceSpeaker, threading.Event]]:
    ui, heard, gate = _UI(), _Heard(), threading.Event()
    gate.set()

    def synthesize(text: str, language: str) -> Iterator[bytes]:
        if language == "th":
            raise audio.UnsupportedSpeechLanguageError("th")
        yield f"{language}:{text}".encode()
        gate.wait(5)
        yield b"tail"

    speaker = VoiceSpeaker(ui, synthesize, heard.q.put)
    yield ui, heard, speaker, gate
    gate.set()
    speaker.close()
    speaker.join()
    assert ui.listeners == []


def test_speaker_captions_then_speaks_then_reports_state(speaking: Any) -> None:
    ui, heard, _, _ = speaking
    ui.say(type="content", text="[[lang:ja]]はい。")
    ui.say(type="stream_end")
    ui.say(type="state_change", state="idle")
    assert heard.until("state") == [
        {"type": "caption", "text": "はい。", "language": "ja"},
        "ja:はい。".encode(),
        b"tail",
        {"type": "state", "state": "idle"},
    ]


def test_interrupt_drops_the_rest_of_the_reply_only(speaking: Any) -> None:
    ui, heard, speaker, gate = speaking
    gate.clear()
    ui.say(type="content", text="[[lang:en]]One. Two. ")
    assert heard.until("caption") and heard.q.get(timeout=5) == b"en:One."
    speaker.interrupt()
    gate.set()
    assert heard.until("stopped") == [{"type": "stopped"}]
    ui.say(type="content", text="Three. ")
    ui.say(type="state_change", state="idle")
    assert heard.until("state") == [{"type": "state", "state": "idle"}]
    ui.say(type="content", text="[[lang:en]]Next. ")
    assert heard.until("caption")[-1]["text"] == "Next."


def test_language_without_a_voice_is_captioned_and_reported_once(speaking: Any) -> None:
    ui, heard, _, _ = speaking
    ui.say(type="content", text="[[lang:th]]สวัสดี\nลาก่อน\n")
    ui.say(type="state_change", state="idle")
    kinds = [m["type"] for m in heard.until("state")]
    assert kinds == ["caption", "no_voice", "caption", "state"]


def test_approval_is_announced(speaking: Any) -> None:
    ui, heard, _, _ = speaking
    ui.say(type="approve_request", items=[{"func_name": "bash"}])
    assert heard.until("approval")[-1] == {"type": "approval", "pending": True, "tools": ["bash"]}
    ui.say(type="approval_resolved")
    assert heard.until("approval")[-1] == {"type": "approval", "pending": False}


def test_interrupt_after_the_reply_does_not_silence_the_next_one(speaking: Any) -> None:
    ui, heard, speaker, _ = speaking
    ui.say(type="content", text="[[lang:en]]Done. ")
    ui.say(type="state_change", state="idle")
    heard.until("state")
    speaker.interrupt()
    ui.say(type="state_change", state="thinking")
    ui.say(type="content", text="[[lang:en]]Next. ")
    assert heard.until("caption")[-1]["text"] == "Next."


# -- audio --------------------------------------------------------------------


def _registry(model: str = "pebble-tts") -> tuple[ModelRegistry, MagicMock]:
    caps = {"supports_audio_input": True, "supports_speech_synthesis": True}
    registry = ModelRegistry(
        models={
            "voice": ModelConfig(
                "voice",
                "http://localhost:9/v1",
                "none",
                model,
                provider="openai-compatible",
                capabilities=caps,
            )
        },
        default="voice",
    )
    client = MagicMock()
    client.audio.speech.create.side_effect = lambda **kw: MagicMock(
        read=lambda: kw["input"].encode()
    )
    streamed = client.audio.speech.with_streaming_response.create
    streamed.return_value.__enter__.return_value.iter_bytes.side_effect = lambda: iter(
        [b"abc", b"d", b"ef"]
    )
    streamed.return_value.__exit__.return_value = False
    registry._clients["voice"] = client
    return registry, client


def test_play_aloud_never_reads_language_tags() -> None:
    registry, client = _registry()
    got = audio.synthesize(
        registry=registry, alias="voice", text="[[lang:en]]a[[lang:ja]]b", voice=""
    )
    assert got.audio_bytes == b"ab"
    sent = [c.kwargs["extra_body"] for c in client.audio.speech.create.call_args_list]
    assert sent == [{"language": "en"}, {"language": "ja"}]


@pytest.mark.parametrize(("model", "sent"), [("tts-1", False), ("pebble-tts", True)])
def test_language_field_goes_only_to_servers_that_know_it(model: str, sent: bool) -> None:
    registry, client = _registry(model)
    chunks = list(
        audio.synthesize_stream(registry=registry, alias="voice", text="x", voice="", language="fr")
    )
    assert chunks == [b"ab", b"cd", b"ef"]  # whole 16-bit samples
    call = client.audio.speech.with_streaming_response.create.call_args
    assert ("extra_body" in call.kwargs) is sent


# -- prompt -------------------------------------------------------------------


def test_voice_instructions_follow_the_connection(tmp_db: Any) -> None:
    from tests._session_helpers import make_session

    session = make_session()

    def has_voice(messages: list[dict[str, Any]]) -> bool:
        return any("# Voice mode" in str(m["content"]) for m in messages)

    session._init_system_messages()
    assert not has_voice(session.system_messages)
    session.voice_connections = 1
    session._init_system_messages()
    assert has_voice(session.system_messages)
    assert not has_voice(session._agent_system_messages)


# -- node socket --------------------------------------------------------------


@pytest.fixture
def node(tmp_db: Any) -> Iterator[Any]:
    import pebble.server as srv_mod

    registry, client = _registry()
    ui, session = _UI(), SimpleNamespace(voice_connections=0, model_alias="voice")
    ws = SimpleNamespace(id="ws-A", user_id="u1", project_id="", ui=ui, session=session)
    mgr = MagicMock()
    mgr.get.side_effect = lambda ws_id: ws if ws_id == "ws-A" else None
    mgr.list_all.return_value = []
    mgr.max_active = 10
    settings = {"audio.tts_model_alias": "voice"}
    app = srv_mod.create_app(
        workstreams=mgr,
        global_queue=queue.Queue(),
        global_listeners=[],
        global_listeners_lock=threading.Lock(),
        skip_permissions=False,
        jwt_secret=_SECRET,
        registry=registry,
        config_store=SimpleNamespace(get=settings.get),
    )
    yield SimpleNamespace(
        registry=registry,
        http=TestClient(app),
        ui=ui,
        session=session,
        client=client,
        settings=settings,
    )


def _bearer(scopes: tuple[str, ...] = ("read", "write"), aud: str = JWT_AUD_SERVER) -> str:
    return create_jwt(
        user_id="u1", scopes=frozenset(scopes), source="test", secret=_SECRET, audience=aud
    )


_PATH = "/v1/api/workstreams/ws-A/voice"


def _wav() -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\0\0" * 1600)
    return out.getvalue()


def test_socket_stages_the_recording_and_speaks(node: Any) -> None:
    headers = {"Authorization": f"Bearer {_bearer()}"}
    with node.http.websocket_connect(_PATH, headers=headers) as sock:
        assert sock.receive_json() == {"type": "ready", "sample_rate": 24000, "video": False}
        assert node.session.voice_connections == 1
        sock.send_bytes(b"RIFF")
        assert sock.receive_json()["type"] == "error"
        sock.send_bytes(_wav())
        heard = sock.receive_json()
        assert heard["type"] == "heard"
        [sent] = heard["attachments"]
        staged = get_attachment_buffer().get(sent["attachment_id"], ws_id="ws-A", user_id="u1")
        assert staged is not None and (staged.kind, staged.content) == ("audio", _wav())
        node.client.audio.transcriptions.create.assert_not_called()
        node.ui.say(type="content", text="[[lang:en]]Hi! ")
        assert sock.receive_json() == {"type": "caption", "text": "Hi!", "language": "en"}
        assert [sock.receive_bytes() for _ in range(3)] == [b"ab", b"cd", b"ef"]
        sock.send_json({"type": "interrupt"})
        assert sock.receive_json() == {"type": "stopped"}
    deadline = time.monotonic() + 5
    while node.session.voice_connections and time.monotonic() < deadline:
        time.sleep(0.01)
    assert node.session.voice_connections == 0
    assert node.ui.listeners == []


@pytest.mark.parametrize(
    ("path", "headers"),
    [
        (_PATH, {}),
        (_PATH, {"Authorization": "Bearer nope"}),
        (_PATH, {"Authorization": f"Bearer {_bearer(('read',))}"}),
        (_PATH, {"Authorization": f"Bearer {_bearer(aud=JWT_AUD_CONSOLE)}"}),
        (_PATH, {"Authorization": f"Bearer {_bearer()}", "Origin": "https://evil.example"}),
        (_PATH, {"Authorization": f"Bearer {_bearer()}", "Origin": "null"}),
        (_PATH.replace("ws-A", "ws-B"), {"Authorization": f"Bearer {_bearer()}"}),
    ],
    ids=["anonymous", "bad-token", "read-only", "wrong-audience", "cross-site", "opaque", "gone"],
)
def test_socket_refuses(node: Any, path: str, headers: dict[str, str]) -> None:
    with (
        pytest.raises(WebSocketDisconnect),
        node.http.websocket_connect(path, headers=headers),
    ):
        pass
    assert node.session.voice_connections == 0


def test_socket_explains_missing_roles(node: Any) -> None:
    node.settings["audio.tts_model_alias"] = ""
    with node.http.websocket_connect(
        _PATH, headers={"Authorization": f"Bearer {_bearer()}"}
    ) as sock:
        message = sock.receive_json()
    assert message["fatal"] is True
    assert "Reading aloud" in message["message"]


@pytest.fixture(scope="module")
def jpeg() -> bytes:
    out = io.BytesIO()
    pytest.importorskip("PIL.Image").new("RGB", (322, 181), "red").save(out, "JPEG")
    return out.getvalue()


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not available")
def test_camera_frames_become_a_clip_beside_the_recording(node: Any, jpeg: bytes) -> None:
    caps = node.registry.get_config("voice").capabilities
    caps["supports_video_input"] = True
    with node.http.websocket_connect(
        _PATH, headers={"Authorization": f"Bearer {_bearer()}"}
    ) as sock:
        assert sock.receive_json()["video"] is True
        for _ in range(3):
            sock.send_bytes(jpeg)
        sock.send_bytes(_wav())
        clip, voice = sock.receive_json()["attachments"]
        # The frames belonged to that recording only.
        sock.send_bytes(_wav())
        assert [a["kind"] for a in sock.receive_json()["attachments"]] == ["audio"]
    assert (clip["kind"], voice["kind"]) == ("video", "audio")
    staged = get_attachment_buffer().get(clip["attachment_id"], ws_id="ws-A", user_id="u1")
    assert staged is not None and staged.content[4:8] == b"ftyp"


def test_camera_is_not_offered_or_used_without_a_model_that_sees(node: Any, jpeg: bytes) -> None:
    with node.http.websocket_connect(
        _PATH, headers={"Authorization": f"Bearer {_bearer()}"}
    ) as sock:
        assert sock.receive_json()["video"] is False
        sock.send_bytes(jpeg)
        sock.send_bytes(_wav())
        assert [a["kind"] for a in sock.receive_json()["attachments"]] == ["audio"]


def test_a_clip_that_fails_does_not_lose_what_was_said(
    node: Any, jpeg: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    node.registry.get_config("voice").capabilities["supports_video_input"] = True
    monkeypatch.setattr(video, "clip_from_jpegs", MagicMock(side_effect=video.ClipError("no")))
    with node.http.websocket_connect(
        _PATH, headers={"Authorization": f"Bearer {_bearer()}"}
    ) as sock:
        sock.receive_json()
        sock.send_bytes(jpeg)
        sock.send_bytes(_wav())
        assert [a["kind"] for a in sock.receive_json()["attachments"]] == ["audio"]


def test_socket_refuses_a_model_that_cannot_hear(node: Any) -> None:
    node.session.model_alias = "deaf"
    with node.http.websocket_connect(
        _PATH, headers={"Authorization": f"Bearer {_bearer()}"}
    ) as sock:
        message = sock.receive_json()
    assert message["fatal"] is True and "cannot hear" in message["message"]


def test_models_you_can_talk_to_follow_the_allow_list(node: Any) -> None:
    def aliases() -> list[str]:
        r = node.http.get("/v1/api/models", headers={"Authorization": f"Bearer {_bearer()}"})
        return r.json()["voice_aliases"]  # type: ignore[no-any-return]

    assert aliases() == ["voice"]
    get_storage().set_user_allowed_models("u1", ["something-else"])
    assert aliases() == []


# -- console relay ------------------------------------------------------------


@pytest.fixture
def upstream() -> Iterator[Any]:
    """A node's voice socket on a real port: echoes, and records the handshake."""
    from websockets.asyncio.server import serve

    seen: dict[str, Any] = {}
    started, loop = threading.Event(), asyncio.new_event_loop()

    async def handler(sock: Any) -> None:
        seen["sock"] = sock
        seen["path"] = sock.request.path
        seen["headers"] = sock.request.headers
        async for data in sock:
            await sock.send(data)
        seen["closed"] = True

    async def run() -> None:
        stop = asyncio.Event()
        seen["stop"] = lambda: loop.call_soon_threadsafe(stop.set)
        async with serve(handler, "127.0.0.1", 0) as server:
            seen["port"] = next(iter(server.sockets)).getsockname()[1]
            started.set()
            await stop.wait()
            # TestClient cancels the relay on exit, sometimes part-way through its
            # closing handshake; the server would wait for the rest of it.
            if "sock" in seen:
                seen["sock"].transport.abort()

    thread = threading.Thread(target=lambda: loop.run_until_complete(run()), daemon=True)
    thread.start()
    assert started.wait(5)
    yield seen
    seen["stop"]()
    thread.join(5)
    loop.close()


@pytest.fixture
def console(upstream: Any) -> TestClient:
    from pebble.console.server import proxy_voice

    app = Starlette(
        routes=[WebSocketRoute("/node/{node_id}/v1/api/workstreams/{ws_id}/voice", proxy_voice)]
    )
    app.state.jwt_secret = _SECRET
    url = f"http://127.0.0.1:{upstream['port']}"
    app.state.collector = SimpleNamespace(
        get_node_detail=lambda node_id: {"server_url": url} if node_id == "n1" else None
    )
    return TestClient(app)


def test_console_relays_both_ways_as_the_user(console: TestClient, upstream: Any) -> None:
    cookie = f"{AUTH_COOKIE_CONSOLE}={_bearer(aud=JWT_AUD_CONSOLE)}"
    headers = {"Cookie": cookie, "Origin": "http://testserver"}
    with console.websocket_connect("/node/n1" + _PATH, headers=headers) as sock:
        sock.send_bytes(b"\x00\x01")
        assert sock.receive_bytes() == b"\x00\x01"
        sock.send_text('{"type":"interrupt"}')
        assert sock.receive_text() == '{"type":"interrupt"}'
    assert upstream["path"] == _PATH
    token = upstream["headers"]["Authorization"].removeprefix("Bearer ")
    assert validate_jwt(token, _SECRET, audience=JWT_AUD_SERVER).user_id == "u1"
    assert "Cookie" not in upstream["headers"]


@pytest.mark.parametrize("case", ["anonymous", "cross-site", "unknown-node"])
def test_console_refuses(console: TestClient, upstream: Any, case: str) -> None:
    headers = {"Cookie": f"{AUTH_COOKIE_CONSOLE}={_bearer(aud=JWT_AUD_CONSOLE)}"}
    if case == "anonymous":
        headers = {}
    if case == "cross-site":
        headers["Origin"] = "https://evil.example"
    node_id = "n2" if case == "unknown-node" else "n1"
    with (
        pytest.raises(WebSocketDisconnect),
        console.websocket_connect(f"/node/{node_id}{_PATH}", headers=headers),
    ):
        pass
    assert "path" not in upstream
