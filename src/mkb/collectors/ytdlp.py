"""Collections, profiles and single URLs through yt-dlp flat extraction (no media)."""

from __future__ import annotations

import importlib.metadata
from typing import Any, ClassVar

import yt_dlp

from mkb.config import Secrets, Settings
from mkb.errors import classify
from mkb.models import (
    CollectionRef,
    CollectionSrc,
    Cursor,
    Discovered,
    DiscoveryPage,
    ProfileSrc,
    SourceKind,
    SourceSpec,
)
from mkb.net import call, ytdlp_params
from mkb.types import DataPolicy, KbName, Lane, utcnow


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
