"""Deterministic fake providers for contract suites and e2e runs (ADR-028). Shipped in the package so
`mkb run --fake` style experiments and downstream tests can use them; nothing here touches the network."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from pydantic import BaseModel

from mkb.core.config import Secrets, Settings
from mkb.core.fsutil import Workspace
from mkb.core.models import (
    Completion,
    Cursor,
    Discovered,
    DiscoveryPage,
    LlmRequest,
    MediaBundle,
    Segment,
    SourceKind,
    SourceSpec,
    SpeechGate,
    Timeline,
    Transcript,
    Usage,
)
from mkb.core.types import DataPolicy, KbName, Kind, Lane, LangCode, LlmTarget


@dataclass
class FakeConfig:
    """Process-wide knobs for fakes (tests set them, then reset with `FAKE.reset()`)."""

    topics: tuple[str, ...] = ("creatine", "strength training")
    summary_tags: tuple[str, ...] = ()
    fail: dict[str, Exception] = field(default_factory=dict[str, Exception])  # video_id -> download error
    llm_fail: set[str] = field(default_factory=set[str])  # purposes that raise ValidationFailed
    latency_s: float = 0.0  # per download
    llm_latency_s: dict[str, float] = field(default_factory=dict[str, float])  # purpose -> seconds
    calls: list[str] = field(default_factory=list[str])
    discovered: list[Discovered] = field(default_factory=list[Discovered])
    cost_per_call: float = 0.0
    lock: threading.Lock = field(default_factory=threading.Lock)

    def reset(self) -> None:
        fresh = FakeConfig()
        for k in (
            "topics",
            "summary_tags",
            "fail",
            "llm_fail",
            "latency_s",
            "llm_latency_s",
            "calls",
            "discovered",
            "cost_per_call",
        ):
            setattr(self, k, getattr(fresh, k))

    def log(self, what: str) -> None:
        with self.lock:
            self.calls.append(what)


FAKE = FakeConfig()


class FakeCollector:
    name: ClassVar[str] = "fake-collector"
    kinds: ClassVar[frozenset[SourceKind]] = frozenset({"collection", "profile", "liked", "saved"})
    lane: ClassVar[Lane] = Lane.IO
    data_policy: ClassVar[DataPolicy] = DataPolicy.LOCAL

    def __init__(self, settings: Settings, secrets: Secrets) -> None:
        pass

    def version(self) -> str:
        return "fake-collector/1"

    def discover(self, kb: KbName, source: SourceSpec, cursor: Cursor | None) -> DiscoveryPage:
        FAKE.log(f"discover:{source.id}")
        items = tuple(
            d.model_copy(update={"ref": d.ref.model_copy(update={"kb": kb, "source_id": source.id})})
            for d in FAKE.discovered
        )
        return DiscoveryPage(items=items, next_cursor=None)


class FakeDownloader:
    """Fetches nothing: copies the item's local_path (like the local-file downloader) or fails as told."""

    name: ClassVar[str] = "fake-downloader"
    lane: ClassVar[Lane] = Lane.IO
    data_policy: ClassVar[DataPolicy] = DataPolicy.LOCAL

    def __init__(self, settings: Settings, secrets: Secrets) -> None:
        pass

    def version(self) -> str:
        return "fake-downloader/1"

    def can_fetch(self, item: Discovered) -> bool:
        return True

    def fetch(self, item: Discovered, ws: Workspace) -> MediaBundle:
        FAKE.log(f"fetch:{item.video_id}")
        if FAKE.latency_s:
            time.sleep(FAKE.latency_s)
        if (err := FAKE.fail.get(item.video_id)) is not None:
            raise err
        from mkb.acquire.local import LocalFileDownloader

        return LocalFileDownloader(None, None).fetch(item, ws)  # type: ignore[arg-type]  # pyright: ignore[reportArgumentType]


class FakeTranscriber:
    name: ClassVar[str] = "fake-stt"
    lane: ClassVar[Lane] = Lane.GPU
    data_policy: ClassVar[DataPolicy] = DataPolicy.LOCAL

    def __init__(self, settings: Settings, secrets: Secrets) -> None:
        pass

    def version(self) -> str:
        return "fake-stt/1"

    def transcribe(self, audio: Path, gate: SpeechGate, lang: LangCode | None) -> Transcript:
        FAKE.log(f"transcribe:{audio.parent.name}")
        segs: list[Segment] = []
        words = ["creatine", "helps", "strength", "when", "you", "take", "five", "grams", "every", "day"]
        for i, (a, b) in enumerate(gate.windows or ((0.0, max(gate.speech_s, 1.0)),)):
            text = " ".join(words[(i + j) % len(words)] for j in range(8))
            segs.append(Segment(start_s=a, end_s=b, text=f"Line {i + 1}: {text}", avg_logprob=-0.2))
        return Transcript(source="stt", language="en", model="fake-stt", segments=tuple(segs))


