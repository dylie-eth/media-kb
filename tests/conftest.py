from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from mkb.runtime import net
from mkb.testing.fakes import FAKE


@pytest.fixture(autouse=True)
def _fast_and_clean(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[None]:
    monkeypatch.setattr(net, "MAX_WAIT_S", 0.0)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path_factory.mktemp("xdg-config")))
    for var in ("MKB_LLM__SUMMARY", "MKB_LLM__VISION", "MKB_LLM__WIKI", "MKB_OPENROUTER_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    FAKE.reset()
    from mkb.core.config import Settings

    Settings.toml_path = None  # a failed load_settings in an earlier test must not leak its file
    if request.node.get_closest_marker("ocr") is None:
        from mkb.extract import frames

        monkeypatch.setattr(
            frames, "_engine", lambda: lambda img: []
        )  # RapidOCR only where OCR is under test
    yield
    FAKE.reset()


def _ff(*args: str) -> None:
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *args], check=True)


def _has_flite() -> bool:
    out = subprocess.run(
        ["ffmpeg", "-hide_banner", "-filters"], check=False, capture_output=True, text=True
    ).stdout
    return " flite " in out


SPEECH = "Creatine is one of the most studied supplements. Take five grams every day with water."


@pytest.fixture(scope="session")
def clips(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Three generated clips: speech + overlay text, tone only (no speech), and no audio track."""
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not installed")
    if not _has_flite():
        pytest.skip("ffmpeg built without libflite (speech clip)")
    d = tmp_path_factory.mktemp("clips")
    speech = d / "speech.wav"
    _ff("-f", "lavfi", "-i", f"flite=text='{SPEECH}':voice=slt", "-ar", "16000", str(speech))
    v1, v2, v3 = (d / f"730000000000000000{i}.mp4" for i in (1, 2, 3))
    _ff(
        "-f",
        "lavfi",
        "-i",
        "testsrc=size=320x568:rate=25:duration=9",
        "-i",
        str(speech),
        "-vf",
        "drawtext=text='5G DAILY':fontsize=36:x=40:y=60:fontcolor=white:box=1:boxcolor=black",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-t",
        "9",
        str(v1),
    )
    _ff(
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=320x568:rate=25:duration=6",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:duration=6",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        str(v2),
    )
    _ff(
        "-f",
        "lavfi",
        "-i",
        "smptebars=size=320x568:rate=25:duration=5",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-an",
        str(v3),
    )
    speech.unlink()
    infos = {
        v1: {
            "uploader": "fitcoach",
            "timestamp": 1735689600,
            "description": "Creatine basics #creatine #gym",
            "like_count": 1200,
            "view_count": 50000,
        },
        v2: {
            "uploader": "liftlab",
            "timestamp": 1738368000,
            "description": "Tone test #gym",
            "like_count": 5,
        },
        v3: {"uploader": "fitcoach", "timestamp": 1740787200, "description": "Bars #creatine"},
    }
    for v, info in infos.items():
        info |= {"id": v.stem, "webpage_url": f"https://www.tiktok.com/@{info['uploader']}/video/{v.stem}"}
        v.with_suffix(".info.json").write_text(json.dumps(info))
    return d


TOML = """
[project]
kbs_dir = "kbs"
state_dir = "state"
tmp_dir = "tmp"

[llm]
vision = "local"
summary = "local"
wiki = "local"
summarize = true

[ratelimit]
download_gap_s = [0, 0.01]
breaker_threshold = 3
max_attempts = 2

[kbs.demo]
title = "Demo KB"
description = "Generated fixture clips about creatine."
sources = [{{ id = "clips", kind = "local-files", path = "{clips}" }}]

[kbs.remote]
title = "Remote KB"
sources = [{{ id = "favs", kind = "collection", url = "https://www.tiktok.com/@me/collection/favs-7300000000000000000" }}]
"""


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clips: Path) -> Path:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "mkb.toml").write_text(TOML.format(clips=clips))
    return tmp_path
