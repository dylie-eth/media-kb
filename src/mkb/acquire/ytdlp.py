"""yt-dlp: flat discovery of collections, profiles and URLs (no media), and video download (one reused
YoutubeDL on the IO lane thread)."""

from __future__ import annotations

import importlib.metadata
from pathlib import Path
from typing import Any, ClassVar

import yt_dlp

from mkb.core.config import Secrets, Settings
from mkb.core.errors import ExtractorBroken, ItemError, classify
from mkb.core.fsutil import Workspace
from mkb.core.models import (
    CaptionTrack,
    CollectionRef,
    CollectionSrc,
    Cursor,
    Discovered,
    DiscoveryPage,
    MediaBundle,
    ProfileSrc,
    SourceKind,
    SourceSpec,
    VideoMeta,
)
from mkb.core.paths import AUDIO_SUFFIXES
from mkb.core.types import DataPolicy, KbName, Lane, utcnow
from mkb.runtime.net import call, ytdlp_params


class YtDlpCollector:
    name: ClassVar[str] = "yt-dlp"
    kinds: ClassVar[frozenset[SourceKind]] = frozenset({"collection", "profile"})
    lane: ClassVar[Lane] = Lane.IO
    data_policy: ClassVar[DataPolicy] = DataPolicy.LOCAL

    def __init__(self, settings: Settings, secrets: Secrets) -> None:
        self._params = {**ytdlp_params(settings), "extract_flat": "in_playlist", "skip_download": True}

    def version(self) -> str:
        return f"yt-dlp/{importlib.metadata.version('yt-dlp')}"

    def discover(self, kb: KbName, source: SourceSpec, cursor: Cursor | None) -> DiscoveryPage:
        """One URL per page: a collection is one page; a profile source with N URLs is N pages."""
        match source:
            case CollectionSrc():
                urls = [str(source.url)]
            case ProfileSrc():
                urls = [str(u) for u in source.urls]
            case _:
                raise TypeError(f"yt-dlp collector cannot read {source.kind} sources")
        i = int(cursor.value) if cursor else 0
        params: dict[str, Any] = dict(self._params)
        if source.limit:
            params["playlistend"] = source.limit
        with yt_dlp.YoutubeDL(params) as ydl:  # pyright: ignore[reportArgumentType]

            def extract() -> Any:
                try:
                    return ydl.extract_info(urls[i], download=False)
                except Exception as e:
                    raise classify(e) from e

            info = call(extract)
        raw: dict[str, Any] = dict(info or {})
        entries: list[dict[str, Any]] = [dict(e) for e in raw.get("entries") or [raw] if isinstance(e, dict)]
        now = utcnow()
        items: list[Discovered] = []
        for pos, entry in enumerate(entries, 1):
            ref = CollectionRef(
                kb=kb,
                source_id=source.id,
                source_kind=source.kind,
                discovered_via=self.version(),
                locator=urls[i],
                position=pos,
            )
            try:
                d = Discovered.from_ytdlp_entry(entry, ref, now)
            except ValueError:
                continue  # not a TikTok video id (e.g. a live or an ad); skip at the boundary
            if source.since and d.posted_at and d.posted_at.date() < source.since:
                continue
            items.append(d)
        nxt = Cursor(value=str(i + 1)) if i + 1 < len(urls) else None
        return DiscoveryPage(items=tuple(items), next_cursor=nxt)


def caption_tracks(info: dict[str, Any]) -> tuple[CaptionTrack, ...]:
    """Pure: yt-dlp `requested_subtitles` -> caption tracks on disk."""
    auto = set((info.get("automatic_captions") or {}).keys())
    out: list[CaptionTrack] = []
    for lang, sub in sorted((info.get("requested_subtitles") or {}).items()):
        path = sub.get("filepath") if isinstance(sub, dict) else None
        code = str(lang).split("-")[0].lower()
        if path and Path(path).exists() and code.isalpha() and 2 <= len(code) <= 3:
            out.append(CaptionTrack(lang=code, kind="auto" if lang in auto else "creator", path=Path(path)))
    return tuple(out)


def _photo_post(info: dict[str, Any], media: Path) -> bool:
    """yt-dlp often returns a photo carousel as a single audio file with no /photo/ URL."""
    if info.get("_type") == "playlist" or "/photo/" in str(info.get("webpage_url", "")):
        return True
    return media.suffix.lower() in AUDIO_SUFFIXES


class YtDlpDownloader:
    name: ClassVar[str] = "yt-dlp"
    lane: ClassVar[Lane] = Lane.IO
    data_policy: ClassVar[DataPolicy] = DataPolicy.LOCAL

    def __init__(self, settings: Settings, secrets: Secrets) -> None:
        self._params: dict[str, Any] = {
            **ytdlp_params(settings),
            "format": "b[height<=1080][vcodec!=none]/bv*[height<=1080]+ba/b",
            "writesubtitles": True,
            "writeautomaticsub": True,
            "subtitleslangs": ["all", "-live_chat"],
            "subtitlesformat": "vtt/srt/best",
            "overwrites": True,
            "max_filesize": 500 * 1024 * 1024,
        }
        self._ydl: yt_dlp.YoutubeDL | None = None

    def version(self) -> str:
        return f"yt-dlp/{importlib.metadata.version('yt-dlp')}"

    def can_fetch(self, item: Discovered) -> bool:
        return item.kind == "video" and item.local_path is None

    def fetch(self, item: Discovered, ws: Workspace) -> MediaBundle:
        if self._ydl is None:  # created on the IO thread on first use, then reused
            self._ydl = yt_dlp.YoutubeDL(self._params)  # pyright: ignore[reportArgumentType]
        ydl = self._ydl
        ydl.params["outtmpl"] = {
            "default": str(ws.path / "video.%(ext)s"),
            "subtitle": str(ws.path / "subs.%(ext)s"),
        }
        ydl.params["paths"] = {"home": str(ws.path)}

        def extract() -> Any:
            try:
                return ydl.extract_info(str(item.url), download=True)
            except Exception as e:
                raise classify(e) from e

        info = call(extract)
        if not info:
            raise ExtractorBroken("yt-dlp returned no info")
        info_d: dict[str, Any] = dict(info)
        files = [Path(f["filepath"]) for f in info_d.get("requested_downloads") or [] if f.get("filepath")]
        video = next((f for f in files if f.exists()), None)
        if video is None or _photo_post(info_d, video):
            raise ExtractorBroken("photo post: needs gallery-dl")
        try:
            meta = VideoMeta.from_info(info_d, item, utcnow())
        except ValueError as e:
            raise ItemError(f"unexpected yt-dlp info: {e}") from e
        return MediaBundle(video=video, info=meta, captions=caption_tracks(info_d), tool=self.version())
