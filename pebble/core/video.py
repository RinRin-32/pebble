"""Camera clips: still frames from the browser joined into one short MP4."""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

from pebble.core.env import scrubbed_env

# One frame a second, which is how omni models such as MiniCPM-o watch video.
FRAMES_PER_SECOND = 1
MAX_FRAMES = 8
MAX_FRAME_BYTES = 1024 * 1024
_MAX_SIDE = 640
_TIMEOUT_S = 20


class ClipError(RuntimeError):
    """The frames could not be made into a video."""


def clip_from_jpegs(frames: list[bytes]) -> bytes:
    """Encode JPEG frames, oldest first, as an H.264 MP4."""
    # Never enlarged; H.264 needs even sides.
    scale = (
        f"scale=w='min({_MAX_SIDE},iw)':h='min({_MAX_SIDE},ih)'"
        ":force_original_aspect_ratio=decrease:force_divisible_by=2"
    )
    # A plain MP4 needs a seekable output, so not a pipe.
    with tempfile.TemporaryDirectory(prefix="pebble-clip-") as tmp:
        out = Path(tmp) / "clip.mp4"
        command = ["ffmpeg", "-hide_banner", "-loglevel", "error"]
        command += ["-protocol_whitelist", "pipe", "-f", "mjpeg"]
        command += ["-framerate", str(FRAMES_PER_SECOND), "-i", "pipe:0"]
        command += ["-frames:v", str(MAX_FRAMES), "-vf", scale, "-threads", "2"]
        command += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "24"]
        command += ["-pix_fmt", "yuv420p", "-movflags", "+faststart", f"file:{out}"]
        try:
            proc = subprocess.run(
                command,
                input=b"".join(frames),
                capture_output=True,
                timeout=_TIMEOUT_S,
                env=scrubbed_env(),
            )
        except FileNotFoundError as exc:
            raise ClipError("ffmpeg is not installed") from exc
        except subprocess.TimeoutExpired as exc:
            raise ClipError("ffmpeg timed out") from exc
        if proc.returncode != 0 or not out.exists():
            raise ClipError(proc.stderr.decode("utf-8", "replace").strip()[-200:] or "no output")
        return out.read_bytes()
