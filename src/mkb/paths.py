"""KB bundle paths. One place, so the tree is not re-decided in every module.

Notes are grouped by posted year (`notes/YYYY/<id>.md`), not by creator handle.
A handle can change; the year (from posted_at, or the TikTok id) cannot. Sidecars
sit next to their notes. qmd already filters by creator through frontmatter.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Final

NOTES: Final = "notes"
WIKI: Final = "wiki"
MANIFEST: Final = "manifest.jsonl"
INDEX: Final = "index.md"
LOG: Final = "log.md"
QMD_MASK: Final = f"{INDEX},{NOTES}/**/*.md,{WIKI}/**/*.md"
NOTE_FILE: Final = re.compile(rf"{NOTES}/\d{{4}}/(\d{{15,20}})\.md$")

_LEGACY_NOTES = "videos"


def note_relpath(year: int, video_id: str) -> str:
    return f"{NOTES}/{year}/{video_id}.md"


def sidecar_relpath(year: int, video_id: str) -> str:
    return f"{NOTES}/{year}/{video_id}.json"


def migrate_videos_dir(kb_dir: Path) -> bool:
    """Rename a pre-layout-change `videos/` folder to `notes/`. No-op if `notes/` exists."""
    old, new = kb_dir / _LEGACY_NOTES, kb_dir / NOTES
    if old.is_dir() and not new.exists():
        old.rename(new)
        return True
    return False


def find_sidecar(kb_dir: Path, video_id: str) -> Path | None:
    migrate_videos_dir(kb_dir)
    found = sorted((kb_dir / NOTES).glob(f"*/{video_id}.json"))
    return found[0] if found else None


def sidecar_paths(kb_dir: Path) -> list[Path]:
    migrate_videos_dir(kb_dir)
    return sorted((kb_dir / NOTES).glob("*/*.json"))
