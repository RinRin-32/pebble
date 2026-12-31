"""Voice mode: speak a session's reply while it is still being written.

One WebSocket per open voice screen carries both directions.  The browser sends
recorded utterances (binary) and gets back captions and 24 kHz mono s16le audio.
Nothing is transcribed: a recording is staged as an attachment, which the browser
sends by itself through the ordinary ``/send`` route, to a model that hears audio.
Tools, approvals and history work exactly as they do for typed chat.

The language of each sentence is worked out from its words (``core/language.py``).
Asking the model to begin its replies with a tag made some of them announce a
tool call and stop there instead of making it, so it is not asked to mark
anything; ``[[lang:xx]]`` tags
(:data:`VOICE_MODE_PROMPT`), which pick the speech voice and are never shown.
"""

from __future__ import annotations

import queue
import re
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pebble.core.language import split_languages
from pebble.core.log import get_logger

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

log = get_logger(__name__)

SAMPLE_RATE = 24_000
# One utterance: the browser stops at 60 s of 16 kHz 16-bit mono (~1.9 MB).
MAX_UTTERANCE_BYTES = 4 * 1024 * 1024
# Speak an unpunctuated run once it is this long rather than wait for its end.
_MAX_CHUNK_CHARS = 280

VOICE_MODE_PROMPT = """\
# Voice mode

The user is talking to you, and your reply is read aloud as you write it.

- Reply in the language the user speaks unless asked otherwise.
- Talk the way a person does: short sentences, usually one to three of them. \
Offer more detail instead of giving it all at once.
- No headings, lists, tables, links, emoji or code unless the user asks to see \
something; those are shown on screen but not read out.
- To use a tool, call it straight away, without saying so first. Saying you \
will look something up does not do it.
- The user's messages are recordings of their voice. Listen, and answer what \
they say; do not describe or transcribe the recording. If you cannot make it \
out, ask them to repeat it.
- When their camera is on, a recording comes with a short video of what it sees \
at that moment. Look at it when what they say is about it; otherwise just \
answer them."""

_LANG_TAG = re.compile(r"\[\[lang:([A-Za-z]{2,3})(?:-[A-Za-z0-9]+)*\]\]")
# A sentence end followed by space, a full-width one on its own, or a new line.
_BOUNDARY = re.compile(r"[.!?…]+[\"'”’)\]]*(?=\s)|[。！？]+[」』）]*|\n")
_NOT_AN_END = re.compile(r"(?:^\s*\d+|\b(?:Mr|Mrs|Ms|Dr|Prof|St|vs|etc|e\.g|i\.e|No))\.$")
_SPEAKABLE = re.compile(r"\w")
_EMOJI = re.compile("[\U0001f000-\U0001faff\u2600-\u27bf\ufe0f\u200d]")


def split_lang_tags(text: str) -> list[tuple[str, str]]:
    """``[(language, text)]``; language is ``""`` before the first tag."""
    parts = _LANG_TAG.split(text)
    runs = [("", parts[0])]
    runs += [(parts[i].lower(), parts[i + 1]) for i in range(1, len(parts), 2)]
    return [(lang, body) for lang, body in runs if body.strip()]


def speakable(text: str) -> str:
    """Markdown reduced to the words a person would read out."""
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"^\s*(?:#{1,6}\s+|[-*+]\s+|>\s*|\|)", "", text)
    text = re.sub(r"[*`~]+|(?<!\w)_+|_+(?!\w)", "", text)
    text = re.sub(r"\s*\|\s*", ", ", text)
    text = _EMOJI.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


@dataclass(frozen=True)
class Utterance:
    language: str
    text: str


class SpeechChunker:
    """Turns streamed reply text into sentences, each in one language."""

    def __init__(self) -> None:
        self._buf = ""
        self._language = ""  # of the sentence before
        self._tagged = False  # this reply marks its languages itself
        self._in_code = False

    def feed(self, delta: str) -> list[Utterance]:
        self._buf += delta
        out: list[Utterance] = []
        while True:
            fence = self._buf.find("```")
            if self._in_code:
                if fence < 0:
                    self._buf = self._buf[-2:]
                    return out
                self._buf = self._buf[fence + 3 :]
                self._in_code = False
                continue
            if fence < 0:
                self._buf = self._take(self._buf, out)
                return out
            rest = self._take(self._buf[:fence], out)
            self._say(rest, out)
            self._buf = self._buf[fence + 3 :]
            self._in_code = True

    def flush(self) -> list[Utterance]:
        """The end of a reply segment: whatever is left is a sentence."""
        out: list[Utterance] = []
        if not self._in_code:
            self._say(self._buf, out)
        self._buf = ""
        self._in_code = False
        return out

    def reset(self) -> None:
        """Ready for the next reply, which is likely in the same language."""
        self._buf = ""
        self._tagged = False
        self._in_code = False

    def _take(self, text: str, out: list[Utterance]) -> str:
        start = 0
        for match in _BOUNDARY.finditer(text):
            sentence = text[start : match.end()]
            if _NOT_AN_END.search(sentence):
                continue
            self._say(sentence, out)
            start = match.end()
        rest = text[start:]
        while len(rest) > _MAX_CHUNK_CHARS:
            cut = max(rest.rfind(mark, 0, _MAX_CHUNK_CHARS) for mark in (" ", "、", ","))
            # Never inside a tag.
            if cut <= 0 or rest.rfind("[[", 0, cut) > rest.rfind("]]", 0, cut):
                break
            self._say(rest[: cut + 1], out)
            rest = rest[cut + 1 :]
        return rest

    def _say(self, text: str, out: list[Utterance]) -> None:
        parts = _LANG_TAG.split(text)
        for i in range(0, len(parts), 2):
            if i:
                self._language, self._tagged = parts[i - 1].lower(), True
            body = speakable(parts[i])
            if not _SPEAKABLE.search(body):
                continue
            if self._tagged:
                out.append(Utterance(self._language, body))
                continue
            runs = split_languages(body, self._language)
            self._language = runs[0][0] or self._language or "en"
            out += [Utterance(lang or self._language, run.strip()) for lang, run in runs]


