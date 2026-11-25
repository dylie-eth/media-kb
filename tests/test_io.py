"""Filesystem, subprocess, extraction and validation behavior on real files."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from mkb.errors import NetworkError
from mkb.extract.frames import MAX_FRAMES, detect_scenes, plan_times, sample_frames
from mkb.extract.vad import SpeechGater
from mkb.fsutil import Workspace, write_if_changed
from mkb.kb.validate import validate_bundle
from mkb.models import MediaBundle, SceneCut
from mkb.proc import run
from tests.records import record


def test_write_if_changed_reports_only_real_changes(tmp_path: Path) -> None:
    p = tmp_path / "a" / "b.md"
    assert write_if_changed(p, b"x") is True
    mtime = p.stat().st_mtime_ns
    assert write_if_changed(p, b"x") is False and p.stat().st_mtime_ns == mtime
    assert write_if_changed(p, b"y") is True and p.read_bytes() == b"y"
    assert not list(tmp_path.rglob("*.tmp*"))


def test_proc_timeout_kills_the_whole_process_group(tmp_path: Path) -> None:
    marker = tmp_path / "child-alive"
    t0 = time.monotonic()
    with pytest.raises(NetworkError):
        run(["bash", "-c", f"(sleep 3; touch {marker}) & sleep 30"], timeout=0.5)
    assert time.monotonic() - t0 < 5
    time.sleep(3.5)
    assert not marker.exists(), "background child survived the timeout"


@pytest.mark.parametrize(("duration", "scenes"), [(9.0, 1), (60.0, 1), (170.0, 40)])
def test_frame_plan_stays_in_bounds(duration: float, scenes: int) -> None:
    step = duration / scenes
    cuts = [SceneCut(index=i, start_s=i * step, end_s=(i + 1) * step) for i in range(scenes)]
    picks = plan_times(cuts, duration)
    assert 1 <= len(picks) <= MAX_FRAMES
    times = [t for t, _ in picks]
    assert times == sorted(times) and all(0 <= t <= duration for t in times)


def test_vad_gates_tone_and_silence_but_passes_speech(clips: Path, tmp_path: Path) -> None:
    from mkb.extract.audio import extract_audio
    from mkb.models import Discovered

    gater = SpeechGater()
    results = {}
    for vid in ("7300000000000000001", "7300000000000000002", "7300000000000000003"):
        d = Discovered.from_url(
            f"https://www.tiktok.com/@fitcoach/video/{vid}", record().attribution.collections[0]
        )
        assert d is not None
        with Workspace.create(tmp_path, "r", vid) as ws:
            media = MediaBundle(video=clips / f"{vid}.mp4", info=record().meta, tool="test")
            results[vid] = gater.gate(extract_audio(media, ws))
    assert results["7300000000000000001"].has_speech and results["7300000000000000001"].speech_s > 3
    assert not results["7300000000000000002"].has_speech  # 440 Hz tone
    assert not results["7300000000000000003"].has_speech  # no audio stream


def test_scene_detection_and_sampling_on_a_real_clip(clips: Path, tmp_path: Path) -> None:
    video = clips / "7300000000000000002.mp4"
    scenes = detect_scenes(video, 6.0)
    assert scenes and scenes[0].start_s == 0
    with Workspace.create(tmp_path, "r", "k") as ws:
        sampled = sample_frames(MediaBundle(video=video, info=record().meta, tool="test"), ws)
        assert 1 <= len(sampled.frames) <= MAX_FRAMES
        assert all(f.path.exists() and f.path.is_relative_to(ws.path) for f in sampled.frames)
        assert len({f.dhash for f in sampled.frames}) == len(sampled.frames), "near-duplicates dropped"


PLANTED = {
    "empty qmd list": (
        "notes/2025/1.md",
        "---\ntype: Video\ntitle: t\nqmd:\n  metadata:\n    hashtags: []\n---\nx\n",
    ),
    "wikilink": ("wiki/a.md", "---\ntype: Topic\ntitle: t\n---\nsee [[b]]\n"),
    "media file": ("notes/x.mp4", ""),
    "bad citation": (
        "wiki/c.md",
        "---\ntype: Topic\ntitle: t\nsources:\n- id: v1\n  resource: ../notes/nope.md\n---\nx[^v2]\n",
    ),
    "missing type": ("wiki/d.md", "---\ntitle: t\n---\nx\n"),
    "nested metadata": (
        "wiki/e.md",
        "---\ntype: Topic\ntitle: t\nqmd:\n  metadata:\n    a:\n      b: 1\n---\nx\n",
    ),
}


def test_validate_catches_every_planted_problem(tmp_path: Path) -> None:
    (tmp_path / "index.md").write_text("---\nokf_version: '0.3'\ntitle: t\n---\n")
    for rel, text in PLANTED.values():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text)
    found = "\n".join(str(p) for p in validate_bundle(tmp_path))
    for needle in ("empty", "wikilink", "media file", "[^v2]", "missing `type`", "notes/x.mp4"):
        assert needle in found, (needle, found)
    assert "wiki/e.md" in found


def test_legacy_videos_dir_renames_to_notes(tmp_path: Path) -> None:
    from mkb.kb.manifest import read_records
    from mkb.paths import migrate_videos_dir
    from tests.records import variants

    rec = next(iter(variants().values()))
    year = rec.meta.posted_at.year
    folder = tmp_path / "videos" / str(year)
    folder.mkdir(parents=True)
    (folder / f"{rec.attribution.video_id}.json").write_text(rec.model_dump_json())
    assert migrate_videos_dir(tmp_path) is True
    assert (tmp_path / "notes" / str(year) / f"{rec.attribution.video_id}.json").is_file()
    assert not (tmp_path / "videos").exists()
    assert migrate_videos_dir(tmp_path) is False
    got = read_records(tmp_path)
    assert [r.attribution.video_id for r in got] == [rec.attribution.video_id]
    assert rec.note_relpath().startswith("notes/")