class FakeLlm:
    """Builds a valid answer from the request (and the validation context) for each purpose."""

    name: ClassVar[str] = "fake-llm"
    data_policy: ClassVar[DataPolicy] = DataPolicy.LOCAL

    def __init__(self, settings: Settings, secrets: Secrets, *, target: LlmTarget = "local") -> None:
        self.endpoint = f"fake-{target}"
        self.model = "fake-model"
        self.lane = Lane.NET

    def version(self) -> str:
        return "fake-llm/1"

    def complete[T: BaseModel](
        self, req: LlmRequest, schema: type[T], *, context: Mapping[str, object] | None = None
    ) -> Completion[T]:
        from mkb.core.errors import ValidationFailed

        FAKE.log(f"llm:{req.purpose}")
        if delay := FAKE.llm_latency_s.get(req.purpose):
            time.sleep(delay)
        if req.purpose in FAKE.llm_fail:
            raise ValidationFailed(f"fake {req.purpose} failure")
        raw = json.dumps(getattr(self, f"_{req.purpose}")(req, context or {}))
        value = schema.model_validate_json(raw, context=context)
        return Completion[schema](
            value=value,
            model=self.model,
            usage=Usage(input_tokens=100, output_tokens=50, cost_usd=FAKE.cost_per_call),
        )

    def _observe(self, req: LlmRequest, ctx: Mapping[str, object]) -> dict[str, Any]:
        return {
            "frames": [
                {
                    "t": 0,
                    "scene": 0,
                    "description": f"Frame {i + 1}: a person talks to the camera.",
                    "on_screen_text": [f"TIP {i + 1}"],
                }
                for i in range(len(req.images))
            ]
        }

    def _summary(self, req: LlmRequest, ctx: Mapping[str, object]) -> dict[str, Any]:
        tl = ctx.get("timeline")
        assert isinstance(tl, Timeline)
        events = tl.events[:5]
        speech = [e for e in tl.events if e.kind == "speech" and len(e.text.split()) >= 5]
        ev = {"speech": "speech", "on_screen": "on_screen"}
        return {
            "title": f"Fake summary: {FAKE.topics[0]} in {tl.duration:.0f} seconds",
            "tldr": "A short fake video about training supplements.",
            "summary": "The creator explains a training idea. They show text on screen. They repeat it.",
            "key_points": [
                {"text": f"Point about {e.text[:40]}", "at": e.t, "evidence": ev.get(e.kind, "visual")}
                for e in events
            ],
            "claims": [
                {"text": "Creatine helps strength.", "at": events[0].t, "kind": "fact", "hedged": False}
            ]
            if events
            else [],
            "quotes": [{"text": " ".join(speech[0].text.split()[:8]), "at": speech[0].t}] if speech else [],
            "entities": [{"name": "Creatine", "kind": "product"}],
            "topics": list(FAKE.topics),
            "tags": list(FAKE.summary_tags),
            "content_type": "tutorial",
            "language": "en",
        }

    def _wiki(self, req: LlmRequest, ctx: Mapping[str, object]) -> dict[str, Any]:
        members = sorted(ctx.get("members") or ())  # pyright: ignore[reportUnknownArgumentType, reportArgumentType]
        return {
            "overview": f"{len(members)} videos discuss this topic.",
            "claims": [{"text": "Creatine helps strength.", "video_ids": members[:2], "at": 1.0}],
            "disagreements": [],
            "open_questions": ["How long until results show?"],
        }


FAKES: Mapping[tuple[Kind, str], str] = {
    ("collector", "ytdlp"): "mkb.testing.fakes:FakeCollector",
    ("collector", "gallery-dl"): "mkb.testing.fakes:FakeCollector",
    ("downloader", "local"): "mkb.testing.fakes:FakeDownloader",
    ("downloader", "ytdlp"): "mkb.testing.fakes:FakeDownloader",
    ("downloader", "gallery-dl"): "mkb.testing.fakes:FakeDownloader",
    ("transcriber", "default"): "mkb.testing.fakes:FakeTranscriber",
    ("llm", "default"): "mkb.testing.fakes:FakeLlm",
}
"""Swap every network/model provider for a fake; keep real ffmpeg/VAD/frames/render/wiki."""
