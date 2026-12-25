"""Every persisted or exchanged shape. Frontmatter, sidecars, manifest rows, qmd metadata and
JSON Schemas are projections of these models (ADR-010)."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from datetime import UTC, date, datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    PlainSerializer,
    ValidationInfo,
    model_validator,
)

from mkb.core.paths import note_folder
from mkb.core.paths import note_relpath as format_note_relpath
from mkb.core.status import Status
from mkb.core.types import (
    DataPolicy,
    EntityKind,
    Fingerprint,
    Gap,
    Handle,
    KbName,
    LangCode,
    Platform,
    RelPath,
    Sentiment,
    Sha256,
    SourceId,
    Tag,
    VideoId,
    VideoKey,
    video_key,
)

# Floats that reach files are rounded: times to 0.1 s.
Secs = Annotated[float, Field(ge=0), PlainSerializer(lambda v: round(v, 1), return_type=float)]


class Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)


# ---------------------------------------------------------------- sources (config + discovery)


class _Src(Frozen):
    id: SourceId
    limit: int | None = Field(default=None, ge=1)
    after: date | None = None  # keep items posted on or after this UTC date
    before: date | None = None  # keep items posted before this UTC date
    tags: tuple[Tag, ...] = ()  # applied to every item collected from this source

    @model_validator(mode="after")
    def _bounds(self) -> Self:
        if self.after is not None and self.before is not None and self.after >= self.before:
            raise ValueError("after must be earlier than before")
        return self

    def keeps(self, d: Discovered) -> bool:
        """Whether a discovered item falls in [after, before). With a bound set, an item with no posted
        date and no TikTok id date is dropped."""
        if self.after is None and self.before is None:
            return True
        posted = d.posted_at or posted_from_id(d.video_id)
        if posted is None:
            return False
        day = posted.astimezone(UTC).date()
        return (self.after is None or day >= self.after) and (self.before is None or day < self.before)


class CollectionSrc(_Src):
    kind: Literal["collection"]
    url: HttpUrl


class ProfileSrc(_Src):
    kind: Literal["profile"]
    urls: tuple[HttpUrl, ...] = Field(min_length=1)


class UrlsSrc(_Src):
    kind: Literal["urls"]
    path: Path


class ExportSrc(_Src):
    kind: Literal["export"]
    path: Path
    lists: tuple[Literal["favorites", "liked"], ...] = ("favorites",)


class OwnListSrc(_Src):
    """Live liked/saved list via gallery-dl; needs network.cookies_file of the list owner (v1.3)."""

    kind: Literal["liked", "saved"]
    user: Handle


class LocalFilesSrc(_Src):
    kind: Literal["local-files"]
    path: Path


type SourceSpec = Annotated[
    CollectionSrc | ProfileSrc | UrlsSrc | ExportSrc | OwnListSrc | LocalFilesSrc,
    Field(discriminator="kind"),
]
type SourceKind = Literal["collection", "profile", "urls", "export", "liked", "saved", "local-files"]


class Cursor(Frozen):
    value: str
    pass_no: int = 1


class Creator(Frozen):
    handle: Handle
    platform_user_id: str | None = None
    display_name: str | None = None
    bio: str | None = None
    bio_link: str | None = None  # link-in-bio from metadata when present; agents enrich the rest

    @property
    def slug(self) -> str:
        return note_folder(self.handle, self.platform_user_id)

    @property
    def profile_url(self) -> str:
        return f"https://www.tiktok.com/{self.handle}"


class CollectionRef(Frozen):
    kb: KbName
    source_id: SourceId
    source_kind: SourceKind
    discovered_via: str
    locator: str | None = None
    position: int | None = None


class Stats(Frozen):
    views: int | None = None
    likes: int | None = None
    comments: int | None = None
    shares: int | None = None
    as_of: AwareDatetime


def _int(v: object) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, str) and v.isdigit():
        return int(v)
    return None


def _str(v: object) -> str | None:
    return v if isinstance(v, str) and v.strip() else None


def _ts(v: object) -> datetime | None:
    n = _int(v) if not isinstance(v, float) else int(v)
    return datetime.fromtimestamp(n, UTC) if n else None


_HASHTAG = re.compile(r"#([\w.]+)", re.UNICODE)
_TIKTOK_ID = re.compile(r"/(?:video|photo)/(\d{15,20})")


def hashtags_from(caption: str) -> tuple[str, ...]:
    return tuple(sorted({h.lower().rstrip(".") for h in _HASHTAG.findall(caption)}))


def posted_from_id(video_id: str) -> datetime | None:
    """TikTok ids carry their creation time in the top 32 bits (used only when metadata lacks it)."""
    if not video_id.isdigit():
        return None
    secs = int(video_id) >> 32
    return datetime.fromtimestamp(secs, UTC) if 1_400_000_000 < secs < 2_500_000_000 else None


def tiktok_url(handle: str | None, vid: str, kind: str = "video") -> str:
    return f"https://www.tiktok.com/{handle or '@_'}/{kind}/{vid}"


def _bio_fields(src: Mapping[str, Any]) -> dict[str, str]:
    """Pull a channel bio / link-in-bio from yt-dlp or gallery-dl fields when they are already there."""
    bio = _str(src.get("signature")) or _str(src.get("bio")) or _str(src.get("channel_description"))
    raw = src.get("bioLink") or src.get("bio_link")
    link = _str(raw.get("link") or raw.get("url")) if isinstance(raw, Mapping) else _str(raw)
    return {k: v for k, v in (("bio", bio), ("bio_link", link)) if v}


class Discovered(Frozen):
    key: VideoKey
    platform: Platform
    video_id: VideoId
    url: HttpUrl
    kind: Literal["video", "photo"] = "video"
    creator: Creator | None = None
    posted_at: AwareDatetime | None = None
    caption: str | None = None
    hashtags: tuple[str, ...] = ()
    stats: Stats | None = None
    ref: CollectionRef
    local_path: Path | None = None  # local-files source only (fixtures, tests, manual drops)

    @classmethod
    def from_ytdlp_entry(cls, entry: Mapping[str, Any], ref: CollectionRef, now: datetime) -> Self:
        """The yt-dlp boundary: a flat playlist entry or a full info dict."""
        vid = str(entry.get("id") or "")
        url = _str(entry.get("webpage_url")) or _str(entry.get("url")) or ""
        if not vid.isdigit() and (m := _TIKTOK_ID.search(url)):
            vid = m.group(1)
        handle = _str(entry.get("uploader")) or _str(entry.get("channel"))
        creator = (
            Creator(
                handle=f"@{handle.lstrip('@')}",
                platform_user_id=_str(entry.get("uploader_id")),
                display_name=_str(entry.get("channel")),
                **_bio_fields(entry),
            )
            if handle
            else None
        )
        caption = _str(entry.get("description")) or _str(entry.get("title"))
        stats = Stats(
            views=_int(entry.get("view_count")),
            likes=_int(entry.get("like_count")),
            comments=_int(entry.get("comment_count")),
            shares=_int(entry.get("repost_count")),
            as_of=now,
        )
        canonical = url if _TIKTOK_ID.search(url) else tiktok_url(creator.handle if creator else None, vid)
        return cls(
            key=video_key(Platform.TIKTOK, vid),
            platform=Platform.TIKTOK,
            video_id=vid,
            url=HttpUrl(canonical),
            creator=creator,
            posted_at=_ts(entry.get("timestamp")),
            caption=caption,
            hashtags=hashtags_from(caption or ""),
            stats=stats,
            ref=ref,
        )

    @classmethod
    def from_gallerydl(cls, kw: Mapping[str, Any], ref: CollectionRef, now: datetime) -> Self:
        """The gallery-dl boundary: a TikTok item kwdict from `gallery-dl -j`."""
        vid = str(kw.get("id") or "")
        author = kw.get("author")
        a: Mapping[str, Any] = author if isinstance(author, Mapping) else {}
        handle = _str(a.get("uniqueId"))
        st = kw.get("stats")
        s: Mapping[str, Any] = st if isinstance(st, Mapping) else {}
        kind: Literal["video", "photo"] = "photo" if kw.get("imagePost") else "video"
        caption = _str(kw.get("desc")) or ""
        creator = (
            Creator(
                handle=f"@{handle}",
                platform_user_id=_str(a.get("id")),
                display_name=_str(a.get("nickname")),
                **_bio_fields(a),
            )
            if handle
            else None
        )
        return cls(
            key=video_key(Platform.TIKTOK, vid),
            platform=Platform.TIKTOK,
            video_id=vid,
            url=HttpUrl(tiktok_url(creator.handle if creator else None, vid, kind)),
            kind=kind,
            creator=creator,
            posted_at=_ts(kw.get("createTime")),
            caption=caption or None,
            hashtags=hashtags_from(caption),
            stats=Stats(
                views=_int(s.get("playCount")),
                likes=_int(s.get("diggCount")),
                comments=_int(s.get("commentCount")),
                shares=_int(s.get("shareCount")),
                as_of=now,
            ),
            ref=ref,
        )

    @classmethod
    def from_url(cls, url: str, ref: CollectionRef) -> Self | None:
        m = _TIKTOK_ID.search(url)
        if not m:
            return None
        vid = m.group(1)
        hm = re.search(r"tiktok\.com/(@[A-Za-z0-9._]{2,24})/", url)
        kind: Literal["video", "photo"] = "photo" if "/photo/" in url else "video"
        creator = Creator(handle=hm.group(1)) if hm else None
        return cls(
            key=video_key(Platform.TIKTOK, vid),
            platform=Platform.TIKTOK,
            video_id=vid,
            url=HttpUrl(tiktok_url(creator.handle if creator else None, vid, kind)),
            kind=kind,
            creator=creator,
            ref=ref,
        )


class DiscoveryPage(Frozen):
    items: tuple[Discovered, ...]
    next_cursor: Cursor | None


# ---------------------------------------------------------------- media and extraction


class CaptionTrack(Frozen):
    lang: LangCode
    kind: Literal["creator", "auto"]
    path: Path


class VideoMeta(Frozen):
    kind: Literal["video", "photo"]
    duration_s: Secs | None
    width: int | None = None
    height: int | None = None
    caption: str = ""
    hashtags: tuple[str, ...] = ()
    music_title: str | None = None
    creator: Creator
    posted_at: AwareDatetime
    stats: Stats
    language_hint: LangCode | None = None

    @classmethod
    def from_info(cls, info: Mapping[str, Any], fallback: Discovered, now: datetime) -> Self:
        """The yt-dlp / gallery-dl info.json boundary; discovery data fills what the info lacks."""
        d = Discovered.from_ytdlp_entry(info, fallback.ref, now) if info.get("id") else fallback
        dur = info.get("duration")
        lang = _str(info.get("language"))
        return cls(
            kind=fallback.kind,
            duration_s=float(dur) if isinstance(dur, int | float) else None,
            width=_int(info.get("width")),
            height=_int(info.get("height")),
            caption=d.caption or fallback.caption or "",
            hashtags=d.hashtags or fallback.hashtags,
            music_title=_str(info.get("track")) or _str(info.get("artist")),
            creator=d.creator or fallback.creator or Creator(handle="@unknown"),
            posted_at=d.posted_at or fallback.posted_at or posted_from_id(fallback.video_id) or now,
            stats=fallback.stats or d.stats or Stats(as_of=now),
            language_hint=lang if lang and re.fullmatch(r"[a-z]{2,3}(-[A-Za-z]{2,4})?", lang) else None,
        )


class MediaBundle(Frozen):
    """Process-time handle; `video` may point at a kept file under `media/`."""

    video: Path | None
    images: tuple[Path, ...] = ()
    audio_src: Path | None = None  # photo posts: the soundtrack
    info: VideoMeta
    captions: tuple[CaptionTrack, ...] = ()
    tool: str = "unknown"

    @model_validator(mode="after")
    def _video_xor_images(self) -> Self:
        if (self.video is None) == (not self.images):
            raise ValueError("a media bundle has either a video or images")
        return self


class SpeechGate(Frozen):
    speech_s: Secs
    windows: tuple[tuple[Secs, Secs], ...]
    has_speech: bool


class Segment(Frozen):
    start_s: Secs
    end_s: Secs
    text: str
    avg_logprob: float | None = None
    dropped: Literal["low_logprob", "repeat", "outside_speech", "boilerplate"] | None = None

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.end_s < self.start_s:
            raise ValueError("segment end before start")
        return self


class Transcript(Frozen):
    source: Literal["platform_captions", "stt", "none"]
    language: LangCode | None = None
    model: str | None = None
    segments: tuple[Segment, ...] = ()
    skipped_reason: Literal["no_speech", "no_audio"] | None = None
    speech_s: Secs | None = None

    @property
    def kept(self) -> tuple[Segment, ...]:
        return tuple(s for s in self.segments if s.dropped is None)


class Frame(Frozen):
    t_s: Secs
    scene_idx: int
    sha1: str
    dhash: str
    path: Path = Field(exclude=True, default=Path())


class SceneCut(Frozen):
    index: int
    start_s: Secs
    end_s: Secs


class Sampled(Frozen):
    frames: tuple[Frame, ...]
    scenes: tuple[SceneCut, ...]


class FrameObs(Frozen):
    t: Secs = Field(description="Frame time in seconds, copied from the input.")
    scene: int = Field(description="Scene number, copied from the input.")
    description: str = Field(description="One factual sentence about what is visible.")
    on_screen_text: tuple[str, ...] = Field(description="Verbatim overlay text blocks, reading order.")


class FrameObservations(Frozen):
    frames: tuple[FrameObs, ...]


# ---------------------------------------------------------------- timeline (merge lives in kb/timeline.py)


def norm_text(s: str) -> str:
    s = unicodedata.normalize("NFKC", s).casefold()
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s%/.-]", " ", s)).strip()


def similar(a: str, b: str, r: float = 0.85) -> bool:
    return SequenceMatcher(None, norm_text(a), norm_text(b)).ratio() >= r


class Event(Frozen):
    t: Secs
    kind: Literal["scene", "on_screen", "visual", "speech"]
    text: str
    until: Secs | None = None


class Timeline(Frozen):
    duration: Secs
    events: tuple[Event, ...]

    def snap(self, t: float, tol: float = 3.0) -> float | None:
        best = min(self.events, key=lambda e: abs(e.t - t), default=None)
        return best.t if best is not None and abs(best.t - t) <= tol else None

    def spoken_text(self) -> str:
        return " ".join(e.text for e in self.events if e.kind == "speech")


# ---------------------------------------------------------------- summary (the summary call's schema)


class KeyPoint(Frozen):
    text: str = Field(description="One sentence, plain language.")
    at: Secs = Field(description="Start time in seconds of the timeline line where it is said or shown.")
    evidence: Literal["speech", "on_screen", "visual"]


class Claim(Frozen):
    text: str = Field(description="The claim restated neutrally.")
    at: Secs
    kind: Literal["fact", "advice", "opinion", "prediction"]
    hedged: bool = Field(description="True if the creator qualifies it (maybe, I think, for most people).")


class Quote(Frozen):
    text: str = Field(description="Verbatim from a speech line, 5-30 words.")
    at: Secs


class Entity(Frozen):
    name: str
    kind: EntityKind
    # Optional fields are omitted when null, so older summaries serialize byte-identically.
    sentiment: Sentiment | None = Field(
        default=None,
        exclude_if=lambda v: v is None,
        description="The creator's own verdict on this entity in the video (positive: recommends or praises "
        "it; negative: warns against or criticizes it); null when they give none.",
    )
    inspired_by: str | None = Field(
        default=None,
        exclude_if=lambda v: v is None,
        description="When the video presents this entity as a clone, dupe, or alternative of another named "
        "entity: that entity's name, also listed in entities. Else null.",
    )


class Resource(Frozen):
    url: str = Field(description="Public http(s) URL (spreadsheet, store, Beacons, Linktree, etc.).")
    note: str = Field(description="One line on what it is, as found (never invented).")


class VideoSummary(Frozen):
    title: str = Field(description="Specific, informative, at most 90 characters; no clickbait, no emoji.")
    tldr: str = Field(description="One or two sentences, at most 280 characters.")
    summary: str = Field(description="One paragraph, 3-6 sentences, faithful to the video.")
    key_points: tuple[KeyPoint, ...] = Field(description="3-7 items in video order.")
    claims: tuple[Claim, ...] = Field(description="Checkable statements; empty if none.")
    quotes: tuple[Quote, ...] = Field(description="0-3 memorable verbatim lines.")
    entities: tuple[Entity, ...]
    topics: tuple[str, ...] = Field(description="1-5 lowercase topic phrases, most specific first.")
    resources: tuple[Resource, ...] = Field(
        default=(),
        description="Creator links or lists found during enrichment (spreadsheets, stores). Empty if none.",
    )
    content_type: Literal[
        "tutorial", "review", "news", "opinion", "story", "comedy", "demo", "interview", "other"
    ]
    language: LangCode = Field(description="BCP-47 code of the main spoken or written language.")
    tags: tuple[Tag, ...] = Field(
        default=(),
        description="Tags from the vocabulary in the prompt, only when the prompt gives one; else empty.",
    )

    @model_validator(mode="after")
    def _check_tags(self, info: ValidationInfo) -> Self:
        """With context={"vocabulary": {group: tags}}: every tag must be in the vocabulary (none if empty)."""
        ctx = info.context if isinstance(info.context, Mapping) else {}
        vocab = ctx.get("vocabulary")
        if not isinstance(vocab, Mapping):
            return self
        allowed = {t for group in vocab.values() for t in group}  # pyright: ignore[reportUnknownVariableType]
        if bad := sorted(set(self.tags) - allowed):
            raise ValueError(
                f"tags {bad} are not in the vocabulary {sorted(allowed) or '(none: leave tags empty)'}"
            )
        return self

    @model_validator(mode="after")
    def _check_against_timeline(self, info: ValidationInfo) -> Self:
        """With context={"timeline": tl}: every `at` within the video and within 3 s of a timeline line;
        quotes verbatim in speech; 3-7 key points. Without context (sidecar read-back): shape only."""
        ctx = info.context if isinstance(info.context, Mapping) else {}
        tl = ctx.get("timeline")
        if not isinstance(tl, Timeline):
            return self
        errs: list[str] = []
        for p in (*self.key_points, *self.claims, *self.quotes):
            if p.at > tl.duration + 0.5:
                errs.append(f"at={p.at} is past the end of the video ({tl.duration} s)")
            elif tl.snap(p.at) is None:
                errs.append(f"at={p.at} matches no timeline line within 3 s")
        spoken = norm_text(tl.spoken_text())
        errs += [
            f"quote is not verbatim in speech: {q.text!r}"
            for q in self.quotes
            if norm_text(q.text) not in spoken
        ]
        if not 3 <= len(self.key_points) <= 7 and len(tl.events) >= 3:
            errs.append(f"key_points must have 3-7 items (got {len(self.key_points)})")
        if len(self.title) > 120:
            errs.append("title must be at most 90 characters")
        if errs:
            raise ValueError("; ".join(errs))
        return self


class WikiClaim(Frozen):
    text: str
    video_ids: tuple[VideoId, ...] = Field(min_length=1)
    at: Secs


class Synthesis(Frozen):
    overview: str = Field(description="2-5 sentences on what the member videos say.")
    claims: tuple[WikiClaim, ...]
    disagreements: tuple[str, ...]
    open_questions: tuple[str, ...]


# ---------------------------------------------------------------- records, provenance, manifest


class ToolInfo(Frozen):
    name: str
    version: str
    data_policy: DataPolicy = DataPolicy.LOCAL


class Provenance(Frozen):
    mkb_version: str
    run_id: str
    tools: Mapping[str, ToolInfo]
    fingerprints: Mapping[str, Fingerprint]
    gaps: tuple[Gap, ...] = ()


class Availability(Frozen):
    status: Literal["available", "gone"]
    checked_at: AwareDatetime
    reason: str | None = None


class Attribution(Frozen):
    platform: Platform
    video_id: VideoId
    canonical_url: HttpUrl
    creator: Creator
    posted_at: AwareDatetime
    collected_at: AwareDatetime
    collections: tuple[CollectionRef, ...] = Field(min_length=1)
    availability: Availability
    rights_note: str = "Creator retains all rights; personal research use."


class VideoRecord(Frozen):
    """== the sidecar JSON."""

    schema_version: Literal[1] = 1
    key: VideoKey
    attribution: Attribution
    meta: VideoMeta
    transcript: Transcript
    frames: tuple[Frame, ...] = ()
    scenes: tuple[SceneCut, ...] = ()
    observations: FrameObservations | None = None
    summary: VideoSummary | None = None
    tags: tuple[Tag, ...] = ()  # resolved: source tags + summary tags (KBCfg.tags_for)
    provenance: Provenance

    def note_relpath(self) -> str:
        return format_note_relpath(
            self.attribution.creator.handle,
            self.attribution.creator.platform_user_id,
            self.attribution.video_id,
        )

    def sidecar_relpath(self) -> str:
        return self.note_relpath().removesuffix(".md") + ".json"

    def gaps(self) -> frozenset[Gap]:
        return frozenset(self.provenance.gaps)

    def roundtrip(self) -> VideoRecord:
        """What a later run reads back from the sidecar; render from this so reruns are byte-stable."""
        return VideoRecord.model_validate_json(self.model_dump_json())


class ManifestRow(Frozen):
    """One line of manifest.jsonl: derived, never hand-edited."""

    schema_version: Literal[1] = 1
    key: VideoKey
    video_id: VideoId
    url: HttpUrl
    creator_handle: Handle
    creator_id: str | None = None
    posted_at: AwareDatetime
    collected_at: AwareDatetime
    sources: tuple[SourceId, ...]
    kind: Literal["video", "photo"]
    duration_s: Secs | None
    caption: str
    hashtags: tuple[str, ...]
    music_title: str | None
    stats: Stats
    availability: Literal["available", "gone"]
    status: Status
    gaps: tuple[Gap, ...]
    note_path: RelPath
    content_sha256: Sha256
    transcript_source: str
    has_speech: bool
    language: LangCode | None
    title: str | None
    topics: tuple[str, ...]
    tags: tuple[Tag, ...] = ()
    content_type: str | None
    fingerprints: Mapping[str, Fingerprint]

    @classmethod
    def project(cls, record: VideoRecord, status: Status, content_sha256: str) -> Self:
        a, m, s = record.attribution, record.meta, record.summary
        return cls(
            key=record.key,
            video_id=a.video_id,
            url=a.canonical_url,
            creator_handle=a.creator.handle,
            creator_id=a.creator.platform_user_id,
            posted_at=a.posted_at,
            collected_at=a.collected_at,
            sources=tuple(sorted({c.source_id for c in a.collections})),
            kind=m.kind,
            duration_s=m.duration_s,
            caption=m.caption,
            hashtags=m.hashtags,
            music_title=m.music_title,
            stats=m.stats,
            availability=a.availability.status,
            status=status,
            gaps=tuple(sorted(record.gaps())),
            note_path=record.note_relpath(),
            content_sha256=content_sha256,
            transcript_source=record.transcript.source,
            has_speech=bool(record.transcript.kept),
            language=(s.language if s else None) or record.transcript.language,
            title=s.title if s else None,
            topics=s.topics if s else (),
            tags=record.tags,
            content_type=s.content_type if s else None,
            fingerprints=dict(sorted(record.provenance.fingerprints.items())),
        )


class ItemState(Frozen):
    """A parsed `videos` row."""

    kb: KbName
    key: VideoKey
    status: Status
    attempts: int = 0
    gaps: tuple[Gap, ...] = ()
    next_attempt_at: AwareDatetime | None = None
    discovered: Discovered
    note_path: RelPath | None = None


# ---------------------------------------------------------------- search

type QmdValue = str | int | float | bool | tuple[str, ...] | tuple[int, ...]


class MetaFilter(Frozen):
    field: str
    operator: Literal[
        "eq", "ne", "gt", "gte", "lt", "lte", "in", "nin", "all", "contains", "prefix", "exists"
    ]
    value: QmdValue | None = None


class SearchQuery(Frozen):
    kb: KbName | None = None
    text: str = Field(min_length=1)
    mode: Literal["hybrid", "bm25", "vector"] = "hybrid"
    filters: tuple[MetaFilter, ...] = ()
    limit: int = Field(default=10, ge=1, le=100)


class SearchHit(Frozen):
    kb: str
    path: str
    docid: str
    score: float
    title: str
    snippet: str
    key: str | None = None


class IndexReport(Frozen):
    kb: KbName
    files: int
    updated: int
    embedded: bool
    duration_s: Secs


class Document(Frozen):
    path: str
    text: str


# ---------------------------------------------------------------- LLM calls


class ImagePart(Frozen):
    media_type: Literal["image/jpeg", "image/webp", "image/png"] = "image/jpeg"
    data: bytes = Field(repr=False)


class LlmRequest(Frozen):
    system: str
    user: str
    images: tuple[ImagePart, ...] = ()
    max_tokens: int = 2000
    temperature: float = 0.2
    purpose: Literal["observe", "summary", "wiki"]


class Usage(Frozen):
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None = None


class Completion[T: BaseModel](Frozen):
    value: T
    model: str
    usage: Usage
    repaired: bool = False


# ---------------------------------------------------------------- KB files and reports


class FileChange(Frozen):
    path: RelPath
    content: bytes
    kind: Literal["note", "sidecar", "manifest", "index", "log", "wiki"]


class WriteReport(Frozen):
    written: tuple[str, ...] = ()
    unchanged: int = 0


class KbSnapshot(Frozen):
    name: KbName
    title: str
    description: str
    source_ids: tuple[SourceId, ...]
    records: tuple[VideoRecord, ...]
    statuses: Mapping[str, Status] = {}
    tag_groups: Mapping[str, tuple[Tag, ...]] = {}


class RunReport(Frozen):
    run_id: str
    kb: KbName
    command: str
    counts: Mapping[str, int]
    discovered: int = 0
    breaker_tripped: bool = False
    budget_exceeded: bool = False
    interrupted: bool = False
    duration_s: Secs = 0.0
    changed_files: int = 0
    cost_usd: float = 0.0
    finished_at: AwareDatetime
