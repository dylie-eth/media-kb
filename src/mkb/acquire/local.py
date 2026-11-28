"""URL lists, and local video files (fixtures, tests, manual drops) with their own 'downloader'."""

from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar

from mkb.core.config import Secrets, Settings
from mkb.core.errors import ConfigError, Unavailable
from mkb.core.fsutil import Workspace
from mkb.core.models import (
    CollectionRef,
    Cursor,
    Discovered,
    DiscoveryPage,
    LocalFilesSrc,
    MediaBundle,
    SourceKind,
    SourceSpec,
    UrlsSrc,
    VideoMeta,
)
from mkb.core.paths import AUDIO_SUFFIXES, IMAGE_SUFFIXES, VIDEO_SUFFIXES
from mkb.core.types import DataPolicy, KbName, Lane, utcnow


class UrlListCollector:
    name: ClassVar[str] = "url-list"
    kinds: ClassVar[frozenset[SourceKind]] = frozenset({"urls"})
    lane: ClassVar[Lane] = Lane.IO
    data_policy: ClassVar[DataPolicy] = DataPolicy.LOCAL

    def __init__(self, settings: Settings, secrets: Secrets) -> None:
        pass

    def version(self) -> str:
        return "url-list/1"

    def discover(self, kb: KbName, source: SourceSpec, cursor: Cursor | None) -> DiscoveryPage:
        if not isinstance(source, UrlsSrc):
            raise TypeError(f"url-list collector cannot read {source.kind} sources")
        if not source.path.exists():
            raise ConfigError(f"url list not found: {source.path}")
        items: list[Discovered] = []
        lines = [ln.strip() for ln in source.path.read_text().splitlines()]
        for pos, url in enumerate((u for u in lines if u and not u.startswith("#")), 1):
            ref = CollectionRef(
                kb=kb,
                source_id=source.id,
                source_kind="urls",
                discovered_via=self.version(),
                locator=source.path.name,
                position=pos,
            )
            d = Discovered.from_url(url, ref)
            if d is not None and d.key not in {i.key for i in items}:
                items.append(d)
        return DiscoveryPage(items=tuple(items[: source.limit] if source.limit else items), next_cursor=None)


def _copy(src: Path, dest: Path) -> Path:
    shutil.copy2(src, dest)
    return dest


def _info_for(path: Any) -> dict[str, Any]:
    side = path.with_suffix(".info.json")
    return json.loads(side.read_text()) if side.exists() else {}


class LocalFilesCollector:
    """A directory of `<video_id>.mp4` files, or `<video_id>/` photo-post folders (images + optional audio),
    each with an optional `<video_id>.info.json` (yt-dlp shape).
    """

    name: ClassVar[str] = "local-files"
    kinds: ClassVar[frozenset[SourceKind]] = frozenset({"local-files"})
    lane: ClassVar[Lane] = Lane.IO
    data_policy: ClassVar[DataPolicy] = DataPolicy.LOCAL

    def __init__(self, settings: Settings, secrets: Secrets) -> None:
        pass

    def version(self) -> str:
        return "local-files/1"

    def discover(self, kb: KbName, source: SourceSpec, cursor: Cursor | None) -> DiscoveryPage:
        if not isinstance(source, LocalFilesSrc):
            raise TypeError(f"local-files collector cannot read {source.kind} sources")
        files = sorted(
            p for p in source.path.iterdir() if p.suffix.lower() in VIDEO_SUFFIXES and p.stem.isdigit()
        )
        albums = sorted(
            p
            for p in source.path.iterdir()
            if p.is_dir()
            and p.name.isdigit()
            and any(c.suffix.lower() in IMAGE_SUFFIXES for c in p.iterdir() if c.is_file())
        )
        now = utcnow()
        items: list[Discovered] = []
        for pos, p in enumerate(files + albums, 1):
            ref = CollectionRef(
                kb=kb,
                source_id=source.id,
                source_kind="local-files",
                discovered_via=self.version(),
                locator=source.path.name,
                position=pos,
            )
            vid = p.stem if p.is_file() else p.name
            side = source.path / f"{vid}.info.json" if p.is_dir() else None
            info = {
                "id": vid,
                **(
                    json.loads(side.read_text())
                    if side and side.exists()
                    else _info_for(p)
                    if p.is_file()
                    else {}
                ),
            }
            d = Discovered.from_ytdlp_entry(info, ref, now)
            if p.is_dir():
                d = d.model_copy(update={"kind": "photo", "local_path": p.resolve()})
            else:
                d = d.model_copy(update={"local_path": p.resolve()})
            items.append(d)
        return DiscoveryPage(items=tuple(items[: source.limit] if source.limit else items), next_cursor=None)


class LocalFileDownloader:
    name: ClassVar[str] = "local-file"
    lane: ClassVar[Lane] = Lane.IO
    data_policy: ClassVar[DataPolicy] = DataPolicy.LOCAL

    def __init__(self, settings: Settings, secrets: Secrets, now: datetime | None = None) -> None:
        self._now = now

    def version(self) -> str:
        return "local-file/1"

    def can_fetch(self, item: Discovered) -> bool:
        return item.local_path is not None

    def fetch(self, item: Discovered, ws: Workspace) -> MediaBundle:
        if item.local_path is None or not item.local_path.exists():
            raise Unavailable(f"local file missing: {item.local_path}")
        src = item.local_path
        if src.is_dir():
            images = tuple(
                _copy(p, ws.file(p.name))
                for p in sorted(src.iterdir())
                if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES
            )
            audio_src = next(
                (p for p in sorted(src.iterdir()) if p.is_file() and p.suffix.lower() in AUDIO_SUFFIXES),
                None,
            )
            audio = _copy(audio_src, ws.file(audio_src.name)) if audio_src else None
            side = src.parent / f"{src.name}.info.json"
            info = json.loads(side.read_text()) if side.exists() else {}
            d = item.model_copy(update={"kind": "photo"})
            meta = VideoMeta.from_info(info, d, self._now or utcnow())
            return MediaBundle(video=None, images=images, audio_src=audio, info=meta, tool=self.version())
        dst = ws.file("video" + src.suffix)
        shutil.copyfile(src, dst)
        info = _info_for(src)  # duration is probed by the pipeline when missing
        meta = VideoMeta.from_info(info, item, self._now or utcnow())
        return MediaBundle(video=dst, info=meta, tool=self.version())
