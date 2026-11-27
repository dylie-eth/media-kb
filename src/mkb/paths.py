"""KB bundle paths. One place, so the tree is not re-decided in every module.

Notes live at `notes/<folder>/<id>.md` with the sidecar beside them. Kept downloads
live at `media/<folder>/<id>.<ext>` (photo posts: `media/<folder>/<id>/`). The folder
is a slug-safe creator handle, or the TikTok author id if there is no handle, or `_unknown`.
Creators are keyed by that author id, so a handle change renames the folder.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

NOTES: Final = "notes"
WIKI: Final = "wiki"
MEDIA: Final = "media"
MANIFEST: Final = "manifest.jsonl"
INDEX: Final = "index.md"
LOG: Final = "log.md"
UNKNOWN: Final = "_unknown"
QMD_MASK: Final = f"{INDEX},{NOTES}/**/*.md,{WIKI}/**/*.md"
MEDIA_SUFFIXES: Final = frozenset(
    {
        ".mp4",
        ".m4a",
        ".mp3",
        ".webm",
        ".mov",
        ".mkv",
        ".wav",
        ".aac",
        ".part",
        ".jpg",
        ".jpeg",
        ".png",
        ".webp",
        ".gif",
        ".heic",
    }
)
NOTE_FILE: Final = re.compile(rf"{NOTES}/[^/]+/(\d{{15,20}})\.md$")

_UNSAFE = re.compile(r"[^a-z0-9._-]+")


def slug_safe(value: str) -> str:
    """Lowercase, strip a leading @, and drop characters that do not belong in a folder name."""
    return _UNSAFE.sub("-", value.removeprefix("@").lower()).strip(".-")


def note_folder(handle: str | None, user_id: str | None) -> str:
    if handle and (slug := slug_safe(handle)):
        return slug
    if user_id and (slug := slug_safe(user_id)):
        return slug
    return UNKNOWN


def note_relpath(handle: str | None, user_id: str | None, video_id: str) -> str:
    return f"{NOTES}/{note_folder(handle, user_id)}/{video_id}.md"


def sidecar_relpath(handle: str | None, user_id: str | None, video_id: str) -> str:
    return note_relpath(handle, user_id, video_id).removesuffix(".md") + ".json"


def find_sidecar(kb_dir: Path, video_id: str) -> Path | None:
    found = sorted((kb_dir / NOTES).glob(f"*/{video_id}.json"))
    return found[0] if found else None


def sidecar_paths(kb_dir: Path) -> list[Path]:
    return sorted((kb_dir / NOTES).glob("*/*.json"))


def media_file_relpath(handle: str | None, user_id: str | None, video_id: str, suffix: str) -> str:
    ext = suffix if suffix.startswith(".") else f".{suffix}"
    return f"{MEDIA}/{note_folder(handle, user_id)}/{video_id}{ext.lower()}"


def media_dir_relpath(handle: str | None, user_id: str | None, video_id: str) -> str:
    return f"{MEDIA}/{note_folder(handle, user_id)}/{video_id}"


def find_media(kb_dir: Path, video_id: str) -> Path | None:
    """A kept file `media/<folder>/<id>.<ext>`, or a photo-post directory `media/<folder>/<id>/`."""
    root = kb_dir / MEDIA
    if not root.is_dir():
        return None
    files = [
        p for p in sorted(root.glob(f"*/{video_id}.*")) if p.is_file() and p.suffix.lower() in MEDIA_SUFFIXES
    ]
    if files:
        return files[0]
    dirs = [p for p in sorted(root.glob(f"*/{video_id}")) if p.is_dir()]
    return dirs[0] if dirs else None


def relocate_media_folder(kb_dir: Path, old_folder: str, new_folder: str) -> None:
    if old_folder == new_folder:
        return
    src = kb_dir / MEDIA / old_folder
    dest = kb_dir / MEDIA / new_folder
    if not src.is_dir():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.exists():
        src.rename(dest)
        return
    for child in list(src.iterdir()):
        target = dest / child.name
        if not target.exists():
            child.rename(target)
    if src.is_dir() and not any(src.iterdir()):
        src.rmdir()


def relocate_by_uid(kb_dir: Path, current: Mapping[str, str]) -> tuple[str, ...]:
    """Move a creator's notes folder (and wiki page) when `current` has a new handle for their uid.

    `current` maps TikTok author id → current handle. Sidecar handles are patched to match.
    Idempotent: a second call with the same map moves nothing and writes nothing.
    """
    if not current:
        return ()
    # uid -> new handle, already the caller's map; ignore empty ids
    wanted = {uid: handle for uid, handle in current.items() if uid and handle}
    groups: dict[tuple[str, str, str], list[Path]] = defaultdict(list)
    # (uid, old_folder, new_folder) -> sidecars
    for side in sidecar_paths(kb_dir):
        handle, uid, _vid = _creator_fields(side)
        if uid is None or uid not in wanted:
            continue
        new_folder = note_folder(wanted[uid], uid)
        old_folder = side.parent.name
        if old_folder == new_folder and handle == wanted[uid]:
            continue
        groups[(uid, old_folder, new_folder)].append(side)

    moved: list[str] = []
    for (uid, old_folder, new_folder), sides in sorted(groups.items()):
        dest_dir = kb_dir / NOTES / new_folder
        src_dir = kb_dir / NOTES / old_folder
        located = list(sides)
        if old_folder != new_folder:
            others = [p for p in src_dir.glob("*.json") if p not in sides] if src_dir.is_dir() else []
            if not dest_dir.exists() and not others and src_dir.is_dir():
                dest_dir.parent.mkdir(parents=True, exist_ok=True)
                src_dir.rename(dest_dir)
                located = [dest_dir / f"{side.stem}.json" for side in sides]
            else:
                located = []
                for side in sides:
                    dest = dest_dir / side.name
                    move_note_pair(side, dest)
                    located.append(dest)
            _move_wiki_creator(kb_dir, old_folder, new_folder)
            relocate_media_folder(kb_dir, old_folder, new_folder)
        for side in located:
            if _patch_sidecar_handle(side, wanted[uid]) or old_folder != new_folder:
                moved.append(side.stem)
    return tuple(sorted(set(moved)))


def _move_wiki_creator(kb_dir: Path, old_folder: str, new_folder: str) -> None:
    if old_folder == new_folder:
        return
    src = kb_dir / WIKI / "creators" / f"{old_folder}.md"
    dest = kb_dir / WIKI / "creators" / f"{new_folder}.md"
    if not src.exists() or dest.exists():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    src.rename(dest)


def move_note_pair(src_sidecar: Path, dest_sidecar: Path) -> None:
    if src_sidecar.resolve() == dest_sidecar.resolve():
        return
    dest_sidecar.parent.mkdir(parents=True, exist_ok=True)
    src_note = src_sidecar.with_suffix(".md")
    dest_note = dest_sidecar.with_suffix(".md")
    if dest_sidecar.exists():
        src_sidecar.unlink()
    else:
        src_sidecar.rename(dest_sidecar)
    if src_note.exists():
        if dest_note.exists():
            src_note.unlink()
        else:
            src_note.rename(dest_note)
    parent = src_sidecar.parent
    if parent.is_dir() and not any(parent.iterdir()):
        parent.rmdir()


def _creator_fields(side: Path) -> tuple[str | None, str | None, str]:
    try:
        data: Any = json.loads(side.read_text())
    except (OSError, json.JSONDecodeError):
        return None, None, side.stem
    attr = data.get("attribution") if isinstance(data, dict) else None
    if not isinstance(attr, dict):
        return None, None, side.stem
    raw_creator = attr.get("creator")
    creator = raw_creator if isinstance(raw_creator, dict) else {}
    handle = creator.get("handle")
    uid = creator.get("platform_user_id")
    vid = attr.get("video_id")
    return (
        handle if isinstance(handle, str) else None,
        uid if isinstance(uid, str) else None,
        vid if isinstance(vid, str) else side.stem,
    )


def _patch_sidecar_handle(side: Path, handle: str) -> bool:
    try:
        data: Any = json.loads(side.read_text())
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(data, dict):
        return False
    changed = False
    for key in ("attribution", "meta"):
        block = data.get(key)
        if not isinstance(block, dict):
            continue
        creator = block.get("creator")
        if isinstance(creator, dict) and creator.get("handle") != handle:
            creator["handle"] = handle
            changed = True
    if changed:
        side.write_text(json.dumps(data, indent=1) + "\n")
    return changed
