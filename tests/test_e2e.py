"""End-to-end on generated clips: real ffmpeg, Silero VAD, frame selection, rendering, wiki and validation;
fake STT and LLM (MLX cannot run on Linux). Plus run-loop behavior: resume, gaps, budget, breaker, errors."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from mkb.core.config import Settings, load_secrets, load_settings
from mkb.core.errors import NetworkError, RateLimited, Unavailable
from mkb.core.fsutil import split_frontmatter
from mkb.core.models import CollectionRef, Discovered, VideoRecord
from mkb.core.status import Status
from mkb.core.types import Gap, Order, utcnow
from mkb.kb.manifest import read_manifest, read_records
from mkb.kb.validate import validate_bundle
from mkb.pipeline.run import Providers, RunOptions, rebuild_state, requeue, run_kb
from mkb.state.store import StateStore
from mkb.testing.fakes import FAKE, FAKES

OPTS = RunOptions(index=False)


def _settings() -> Settings:
    return load_settings(Path("mkb.toml"))


def _run(kb: str = "demo", opts: RunOptions = OPTS):
    return run_kb(kb, _settings(), load_secrets(), opts, overrides=FAKES)


def _snapshot(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_full_run_builds_a_valid_kb(project: Path) -> None:
    report = _run()
    assert report.counts == {"done": 3} and report.discovered == 3
    kb = project / "kbs" / "demo"
    assert validate_bundle(kb) == []
    recs = {r.attribution.video_id: r for r in read_records(kb)}
    speech, tone, silent = (recs[f"730000000000000000{i}"] for i in (1, 2, 3))
    assert speech.transcript.source == "stt" and speech.transcript.speech_s and speech.transcript.speech_s > 3
    assert tone.transcript.skipped_reason == "no_speech"  # VAD gate: STT never ran on the tone
    assert silent.transcript.skipped_reason == "no_audio"
    stt_calls = [c for c in FAKE.calls if c.startswith("transcribe:")]
    assert len(stt_calls) == 1
    assert all(r.summary is not None and not r.gaps() for r in recs.values())
    assert speech.frames and speech.observations is not None
    # the product: a readable note with timeline, citations and qmd metadata
    fm, body = split_frontmatter((kb / speech.note_relpath()).read_text())
    assert fm["type"] == "Video" and fm["qmd"]["metadata"]["creator"] == "@fitcoach"
    assert fm["x-mkb-source"]["creator"]["profile_url"] == "https://www.tiktok.com/@fitcoach"
    assert "## Timeline" in body and "[^v7300000000000000001]" in body
    assert "## Description" in body and "[profile](https://www.tiktok.com/@fitcoach)" in body
    # wiki: topic pages exist for shared topics, creator pages for every creator
    assert (kb / "wiki/topics/creatine.md").exists() and (kb / "wiki/creators/liftlab.md").exists()
    assert (kb / "notes/index.md").is_file() and (kb / "wiki/topics/index.md").is_file()
    assert (kb / "wiki/creators/index.md").is_file() and (kb / "wiki/syntheses/index.md").is_file()
    assert speech.note_relpath().startswith("notes/")
    assert len(read_manifest(kb)) == 3
    # tmp is cleared; videos stay under media/ (gitignored)
    assert not any((project / "tmp").rglob("*.*"))
    kept = sorted(p.relative_to(kb).as_posix() for p in (kb / "media").rglob("*.mp4"))
    assert kept == [
        "media/fitcoach/7300000000000000001.mp4",
        "media/fitcoach/7300000000000000003.mp4",
        "media/liftlab/7300000000000000002.mp4",
    ]
    assert not [
        p for p in kb.rglob("*") if p.suffix in {".wav", ".jpg", ".m4a"} and "media/" not in p.as_posix()
    ]


def test_rerun_and_fresh_state_are_byte_identical(project: Path) -> None:
    _run()
    before = _snapshot(project / "kbs")
    again = _run()
    assert again.changed_files == 0 and _snapshot(project / "kbs") == before
    # new machine: state lost, sidecars committed -> adoption, no downloads, same bytes
    for p in (project / "state").iterdir():
        p.unlink()
    FAKE.calls.clear()
    adopted = _run()
    assert adopted.counts == {"done": 3} and adopted.changed_files == 0
    assert not [c for c in FAKE.calls if c.startswith(("transcribe", "llm"))]
    assert _snapshot(project / "kbs") == before


def test_state_rebuild_from_sidecars(project: Path) -> None:
    _run()
    for p in (project / "state").iterdir():
        p.unlink()
    assert rebuild_state("demo", _settings()) == 3
    store = StateStore(project / "state" / "mkb.db")
    assert store.counts("demo") == {"done": 3}
    store.close()


def test_summary_failure_is_a_gap_and_retry_fills_it_without_downloading(project: Path) -> None:
    FAKE.llm_fail = {"summary"}
    _run()
    kb = project / "kbs" / "demo"
    recs = read_records(kb)
    assert all(Gap.SUMMARY in r.gaps() for r in recs if r.transcript.source == "stt")
    assert validate_bundle(kb) == []
    FAKE.llm_fail = set()
    FAKE.calls.clear()
    assert requeue("demo", _settings(), statuses=[Status.DONE], gaps_only=True) >= 1
    _run()
    assert not any(r.gaps() for r in read_records(kb))
    assert not [c for c in FAKE.calls if c.startswith(("fetch", "transcribe"))]


def test_prompt_change_reruns_only_the_summary(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _run()
    original = Providers.fingerprints

    def bumped(self: Providers) -> dict[str, str]:
        return {**original(self), "summary": "99999999"}

    monkeypatch.setattr(Providers, "fingerprints", bumped)
    requeue("demo", _settings(), statuses=[Status.DONE])
    FAKE.calls.clear()
    _run()
    assert [c for c in FAKE.calls if c == "llm:summary"]
    assert not [c for c in FAKE.calls if c.startswith(("transcribe", "llm:observe"))]
    assert all(
        r.provenance.fingerprints["summary"] == "99999999" for r in read_records(project / "kbs" / "demo")
    )


def test_frames_bump_reruns_visual_and_summary_only_where_the_frame_set_changed(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mkb.extract import frames as frames_mod

    _run()
    kb = project / "kbs" / "demo"
    before = {r.key: r for r in read_records(kb)}
    original_fps, original_sample = Providers.fingerprints, frames_mod.sample_frames
    changed = "tiktok:7300000000000000001"

    def bumped(self: Providers) -> dict[str, str]:
        return {**original_fps(self), "frames": "f2f2f2f2"}

    def sample(media, ws, cfg):  # type: ignore[no-untyped-def]
        s = original_sample(media, ws, cfg)
        if media.video is not None and media.video.stem == changed.split(":")[1]:
            return s.model_copy(update={"frames": s.frames[:-1]})
        return s

    monkeypatch.setattr(Providers, "fingerprints", bumped)
    monkeypatch.setattr(frames_mod, "sample_frames", sample)
    requeue("demo", _settings(), statuses=[Status.DONE])
    FAKE.calls.clear()
    _run(opts=RunOptions(collect=False, index=False, command="reprocess"))
    after = {r.key: r for r in read_records(kb)}
    assert all(r.provenance.fingerprints["frames"] == "f2f2f2f2" for r in after.values())
    assert not [c for c in FAKE.calls if c.startswith(("fetch", "transcribe"))]
    assert FAKE.calls.count("llm:summary") == 1
    assert len(after[changed].frames) == len(before[changed].frames) - 1
    for key in after.keys() - {changed}:
        assert after[key].observations == before[key].observations
        assert after[key].summary == before[key].summary
    assert validate_bundle(kb) == []


def test_budget_cap_stops_the_run_and_leaves_the_rest_pending(project: Path) -> None:
    FAKE.cost_per_call = 1.0
    s = _settings().model_copy(update={"llm": _settings().llm.model_copy(update={"max_usd_per_run": 1.5})})
    report = run_kb("demo", s, load_secrets(), RunOptions(index=False, wiki_llm=False), overrides=FAKES)
    assert report.budget_exceeded
    assert report.counts.get("pending", 0) >= 1


def test_kept_media_is_reused_when_notes_are_gone(project: Path) -> None:
    _run()
    kb = project / "kbs" / "demo"
    kept = {p.name: p.read_bytes() for p in (kb / "media").rglob("*.mp4")}
    assert len(kept) == 3
    for p in list(kb.rglob("*")):
        if "notes" in p.parts and p.suffix in {".md", ".json"} and p.name != "index.md":
            p.unlink()
    requeue("demo", _settings(), statuses=[Status.DONE])
    FAKE.calls.clear()
    again = _run()
    assert again.counts == {"done": 3}
    assert not [c for c in FAKE.calls if c.startswith("fetch")]
    assert [c for c in FAKE.calls if c.startswith("transcribe")]
    assert (kb / "notes/fitcoach/7300000000000000001.md").is_file()
    assert validate_bundle(kb) == []
    assert {p.name: p.read_bytes() for p in (kb / "media").rglob("*.mp4")} == kept


def test_reprocess_force_reruns_from_kept_media(project: Path) -> None:
    _run()
    requeue("demo", _settings(), statuses=[Status.DONE])
    FAKE.calls.clear()
    report = run_kb(
        "demo",
        _settings(),
        load_secrets(),
        RunOptions(collect=False, index=False, command="reprocess", force=True),
        overrides=FAKES,
    )
    assert report.counts == {"done": 3}
    assert not [c for c in FAKE.calls if c.startswith("fetch")]
    assert [c for c in FAKE.calls if c.startswith("transcribe")]
    assert [c for c in FAKE.calls if c == "llm:summary"]


def test_summarize_off_leaves_a_gap_and_put_fills_it(project: Path) -> None:
    import json

    from mkb.kb.render import timeline_of
    from mkb.pipeline.fill import pending, put
    from mkb.testing.fakes import FakeLlm

    s = _settings().model_copy(update={"llm": _settings().llm.model_copy(update={"summarize": False})})
    run_kb("demo", s, load_secrets(), OPTS, overrides=FAKES)
    assert not [c for c in FAKE.calls if c == "llm:summary"]
    recs = {r.attribution.video_id: r for r in read_records(project / "kbs" / "demo")}
    speech = recs["7300000000000000001"]
    assert speech.summary is None and Gap.SUMMARY in speech.gaps()
    note = (project / "kbs" / "demo" / speech.note_relpath()).read_text()
    assert "Not available yet (summary gap)" in note
    payload = pending("demo", s, "summary")
    assert payload["system"] and payload["schema"]["title"] == "VideoSummary"
    item = next(i for i in payload["items"] if i["video_id"] == speech.attribution.video_id)
    assert item["user"] and item["note_path"] == speech.note_relpath()
    assert item["creator_profile_url"] == "https://www.tiktok.com/@fitcoach"
    assert "profile: https://www.tiktok.com/@fitcoach" in item["user"]
    raw = json.dumps(FakeLlm(s, load_secrets())._summary(None, {"timeline": timeline_of(speech)}))  # type: ignore[arg-type]
    put("demo", s, load_secrets(), "summary", speech.attribution.video_id, raw)
    filled = {r.attribution.video_id: r for r in read_records(project / "kbs" / "demo")}[
        "7300000000000000001"
    ]
    assert filled.summary is not None and Gap.SUMMARY not in filled.gaps()
    assert "fill-put" in (
        filled.provenance.tools.get("summary").name if filled.provenance.tools.get("summary") else ""
    )
    body = (project / "kbs" / "demo" / filled.note_relpath()).read_text()
    assert filled.summary.title in body and "Not available yet (summary gap)" not in body


def test_external_vision_keeps_frames_and_fill_order(project: Path) -> None:
    import json

    from mkb.core.paths import MediaStore
    from mkb.kb.render import timeline_of
    from mkb.pipeline.fill import pending, put
    from mkb.testing.fakes import FakeLlm

    s = _settings().model_copy(
        update={"llm": _settings().llm.model_copy(update={"summarize": False, "vision": "external"})}
    )
    run_kb("demo", s, load_secrets(), OPTS, overrides=FAKES)
    assert not [c for c in FAKE.calls if c.startswith("llm:")]
    recs = {r.attribution.video_id: r for r in read_records(project / "kbs" / "demo")}
    speech = recs["7300000000000000001"]
    assert Gap.VISUAL in speech.gaps() and Gap.SUMMARY in speech.gaps()
    store = MediaStore(project / "kbs" / "demo")
    assert store.find_frames(speech.attribution.video_id) is not None
    assert pending("demo", s, "summary")["items"] == []  # visuals first
    vis = pending("demo", s, "visual")
    item = next(i for i in vis["items"] if i["video_id"] == speech.attribution.video_id)
    assert item["frames"] and Path(item["frames"][0]["path"]).is_file()
    raw = json.dumps(
        {
            "frames": [
                {
                    "t": f["t"],
                    "scene": f["scene"],
                    "description": f"A person talks at {f['t']:.0f}s.",
                    "on_screen_text": ["5G DAILY"],
                }
                for f in item["frames"]
            ]
        }
    )
    put("demo", s, load_secrets(), "visual", speech.attribution.video_id, raw)
    assert store.find_frames(speech.attribution.video_id) is None
    filled = {r.attribution.video_id: r for r in read_records(project / "kbs" / "demo")}[
        "7300000000000000001"
    ]
    assert filled.observations is not None and Gap.VISUAL not in filled.gaps()
    assert Gap.SUMMARY in filled.gaps()
    body = (project / "kbs" / "demo" / filled.note_relpath()).read_text()
    assert "A person talks" in body or "5G DAILY" in body
    summ = pending("demo", s, "summary")
    assert any(i["video_id"] == speech.attribution.video_id for i in summ["items"])
    raw_s = json.dumps(FakeLlm(s, load_secrets())._summary(None, {"timeline": timeline_of(filled)}))  # type: ignore[arg-type]
    put("demo", s, load_secrets(), "summary", speech.attribution.video_id, raw_s)
    done = {r.attribution.video_id: r for r in read_records(project / "kbs" / "demo")}["7300000000000000001"]
    assert done.summary is not None and not done.gaps()


def test_local_photo_album_is_a_slideshow(project: Path, clips: Path) -> None:
    """A `<id>/` folder of images plus soundtrack is one photo post; each image is a frame."""
    import json
    import subprocess

    from mkb.core.paths import MediaStore
    from mkb.pipeline.fill import pending, put

    photos = project / "photos"
    album = photos / "7300000000000000009"
    album.mkdir(parents=True)
    video = clips / "7300000000000000001.mp4"
    if not video.is_file():
        pytest.skip("speech clip missing")
    subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(video),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            str(album / "audio.wav"),
        ],
        check=True,
    )
    for i in range(3):
        subprocess.run(
            [
                "ffmpeg",
                "-loglevel",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "color=c=blue:s=320x400:d=0.04",
                "-vf",
                f"drawtext=text='SLIDE {i + 1}':fontsize=28:x=40:y=80:fontcolor=white",
                str(album / f"{i:03d}.jpg"),
            ],
            check=True,
        )
    (photos / "7300000000000000009.info.json").write_text(
        json.dumps({"id": "7300000000000000009", "uploader": "fitcoach", "title": "slides"})
    )
    Path("mkb.toml").write_text(
        Path("mkb.toml").read_text()
        + f"""
