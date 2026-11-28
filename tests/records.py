"""Hand-built VideoRecords for render snapshots and wiki tests (fixed times: byte-stable output)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from mkb.core.models import (
    Attribution,
    Availability,
    Claim,
    CollectionRef,
    Creator,
    Entity,
    Frame,
    FrameObs,
    FrameObservations,
    KeyPoint,
    Provenance,
    Quote,
    SceneCut,
    Segment,
    Stats,
    ToolInfo,
    Transcript,
    VideoMeta,
    VideoRecord,
    VideoSummary,
)
from mkb.core.types import DataPolicy, Gap, Platform

T0 = datetime(2026, 3, 14, 15, 9, 26, tzinfo=UTC)
POSTED = datetime(2025, 11, 2, 18, 30, tzinfo=UTC)


def summary(topics: tuple[str, ...] = ("creatine", "strength training")) -> VideoSummary:
    return VideoSummary(
        title="Creatine: 5 g a day, no loading phase needed",
        tldr="A coach explains why 5 g of creatine monohydrate daily works without loading.",
        summary="The coach says creatine is well studied. He recommends 5 g daily. Loading is optional.",
        key_points=(
            KeyPoint(text="Creatine is one of the most studied supplements.", at=0.0, evidence="speech"),
            KeyPoint(text="Take 5 g every day with water.", at=4.0, evidence="speech"),
            KeyPoint(text="On-screen text repeats the 5 g dose.", at=6.0, evidence="on_screen"),
        ),
        claims=(Claim(text="Creatine improves strength over time.", at=4.0, kind="fact", hedged=True),),
        quotes=(Quote(text="take five grams every day with water", at=4.0),),
        entities=(Entity(name="Creatine monohydrate", kind="product"),),
        topics=topics,
        content_type="tutorial",
        language="en",
    )


def record(vid: str = "7430000000000000001", handle: str = "@fitcoach", **over: Any) -> VideoRecord:
    creator = Creator(handle=handle)
    meta = VideoMeta(
        kind=over.pop("kind", "video"),
        duration_s=over.pop("duration_s", 9.0),
        width=576,
        height=1024,
        caption="Creatine basics #creatine #gym",
        hashtags=("creatine", "gym"),
        music_title="original sound",
        creator=creator,
        posted_at=POSTED,
        stats=Stats(views=50000, likes=1200, comments=30, as_of=T0),
        language_hint="en",
    )
    transcript = over.pop(
        "transcript",
        Transcript(
            source="stt",
            language="en",
            model="parakeet-tdt-0.6b-v3",
            speech_s=7.1,
            segments=(
                Segment(start_s=0.0, end_s=3.5, text="Creatine is one of the most studied supplements."),
                Segment(start_s=4.0, end_s=7.4, text="Take five grams every day with water."),
            ),
        ),
    )
    frames = (
        Frame(t_s=0.5, scene_idx=0, sha1="a" * 40, dhash="0" * 16),
        Frame(t_s=6.0, scene_idx=1, sha1="b" * 40, dhash="f" * 16),
    )
    obs = over.pop(
        "observations",
        FrameObservations(
            frames=(
                FrameObs(
                    t=0.5, scene=0, description="A man holds a tub of creatine in a gym.", on_screen_text=()
                ),
                FrameObs(t=6.0, scene=1, description="Close-up of a scoop.", on_screen_text=("5G DAILY",)),
            )
        ),
    )
    gone = over.pop("gone", False)
    attribution = Attribution(
        platform=Platform.TIKTOK,
        video_id=vid,
        canonical_url=f"https://www.tiktok.com/{handle}/video/{vid}",
        creator=creator,
        posted_at=POSTED,
        collected_at=T0,
        collections=(
            CollectionRef(
                kb="fitness",
                source_id="favorites",
                source_kind="collection",
                discovered_via="yt-dlp/2026.11.23",
                locator="https://www.tiktok.com/@me/collection/x",
                position=1,
            ),
        ),
        availability=Availability(status="gone", checked_at=T0, reason="video removed")
        if gone
        else Availability(status="available", checked_at=T0),
    )
    gaps: tuple[Gap, ...] = over.pop("gaps", ())
    prov = Provenance(
        mkb_version="0.1.0",
        run_id="20260314T150926-abcdef",
        tools={
            "downloader": ToolInfo(name="yt-dlp", version="yt-dlp/2026.11.23"),
            "transcribe": ToolInfo(name="mlx-audio", version="parakeet-tdt-0.6b-v3"),
            "summary": ToolInfo(
                name="openrouter", version="anthropic/claude-haiku-5.5", data_policy=DataPolicy.ZDR
            ),
        },
        fingerprints={
            "transcribe": "11111111",
            "frames": "22222222",
            "observe": "33333333",
            "summary": "44444444",
        },
        gaps=gaps,
    )
    rec = VideoRecord(
        key=f"tiktok:{vid}",
        attribution=attribution,
        meta=meta,
        transcript=transcript,
        frames=frames,
        scenes=(SceneCut(index=0, start_s=0, end_s=5.5), SceneCut(index=1, start_s=5.5, end_s=9.0)),
        observations=obs,
        summary=over.pop("summary", summary()),
        provenance=prov,
    )
    assert not over, over
    return rec.roundtrip()


def variants() -> dict[str, VideoRecord]:
    no_speech = Transcript(source="none", skipped_reason="no_speech", speech_s=0.0)
    return {
        "speech": record(),
        "no_speech": record("7430000000000000002", transcript=no_speech),
        "captions": record(
            "7430000000000000003",
            transcript=Transcript(
                source="platform_captions",
                language="en",
                segments=(
                    Segment(start_s=0.0, end_s=3.0, text="Creatine is one of the most studied supplements."),
                    Segment(start_s=4.0, end_s=7.0, text="Take five grams every day with water."),
                ),
            ),
        ),
        "photo": record(
            "7430000000000000004",
            kind="photo",
            duration_s=3.0,
            transcript=Transcript(source="none", skipped_reason="no_audio"),
        ),
        "summary_gap": record("7430000000000000005", summary=None, gaps=(Gap.SUMMARY,)),
        "gone": record("7430000000000000006", gone=True),
    }
