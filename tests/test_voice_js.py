"""Voice mode's browser half: speech detection, WAV encoding and tag hiding."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.test_renderer_js import _render

_SHARED = Path(__file__).resolve().parent.parent / "pebble/shared_static"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not available")


def _run(tmp_path: Path, script: str) -> Any:
    module = tmp_path / "voice.mjs"
    shutil.copy(_SHARED / "agent_name.js", tmp_path)
    (tmp_path / "package.json").write_text('{"type":"module"}')
    module.write_text((_SHARED / "voice.js").read_text(encoding="utf-8"), encoding="utf-8")
    code = f"import * as v from {json.dumps(module.as_uri())};\n{script}"
    result = subprocess.run(
        ["node", "--input-type=module", "-e", code],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return json.loads(result.stdout)


def test_frames_that_go_with_an_utterance(tmp_path: Path) -> None:
    script = """
const kept = [1000, 2000, 3000, 4000, 5000, 6000].map((at) => ({ at }));
console.log(JSON.stringify(v.framesFor(kept, 6000).map((f) => f.at)));
"""
    # From a little before the first word, so "what is this?" has its subject.
    assert _run(tmp_path, script) == [3000, 4000, 5000, 6000]


# [loudness, milliseconds] runs through the detector -> the events it raised.
_DETECT = """
const d = new v.SpeechDetector();
const events = [];
let at = 0;
for (const [rms, ms, playing] of %s) {
  for (let t = 0; t < ms; t += 20) {
    at += 20;
    const e = d.push(rms, 20, playing);
    if (e) events.push([e, at]);
  }
}
console.log(JSON.stringify(events));
"""


@pytest.mark.parametrize(
    ("runs", "expected"),
    [
        ([[0.002, 500, False], [0.1, 1000, False], [0.002, 1000, False]], ["start", "end"]),
        # A pause for breath does not end the sentence.
        (
            [[0.1, 600, False], [0.002, 500, False], [0.1, 600, False], [0.002, 900, False]],
            ["start", "end"],
        ),
        # A click is noticed, then thrown away.
        ([[0.002, 200, False], [0.2, 100, False], [0.002, 900, False]], ["start", "cancel"]),
        # The reply's echo is quieter than talking over it.
        ([[0.015, 2000, True]], []),
        ([[0.1, 500, True], [0.002, 900, True]], ["start", "end"]),
        # ...and speech has gaps between its syllables.
        ([[0.1, 60, True], [0.005, 80, True]] * 6 + [[0.002, 900, True]], ["start", "end"]),
        # Nobody talks for more than a minute without the turn being sent.
        ([[0.1, 60060, False]], ["start", "end"]),
    ],
)
def test_speech_detector(tmp_path: Path, runs: list[Any], expected: list[str]) -> None:
    assert [e for e, _ in _run(tmp_path, _DETECT % json.dumps(runs))] == expected


def test_steady_noise_stops_counting_as_speech(tmp_path: Path) -> None:
    events = _run(tmp_path, _DETECT % json.dumps([[0.011, 5000, False], [0.02, 3000, False]]))
    assert events == []


def test_encode_wav(tmp_path: Path) -> None:
    raw = bytes(
        _run(
            tmp_path,
            "const b = v.encodeWav([new Float32Array([0, 1]), new Float32Array([-2])], 16000);"
            "console.log(JSON.stringify([...new Uint8Array(b)]));",
        )
    )
    import io
    import wave

    with wave.open(io.BytesIO(raw)) as clip:
        assert (clip.getframerate(), clip.getnchannels(), clip.getsampwidth()) == (16000, 1, 2)
        assert clip.readframes(9) == b"\x00\x00\xff\x7f\x01\x80"


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("[[lang:en]]Hi [[lang:ja]]ねこ", "Hi ねこ"),
        ("Hi [[lang:zh-TW]]there", "Hi there"),
        *[("Hi" + "[[lang:ja]]"[:n], "Hi") for n in range(2, 11)],
        ("a [[link]] b[1]", "a [[link]] b[1]"),
    ],
)
def test_language_tags_are_never_shown(text: str, shown: str) -> None:
    assert _render(text) == f"<p>{shown}</p>"
