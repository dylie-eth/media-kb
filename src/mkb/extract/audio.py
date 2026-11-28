"""ffmpeg/ffprobe helpers: 16 kHz mono WAV and media probing."""

from __future__ import annotations

import json
from pathlib import Path

from mkb.core.fsutil import Workspace
from mkb.core.models import MediaBundle
from mkb.runtime.proc import run


def probe_duration(path: Path) -> float | None:
    out = run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", str(path)], timeout=60
    ).stdout
    dur = json.loads(out or "{}").get("format", {}).get("duration")
    return float(dur) if dur else None


def has_audio_stream(path: Path) -> bool:
    out = run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "a",
            "-show_entries",
            "stream=index",
            "-of",
            "csv=p=0",
            str(path),
        ],
        timeout=60,
    ).stdout
    return bool(out.strip())


def extract_audio(media: MediaBundle, ws: Workspace) -> Path | None:
    """audio.wav (16 kHz mono) from the video or a photo post's soundtrack; None when there is no audio."""
    src = media.video or media.audio_src
    if src is None or not has_audio_stream(src):
        return None
    out = ws.file("audio.wav")
    run(
        [
            "ffmpeg",
            "-nostdin",
            "-y",
            "-v",
            "error",
            "-i",
            str(src),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            str(out),
        ],
        timeout=300,
    )
    return out
