"""Leaf types: branded primitives and enums. Validated wherever pydantic parses them."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Literal, NewType

from pydantic import Field, StringConstraints

VideoId = Annotated[str, StringConstraints(pattern=r"^\d{15,20}$")]
VideoKey = Annotated[str, StringConstraints(pattern=r"^[a-z]+:[A-Za-z0-9_-]+$")]
KbName = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")]
SourceId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")]
Tag = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,39}$")]
Handle = Annotated[str, StringConstraints(pattern=r"^@[A-Za-z0-9._]{2,24}$")]
LangCode = Annotated[str, StringConstraints(pattern=r"^[a-z]{2,3}(-[A-Za-z]{2,4})?$")]
Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Fingerprint = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{8}$")]
RelPath = Annotated[str, StringConstraints(pattern=r"^[^/].*[^/]$")]
Seconds = Annotated[float, Field(ge=0)]
RunId = NewType("RunId", str)


class Platform(StrEnum):
    TIKTOK = "tiktok"


class Order(StrEnum):
    OLDEST = "oldest"  # discovery order, then key
    NEWEST = "newest"  # latest posted_at first; undated items last, by key descending


class DataPolicy(StrEnum):
    LOCAL = "local"
    ZDR = "zdr"


class Lane(StrEnum):
    IO = "io"
    CPU = "cpu"
    GPU = "gpu"
    NET = "net"


class Gap(StrEnum):
    TRANSCRIPT = "transcript"
    VISUAL = "visual"
    SUMMARY = "summary"


type Kind = Literal["collector", "downloader", "transcriber", "llm", "wiki", "search"]
type Stage = Literal["captions", "vad", "transcribe", "frames", "observe", "summary", "render"]
type LlmTarget = Literal["local", "openrouter"]
type VisionTarget = Literal["local", "openrouter", "external"]
type WikiTarget = Literal["local", "openrouter", "external"]
type SttBackend = Literal["auto", "mlx", "faster-whisper"]
type LlmRole = Literal["vision", "summary", "wiki"]
type EntityKind = Literal["person", "organization", "product", "place", "work", "concept"]
type Sentiment = Literal["positive", "mixed", "negative"]


def video_key(platform: Platform, vid: str) -> str:
    return f"{platform.value}:{vid}"


def utcnow() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def new_run_id(now: datetime | None = None) -> RunId:
    t = (now or utcnow()).strftime("%Y%m%dT%H%M%S")
    return RunId(f"{t}-{secrets.token_hex(3)}")
