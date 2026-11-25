"""manifest.jsonl: a projection of state + sidecars, sorted by video_id."""

from __future__ import annotations

from pathlib import Path

from mkb.models import ManifestRow, VideoRecord


def read_manifest(kb_dir: Path) -> list[ManifestRow]:
    path = kb_dir / "manifest.jsonl"
    if not path.exists():
        return []
    return [ManifestRow.model_validate_json(line) for line in path.read_text().splitlines() if line.strip()]


def read_records(kb_dir: Path) -> list[VideoRecord]:
    """Every sidecar under videos/, parsed at the boundary."""
    return [
        VideoRecord.model_validate_json(p.read_text()) for p in sorted((kb_dir / "videos").glob("*/*.json"))
    ]
