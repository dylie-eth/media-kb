"""manifest.jsonl: a projection of state + sidecars, sorted by video_id."""

from __future__ import annotations

from pathlib import Path

from mkb.core.fsutil import jsonl_lines
from mkb.core.models import ManifestRow, VideoRecord
from mkb.core.paths import MANIFEST, sidecar_paths


def read_manifest(kb_dir: Path) -> list[ManifestRow]:
    path = kb_dir / MANIFEST
    if not path.exists():
        return []
    return [ManifestRow.model_validate_json(line) for _, line in jsonl_lines(path.read_text())]


def read_records(kb_dir: Path) -> list[VideoRecord]:
    """Every sidecar under notes/, parsed at the boundary."""
    return [VideoRecord.model_validate_json(p.read_text()) for p in sidecar_paths(kb_dir)]
