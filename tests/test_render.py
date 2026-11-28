"""Rendered notes are the product: snapshot them, and check the invariants every note must hold."""

from __future__ import annotations

from pathlib import Path

import pytest
from syrupy.assertion import SnapshotAssertion

from mkb.core.fsutil import split_frontmatter
from mkb.core.models import VideoRecord
from mkb.kb.render import qmd_metadata, render_note, render_sidecar
from mkb.kb.validate import validate_bundle
from mkb.kb.write import KbWriter
from tests.records import T0, variants

VARIANTS = variants()


@pytest.mark.parametrize("name", sorted(VARIANTS))
def test_note_snapshot(name: str, snapshot: SnapshotAssertion) -> None:
    assert render_note(VARIANTS[name], "fitness").content.decode() == snapshot


@pytest.mark.parametrize("name", sorted(VARIANTS))
def test_sidecar_roundtrips_to_identical_note(name: str) -> None:
    rec = VARIANTS[name]
    back = VideoRecord.model_validate_json(render_sidecar(rec).content)
    assert render_note(back, "fitness").content == render_note(rec, "fitness").content


@pytest.mark.parametrize("name", sorted(VARIANTS))
def test_qmd_metadata_is_flat_and_never_empty(name: str) -> None:
    meta = qmd_metadata(VARIANTS[name])
    for k, v in meta.items():
        assert v not in (None, "", []), k
        assert isinstance(v, str | int | float | bool | list), k
        if isinstance(v, list):
            assert all(isinstance(x, str) for x in v), k


def test_frontmatter_has_okf_fields_and_links_resolve(tmp_path: Path) -> None:
    w = KbWriter(tmp_path, T0)
    w.apply([c for r in VARIANTS.values() for c in (render_note(r, "fitness"), render_sidecar(r))])
    (tmp_path / "index.md").write_text("---\nokf_version: '0.3'\ntitle: t\n---\n")
    for p in (tmp_path / "notes").rglob("*.md"):
        fm, body = split_frontmatter(p.read_text())
        assert fm["type"] == "Video" and fm["title"] and fm["resource"].startswith("https://www.tiktok.com/")
        assert "[[" not in body
    problems = [p for p in validate_bundle(tmp_path) if "creators/" not in p.message]
    assert problems == [] or all("manifest" in p.message or "wiki" in p.message for p in problems), problems


def test_gap_and_gone_are_visible_to_reader() -> None:
    assert "summary" in render_note(VARIANTS["summary_gap"], "fitness").content.decode().lower()
    gone = render_note(VARIANTS["gone"], "fitness").content.decode()
    assert "no longer available" in gone.lower() or "status: deprecated" in gone
