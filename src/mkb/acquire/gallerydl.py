"""gallery-dl: liked/saved lists (`-j`, no media, list owner's cookies), photo posts (slides + soundtrack),
and fallback download for videos yt-dlp cannot extract.

gallery-dl is GPL-2.0, so it stays a separate program (uv tool install gallery-dl)."""

from __future__ import annotations

import json
from typing import Any, ClassVar

from mkb.core.config import Secrets, Settings
from mkb.core.errors import ConfigError, ExtractorBroken
from mkb.core.fsutil import Workspace
from mkb.core.models import (
    CollectionRef,
    Cursor,
    Discovered,
    DiscoveryPage,
    MediaBundle,
    OwnListSrc,
    SourceKind,
    SourceSpec,
    VideoMeta,
)
from mkb.core.paths import AUDIO_SUFFIXES, IMAGE_SUFFIXES, VIDEO_SUFFIXES
from mkb.core.types import DataPolicy, KbName, Lane, utcnow
from mkb.runtime.net import call, gallerydl_args
from mkb.runtime.proc import run

_QUEUE, _DIRECTORY, _URL = 6, 2, 3  # gallery-dl Message types in -j output


def gallerydl_version() -> str:
    out = run(["gallery-dl", "--version"], timeout=30).stdout.strip()
    return f"gallery-dl/{out}"


def parse_dump(messages: list[Any], ref_for: Any, now: Any) -> list[Discovered]:
    """Pure: gallery-dl -j messages -> unique Discovered items in list order."""
    seen: dict[str, Discovered] = {}
    for msg in messages:
        if not isinstance(msg, list) or not msg:
            continue
        kind, rest = msg[0], msg[1:]
        kw: dict[str, Any] = next((x for x in reversed(rest) if isinstance(x, dict)), {})
        url = next((x for x in rest if isinstance(x, str)), "")
        ref = ref_for(len(seen) + 1)
        d: Discovered | None = None
        try:
            if kw.get("id") and kw.get("author"):
                d = Discovered.from_gallerydl(kw, ref, now)
            elif kind == _QUEUE and url:
                d = Discovered.from_url(url, ref)
        except ValueError:
            d = None
        if d is not None and d.key not in seen:
            seen[d.key] = d
    return list(seen.values())


class GalleryDlCollector:
    name: ClassVar[str] = "gallery-dl"
    kinds: ClassVar[frozenset[SourceKind]] = frozenset({"liked", "saved"})
    lane: ClassVar[Lane] = Lane.IO
    data_policy: ClassVar[DataPolicy] = DataPolicy.LOCAL

    def __init__(self, settings: Settings, secrets: Secrets) -> None:
        if settings.network.cookies_file is None:
            raise ConfigError("liked/saved sources need network.cookies_file")
        self._args = gallerydl_args(settings)

    def version(self) -> str:
        return gallerydl_version()

    def discover(self, kb: KbName, source: SourceSpec, cursor: Cursor | None) -> DiscoveryPage:
        if not isinstance(source, OwnListSrc):
            raise TypeError(f"gallery-dl collector cannot read {source.kind} sources")
        url = f"https://www.tiktok.com/{source.user}/{source.kind}"
        argv = ["gallery-dl", "-j", *self._args]
        if source.limit:
            argv += ["--range", f"1-{source.limit}"]
        out = call(run, [*argv, url], timeout=900).stdout
        via = self.version()

        def ref_for(pos: int) -> CollectionRef:
            return CollectionRef(
                kb=kb,
                source_id=source.id,
                source_kind=source.kind,
                discovered_via=via,
                locator=url,
                position=pos,
            )

        items = parse_dump(json.loads(out or "[]"), ref_for, utcnow())
        if source.since:
            items = [d for d in items if not d.posted_at or d.posted_at.date() >= source.since]
        return DiscoveryPage(items=tuple(items), next_cursor=None)


class GalleryDlDownloader:
    name: ClassVar[str] = "gallery-dl"
    lane: ClassVar[Lane] = Lane.IO
    data_policy: ClassVar[DataPolicy] = DataPolicy.LOCAL

    def __init__(self, settings: Settings, secrets: Secrets) -> None:
        self._args = gallerydl_args(settings)
        self._ver: str | None = None

    def version(self) -> str:
        if self._ver is None:
            self._ver = gallerydl_version()
        return self._ver

    def can_fetch(self, item: Discovered) -> bool:
        return item.kind == "photo" and item.local_path is None

    def fetch(self, item: Discovered, ws: Workspace) -> MediaBundle:
        call(
            run,
            [
                "gallery-dl",
                *self._args,
                "-D",
                str(ws.path),
                "-f",
                "{num:>03}.{extension}",
                "--write-info-json",
                "-o",
                "tiktok.audio=true",
                "-o",
                "tiktok.videos=true",
                str(item.url),
            ],
            timeout=600,
        )
        files = sorted(p for p in ws.path.iterdir() if p.is_file())
        images = tuple(p for p in files if p.suffix.lower() in IMAGE_SUFFIXES)
        audio = next((p for p in files if p.suffix.lower() in AUDIO_SUFFIXES), None)
        video = next((p for p in files if p.suffix.lower() in VIDEO_SUFFIXES), None)
        info_file = next((p for p in files if p.name.endswith("info.json")), None)
        kw = json.loads(info_file.read_text()) if info_file else {}
        now = utcnow()
        d = Discovered.from_gallerydl(kw, item.ref, now) if kw.get("id") and kw.get("author") else item
        meta = VideoMeta.from_info(
            {},
            d.model_copy(update={"kind": "video" if video else "photo", "stats": item.stats or d.stats}),
            now,
        )
        if video is not None:
            return MediaBundle(video=video, info=meta, tool=self.version())
        if not images:
            raise ExtractorBroken("gallery-dl produced no media")
        return MediaBundle(video=None, images=images, audio_src=audio, info=meta, tool=self.version())
