"""The only writer of kbs/. Atomic, write-if-changed, keeps generated.at when nothing else changed."""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Final

from mkb.fsutil import atomic_write
from mkb.kb.render import GENERATED_AT
from mkb.models import FileChange, WriteReport

MEDIA_SUFFIXES: Final = frozenset(
    {
        ".mp4",
        ".m4a",
        ".mp3",
        ".webm",
        ".mov",
        ".wav",
        ".part",
        ".jpg",
        ".jpeg",
        ".png",
        ".webp",
        ".gif",
        ".heic",
    }
)
_AT = re.compile(rb"^  at: '?([0-9TZ:+.-]+)'?$", re.MULTILINE)
_REGION = re.compile(r"(<!-- mkb:(\w+) -->)(.*?)(<!-- /mkb:\2 -->)", re.DOTALL)


class KbWriter:
    def __init__(self, kb_dir: Path, now: datetime) -> None:
        self.kb_dir = kb_dir.resolve()
        self._now = now.isoformat().replace("+00:00", "Z").encode()

    def _target(self, rel: str) -> Path:
        p = (self.kb_dir / rel).resolve()
        if not p.is_relative_to(self.kb_dir):
            raise ValueError(f"refusing to write outside the KB: {rel}")
        if p.suffix.lower() in MEDIA_SUFFIXES:
            raise ValueError(f"refusing to write media into a KB: {rel}")
        return p

    def apply(self, changes: Iterable[FileChange]) -> WriteReport:
        written: list[str] = []
        unchanged = 0
        for ch in changes:
            path = self._target(ch.path)
            old = path.read_bytes() if path.exists() else None
            new = ch.content
            if GENERATED_AT.encode() in new:
                m = _AT.search(old) if old else None
                if m is not None and old == new.replace(GENERATED_AT.encode(), m.group(1)):
                    unchanged += 1
                    continue
                new = new.replace(GENERATED_AT.encode(), self._now)
            if old == new:
                unchanged += 1
                continue
            atomic_write(path, new)
            written.append(ch.path)
        return WriteReport(written=tuple(written), unchanged=unchanged)

    def append_log(self, date: str, line: str) -> None:
        """log.md: newest date first (OKF §9); one entry per run that changed something."""
        path = self._target("log.md")
        text = path.read_text() if path.exists() else "# Directory Update Log\n"
        head, _, rest = text.partition("\n")
        if rest.lstrip().startswith(f"## {date}\n"):
            body = rest.lstrip()[len(f"## {date}\n") :]
            new = f"{head}\n\n## {date}\n{line}\n{body}"
        else:
            new = f"{head}\n\n## {date}\n{line}\n{rest.lstrip() and chr(10) + rest.lstrip()}"
        atomic_write(path, (new.rstrip() + "\n").encode())


def merge_regions(existing: str | None, generated: str) -> str:
    """Replace only <!-- mkb:x --> regions of an existing page; text outside them is the human's."""
    if not existing:
        return generated
    fresh = {m.group(2): m.group(0) for m in _REGION.finditer(generated)}
    merged = _REGION.sub(lambda m: fresh.get(m.group(2), m.group(0)), existing)
    head_new, _, _ = generated.partition("\n---\n\n")
    _, sep, body_old = merged.partition("\n---\n\n")
    return f"{head_new}\n---\n\n{body_old}" if sep and generated.startswith("---\n") else merged
