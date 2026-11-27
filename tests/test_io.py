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
    kept = tmp_path / "media/fitcoach/7300000000000000001.mp4"
    kept.parent.mkdir(parents=True)
    kept.write_bytes(b"x")
    found2 = "\n".join(str(p) for p in validate_bundle(tmp_path))
    assert "media/fitcoach" not in found2


def test_slug_safe_folder_falls_back_to_uid_or_unknown() -> None:
    from mkb.paths import note_folder, slug_safe

    assert slug_safe("@Fit.Coach") == "fit.coach"
    assert slug_safe("!!") == ""
    assert note_folder("@FitCoach", "123") == "fitcoach"
    assert note_folder(None, "6890123456789012345") == "6890123456789012345"
    assert note_folder(None, None) == "_unknown"
    assert note_folder("@???", "") == "_unknown"


def test_handle_rename_moves_notes_and_wiki_page(tmp_path: Path) -> None:
    from mkb.kb.render import render_note, render_sidecar
    from mkb.kb.write import KbWriter
    from mkb.paths import relocate_by_uid
    from tests.records import T0, record

    rec = record()
    rec = rec.model_copy(
        update={
            "attribution": rec.attribution.model_copy(
                update={"creator": rec.attribution.creator.model_copy(update={"platform_user_id": "99"})}
            )
        }
    ).roundtrip()
    writer = KbWriter(tmp_path, T0)
    writer.apply([render_note(rec, "fitness"), render_sidecar(rec)])
    wiki = tmp_path / "wiki/creators/fitcoach.md"
    media = tmp_path / "media/fitcoach" / f"{rec.attribution.video_id}.mp4"
    media.parent.mkdir(parents=True)
    media.write_bytes(b"video")
    wiki.parent.mkdir(parents=True)
    wiki.write_text(
        "---\ntype: Creator\ntitle: '@fitcoach'\n---\n\n"
        "<!-- mkb:auto -->\nold auto\n<!-- /mkb:auto -->\n\n## My notes\n\nKeep me.\n"
    )
    old_md = tmp_path / rec.note_relpath()
    assert old_md.is_file()

    changed = relocate_by_uid(tmp_path, {"99": "@newcoach"})
    assert rec.attribution.video_id in changed
    new_side = tmp_path / "notes/newcoach" / f"{rec.attribution.video_id}.json"
    assert new_side.is_file()
    assert not (tmp_path / "notes/fitcoach" / f"{rec.attribution.video_id}.json").exists()
    assert (tmp_path / "wiki/creators/newcoach.md").is_file()
    assert not wiki.exists()
    assert (tmp_path / "media/newcoach" / f"{rec.attribution.video_id}.mp4").read_bytes() == b"video"
    assert not (tmp_path / "media/fitcoach").exists()
    assert "Keep me." in (tmp_path / "wiki/creators/newcoach.md").read_text()
    assert '"handle": "@newcoach"' in new_side.read_text()


def test_handle_rename_is_idempotent(tmp_path: Path) -> None:
    from mkb.kb.render import render_note, render_sidecar
    from mkb.kb.write import KbWriter
    from mkb.paths import relocate_by_uid
    from tests.records import T0, record

    rec = record()
    rec = rec.model_copy(
        update={
            "attribution": rec.attribution.model_copy(
                update={"creator": rec.attribution.creator.model_copy(update={"platform_user_id": "99"})}
            )
        }
    ).roundtrip()
    KbWriter(tmp_path, T0).apply([render_note(rec, "fitness"), render_sidecar(rec)])
    (tmp_path / "wiki/creators").mkdir(parents=True)
    (tmp_path / "wiki/creators/fitcoach.md").write_text("notes\n")
    first = relocate_by_uid(tmp_path, {"99": "@newcoach"})
    assert first
    snap = {str(p.relative_to(tmp_path)): p.read_bytes() for p in sorted(tmp_path.rglob("*")) if p.is_file()}
    second = relocate_by_uid(tmp_path, {"99": "@newcoach"})
    assert second == ()
    again = {str(p.relative_to(tmp_path)): p.read_bytes() for p in sorted(tmp_path.rglob("*")) if p.is_file()}
    assert again == snap


def test_media_store_gets_and_moves_to_current_handle(tmp_path: Path) -> None:
    from mkb.paths import MediaStore

    store = MediaStore(tmp_path)
    old = tmp_path / "media/oldhandle/7300000000000000001.mp4"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"x")
    assert store.find("0") is None
    got = store.get("7300000000000000001", "@FitCoach", "99")
    assert got == tmp_path / "media/fitcoach/7300000000000000001.mp4"
    assert got is not None and got.read_bytes() == b"x"
    assert not old.exists()
    video, images, audio = store.split(got)
    assert video == got and images == () and audio is None


def test_media_store_put_and_drop_frames_leaves_the_video(tmp_path: Path) -> None:
    from mkb.paths import MediaStore

    store = MediaStore(tmp_path)
    video = tmp_path / "src.mp4"
    video.write_bytes(b"vid")
    store.put("@fitcoach", None, "7300000000000000001", video=video)
    f1, f2 = tmp_path / "a.jpg", tmp_path / "b.jpg"
    f1.write_bytes(b"aa")
    f2.write_bytes(b"bb")
    kept = store.put_frames("@fitcoach", None, "7300000000000000001", [f1, f2])
    assert [p.name for p in kept] == ["f0000.jpg", "f0001.jpg"]
    assert store.find_frames("7300000000000000001") is not None
    store.drop_frames("7300000000000000001")
    assert store.find_frames("7300000000000000001") is None
    assert (tmp_path / "media/fitcoach/7300000000000000001.mp4").is_file()


def test_guard_skips_gitignored_media_but_blocks_tracked(tmp_path: Path) -> None:
    import subprocess
    import sys

    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    (tmp_path / ".gitignore").write_text("kbs/**/media/\n*.mp4\n")
    media = tmp_path / "kbs/demo/media/fitcoach/1.mp4"
    media.parent.mkdir(parents=True)
    media.write_bytes(b"x")
    guard = Path(__file__).resolve().parents[1] / "scripts" / "guard.py"

    def run_guard(path: Path) -> int:
        return subprocess.run(
            [sys.executable, str(guard), str(path)], check=False, cwd=tmp_path, capture_output=True
        ).returncode

    assert run_guard(media) == 0
    subprocess.run(["git", "add", "-f", "--", str(media)], cwd=tmp_path, check=True, capture_output=True)
    assert run_guard(media) == 1