[kbs.photos]
title = "Photos"
description = "Slideshow fixture."
sources = [{{ id = "albums", kind = "local-files", path = "{photos}" }}]
"""
    )
    s = _settings().model_copy(
        update={"llm": _settings().llm.model_copy(update={"summarize": False, "vision": "external"})}
    )
    run_kb("photos", s, load_secrets(), OPTS, overrides=FAKES)
    recs = {r.attribution.video_id: r for r in read_records(project / "kbs" / "photos")}
    photo = recs["7300000000000000009"]
    assert photo.meta.kind == "photo" and len(photo.frames) == 3
    assert [f.t_s for f in photo.frames] == [0.0, 1.0, 2.0]
    assert photo.transcript.source == "stt" and photo.transcript.kept
    vis = pending("photos", s, "visual")
    item = next(i for i in vis["items"] if i["video_id"] == "7300000000000000009")
    assert len(item["frames"]) == 3
    raw = json.dumps(
        {
            "frames": [
                {
                    "t": f["t"],
                    "scene": f["scene"],
                    "description": f"Slide {i + 1} shows a label.",
                    "on_screen_text": [f"SLIDE {i + 1}"],
                }
                for i, f in enumerate(item["frames"])
            ]
        }
    )
    put("photos", s, load_secrets(), "visual", "7300000000000000009", raw)
    media = MediaStore(project / "kbs" / "photos")
    assert media.find_frames("7300000000000000009") is None
    root = media.find("7300000000000000009")
    assert root is not None and root.is_dir()
    assert len(list(root.glob("*.jpg"))) == 3
    filled = {r.attribution.video_id: r for r in read_records(project / "kbs" / "photos")}[
        "7300000000000000009"
    ]
    body = (project / "kbs" / "photos" / filled.note_relpath()).read_text()
    assert filled.observations is not None and "SLIDE 1" in body
    summ = pending("photos", s, "summary")
    item_s = next(i for i in summ["items"] if i["video_id"] == "7300000000000000009")
    assert "SLIDE 1" in item_s["user"] or "Slide 1" in item_s["user"]


# ---------------------------------------------------------------- remote-style sources (fake collector)


def _remote(n: int, clips: Path) -> list[Discovered]:
    ref = CollectionRef(kb="remote", source_id="favs", source_kind="collection", discovered_via="fake")
    clip = clips / "7300000000000000001.mp4"
    out = []
    for i in range(n):
        d = Discovered.from_url(f"https://www.tiktok.com/@coach/video/{7400000000000000000 + i}", ref)
        assert d is not None
        out.append(d.model_copy(update={"local_path": clip}))
    return out


def test_breaker_stops_after_consecutive_rate_limits(project: Path, clips: Path) -> None:
    FAKE.discovered = _remote(8, clips)
    FAKE.fail = {d.video_id: RateLimited("HTTP Error 429") for d in FAKE.discovered}
    report = _run("remote")
    assert report.breaker_tripped
    fetches = [c for c in FAKE.calls if c.startswith("fetch:")]
    assert len(fetches) == 3  # threshold 3, one IO lane: no fourth request after the trip
    assert report.counts.get("dead", 0) == 0 and report.counts.get("pending", 0) >= 5


def test_error_classes_route_items(project: Path, clips: Path) -> None:
    FAKE.discovered = _remote(3, clips)
    a, b, _ = FAKE.discovered
    FAKE.fail = {a.video_id: Unavailable("Video not available"), b.video_id: NetworkError("Connection reset")}
    report = _run("remote")
    assert report.counts == {"gone": 1, "retry": 1, "done": 1}
    store = StateStore(project / "state" / "mkb.db")
    (retry,) = store.items("remote", [Status.RETRY])
    assert retry.next_attempt_at is not None and retry.next_attempt_at > utcnow()
    store.close()
    # second failure reaches max_attempts=2 -> dead
    requeue("remote", _settings(), statuses=[Status.RETRY])
    report = _run("remote")
    assert report.counts == {"gone": 1, "dead": 1, "done": 1}


def test_unicode_line_breaks_in_a_caption_keep_one_manifest_row_per_line(project: Path) -> None:
    _run()
    kb = project / "kbs" / "demo"
    side = next(kb.glob("notes/*/*.json"))
    rec = VideoRecord.model_validate_json(side.read_text())
    caption = "Step 1\u2028Step 2\u2029Step 3\x85done"
    meta = rec.meta.model_copy(update={"caption": caption})
    side.write_text(rec.model_copy(update={"meta": meta}).model_dump_json(indent=1))
    _run(opts=RunOptions(collect=False, process=False, wiki_llm=False, index=False, command="wiki"))
    text = (kb / "manifest.jsonl").read_text()
    assert not any(c in text for c in "\u2028\u2029\x85")  # escaped by the shared writer
    assert len(text.split("\n")) == 4 and len(text.splitlines()) == 3  # 3 rows, `\n` only
    assert {r.key: r.caption for r in read_manifest(kb)}[rec.key] == caption
    assert validate_bundle(kb) == []
    # a manifest written raw (before escaping) still reads: readers split on `\n` only
    (kb / "manifest.jsonl").write_text(text.replace("\\u2028", "\u2028").replace("\\u2029", "\u2029"))
    assert {r.key: r.caption for r in read_manifest(kb)}[rec.key] == caption
    assert validate_bundle(kb) == []


def test_run_order_newest_processes_latest_posted_first(project: Path) -> None:
    _run(opts=RunOptions(index=False, limit=1, order=Order.NEWEST))
    store = StateStore(project / "state" / "mkb.db")
    done = [i.key for i in store.items("demo", [Status.DONE])]
    store.close()
    assert done == ["tiktok:7300000000000000003"]  # posted 2025-03-01, the newest of the three clips


# ---------------------------------------------------------------- source date bounds (after / before)

# TikTok ids whose top 32 bits are the posted time; the last two decode to 1970, so they carry no date.
_DATED = {
    "before_2026": "7510763929337856000",  # 2025-06-01
    "last_day_2025": "7589805071479603200",  # 2025-12-31
    "new_year": "7590176156653977600",  # 2026-01-01
    "jan_2": "7590547241828352000",  # 2026-01-02
}
_UNDATED = ("100000000000000", "100000000000001")


def _bounded_remote(bounds: str) -> None:
    ref = CollectionRef(kb="remote", source_id="favs", source_kind="collection", discovered_via="fake")
    items = []
    for name, vid in _DATED.items():
        d = Discovered.from_url(f"https://www.tiktok.com/@coach/video/{vid}", ref)
        assert d is not None
        posted = {
            "before_2026": "2025-06-01T12:00:00+00:00",
            "last_day_2025": "2025-12-31T23:30:00-05:00",  # 2026-01-01 04:30 UTC
            "new_year": "2026-01-01T00:00:00+00:00",
            "jan_2": "2026-01-02T08:00:00+00:00",
        }[name]
        items.append(d.model_copy(update={"posted_at": datetime.fromisoformat(posted)}))
    # export and urls sources discover bare links: no posted_at, so the date comes from the id
    d = Discovered.from_url("https://www.tiktok.com/@coach/video/7612070181942067200", ref)  # 2026-03-01
    assert d is not None and d.posted_at is None
    items.append(d)
    for vid in _UNDATED:
        d = Discovered.from_url(f"https://www.tiktok.com/@coach/video/{vid}", ref)
        assert d is not None and d.posted_at is None
        items.append(d)
    FAKE.discovered = items
    toml = Path("mkb.toml")
    anchor = 'kind = "collection", '
    toml.write_text(toml.read_text().replace(anchor, anchor + bounds, 1))


def _collected(project: Path) -> set[str]:
    _run("remote", RunOptions(process=False, wiki=False, index=False, command="collect"))
    store = StateStore(project / "state" / "mkb.db")
    keys = {i.discovered.video_id for i in store.items("remote")}
    store.close()
    return keys


def test_collect_without_bounds_keeps_every_item_including_undated(project: Path) -> None:
    _bounded_remote("")
    assert _collected(project) == set(_DATED.values()) | set(_UNDATED) | {"7612070181942067200"}


def test_collect_after_is_inclusive_and_drops_undated(project: Path) -> None:
    _bounded_remote("after = 2026-01-01, ")
    # last_day_2025 is 23:30 at UTC-5, which is 2026-01-01 in UTC
    assert _collected(project) == {
        _DATED["last_day_2025"],
        _DATED["new_year"],
        _DATED["jan_2"],
        "7612070181942067200",
    }


def test_collect_before_is_exclusive_and_drops_undated(project: Path) -> None:
    _bounded_remote('before = "2026-01-01", ')
    assert _collected(project) == {_DATED["before_2026"]}


def test_collect_bounds_keep_only_the_range_and_skip_processing_the_rest(project: Path) -> None:
    _bounded_remote("after = 2026-01-01, before = 2026-01-02, ")
    report = _run("remote")
    store = StateStore(project / "state" / "mkb.db")
    items = {i.discovered.video_id: i.status for i in store.items("remote")}
    store.close()
    assert set(items) == {_DATED["last_day_2025"], _DATED["new_year"]}
    assert report.discovered == 2
