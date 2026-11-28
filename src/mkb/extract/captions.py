"""Platform captions (WebVTT/SRT) into a Transcript: free and often accurate, so they come first."""

from __future__ import annotations

import re
from collections.abc import Sequence

from mkb.core.models import CaptionTrack, Segment, Transcript

_TIME = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{3})\s*-->\s*(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{3})")
_TAG = re.compile(r"<[^>]+>")


def _secs(h: str | None, m: str, s: str, ms: str) -> float:
    return int(h or 0) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000


def parse_cues(text: str) -> list[Segment]:
    segs: list[Segment] = []
    lines = text.replace("\r\n", "\n").split("\n")
    i = 0
    while i < len(lines):
        m = _TIME.search(lines[i])
        if not m:
            i += 1
            continue
        g = m.groups()
        start, end = _secs(*g[:4]), _secs(*g[4:])
        i += 1
        body: list[str] = []
        while i < len(lines) and lines[i].strip():
            body.append(_TAG.sub("", lines[i]).strip())
            i += 1
        txt = " ".join(b for b in body if b)
        if txt and (not segs or segs[-1].text != txt):
            segs.append(Segment(start_s=start, end_s=max(end, start), text=txt))
    return segs


def transcript_from_captions(tracks: Sequence[CaptionTrack], lang_hint: str | None) -> Transcript | None:
    """Prefer the creator's track, then auto; prefer the video's language. None if nothing usable."""
    if not tracks:
        return None

    def rank(t: CaptionTrack) -> tuple[int, int]:
        return (
            0 if lang_hint and t.lang.split("-")[0] == lang_hint.split("-")[0] else 1,
            0 if t.kind == "creator" else 1,
        )

    for track in sorted(tracks, key=rank):
        segs = parse_cues(track.path.read_text(errors="replace"))
        if segs:
            return Transcript(
                source="platform_captions",
                language=track.lang.split("-")[0].lower(),
                model=f"tiktok-captions:{track.kind}",
                segments=tuple(segs),
            )
    return None