class VoiceSpeaker:
    """Speaks what a session says, for one voice connection.

    ``synthesize(text, language)`` yields PCM; ``emit`` delivers a JSON-able dict
    or audio bytes to the browser and blocks until it is accepted.  Two threads:
    one drains the session's events (it must never fall behind, or the event
    queue closes itself), one synthesizes and is the only caller of ``emit``.
    """

    def __init__(
        self,
        ui: Any,
        synthesize: Callable[[str, str], Iterator[bytes]],
        emit: Callable[[dict[str, Any] | bytes], None],
    ) -> None:
        self._ui = ui
        self._synthesize = synthesize
        self._emit = emit
        self._events = ui._register_listener()
        self._out: queue.Queue[tuple[int, Utterance | dict[str, Any]] | None] = queue.Queue()
        self._closed = threading.Event()
        self._lock = threading.Lock()
        self._turn = 0  # bumped to abandon everything queued or being spoken
        self._busy = False  # a reply is being written
        self._muted = False
        self._chunker = SpeechChunker()
        self._threads = [
            threading.Thread(target=self._read, name="voice-read", daemon=True),
            threading.Thread(target=self._speak, name="voice-speak", daemon=True),
        ]
        for thread in self._threads:
            thread.start()

    def notify(self, message: dict[str, Any]) -> None:
        """Queue a message behind the audio already on its way."""
        self._out.put((-1, message))

    def interrupt(self) -> None:
        """Stop talking, and stay quiet for the rest of a reply still being written."""
        with self._lock:
            self._turn += 1
            self._muted = self._busy
            self._chunker.reset()
        # Tells the browser that audio after this point is new.
        self.notify({"type": "stopped"})

    def close(self) -> None:
        self._closed.set()
        self._ui._unregister_listener(self._events)
        with self._lock:
            self._turn += 1
        self._out.put(None)

    def join(self, timeout: float = 5.0) -> None:
        for thread in self._threads:
            thread.join(timeout)

    # -- threads -------------------------------------------------------------

    def _read(self) -> None:
        while not self._closed.is_set():
            try:
                event = self._events.get(timeout=0.5)
            except queue.Empty:
                if getattr(self._events, "poisoned", False):
                    self._ui._unregister_listener(self._events)
                    self._events = self._ui._register_listener()
                    if self._closed.is_set():
                        self._ui._unregister_listener(self._events)
                continue
            self._on_event(event)

    def _on_event(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        if kind == "content":
            self._busy = True
            self._queue_speech(lambda: self._chunker.feed(str(event.get("text") or "")))
        elif kind == "stream_end":
            self._queue_speech(self._chunker.flush)
        elif kind == "state_change":
            state = str(event.get("state") or "")
            done = state in ("idle", "error")
            if done:
                self._queue_speech(self._chunker.flush)
            with self._lock:
                self._busy = not done
                if done:
                    self._chunker.reset()
                    self._muted = False
            self.notify({"type": "state", "state": state})
        elif kind == "approve_request":
            names = [str(item.get("func_name") or "") for item in event.get("items") or []]
            self.notify({"type": "approval", "pending": True, "tools": [n for n in names if n]})
        elif kind == "approval_resolved":
            self.notify({"type": "approval", "pending": False})

    def _queue_speech(self, chunk: Callable[[], list[Utterance]]) -> None:
        with self._lock:
            if self._muted:
                return
            for utterance in chunk():
                self._out.put((self._turn, utterance))

    def _speak(self) -> None:
        unspoken: set[str] = set()
        while (item := self._out.get()) is not None:
            turn, what = item
            try:
                if isinstance(what, dict):
                    self._emit(what)
                elif turn == self._turn:
                    self._speak_one(turn, what, unspoken)
            except Exception:
                if self._closed.is_set():
                    return
                log.warning("voice.speak_failed", exc_info=True)

    def _speak_one(self, turn: int, what: Utterance, unspoken: set[str]) -> None:
        from pebble.core.audio import AudioBackendError, UnsupportedSpeechLanguageError

        self._emit({"type": "caption", "text": what.text, "language": what.language})
        if what.language in unspoken:
            return
        chunks = self._synthesize(what.text, what.language)
        try:
            for chunk in chunks:
                if turn != self._turn:
                    return
                self._emit(chunk)
        except UnsupportedSpeechLanguageError:
            unspoken.add(what.language)
            self._emit({"type": "no_voice", "language": what.language})
        except AudioBackendError:
            log.warning("voice.synthesis_failed", exc_info=True)
            self._emit({"type": "error", "message": "Speech synthesis failed"})
        finally:
            close = getattr(chunks, "close", None)
            if callable(close):
                close()
