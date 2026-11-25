"""Photo posts (slides + soundtrack), and fallback for videos yt-dlp cannot extract. A subprocess (GPL)."""

from __future__ import annotations

import json
from typing import ClassVar

from mkb.config import Secrets, Settings
from mkb.errors import ExtractorBroken
from mkb.fsutil import Workspace
from mkb.models import Discovered, MediaBundle, VideoMeta
from mkb.net import gallerydl_args
from mkb.proc import run
from mkb.types import DataPolicy, Lane, utcnow

IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp")
AUDIO_SUFFIXES = (".mp3", ".m4a", ".aac")
VIDEO_SUFFIXES = (".mp4", ".mov", ".webm")


class GalleryDlDownloader:
    name: ClassVar[str] = "gallery-dl"
    lane: ClassVar[Lane] = Lane.IO
    data_policy: ClassVar[DataPolicy] = DataPolicy.LOCAL

    def __init__(self, settings: Settings, secrets: Secrets) -> None:
        self._args = gallerydl_args(settings)
        self._ver: str | None = None

    def version(self) -> str:
        if self._ver is None:
            self._ver = "gallery-dl/" + run(["gallery-dl", "--version"], timeout=30).stdout.strip()
        return self._ver

    def can_fetch(self, item: Discovered) -> bool:
        return item.kind == "photo" and item.local_path is None

    def fetch(self, item: Discovered, ws: Workspace) -> MediaBundle:
        run(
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
