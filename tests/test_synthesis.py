"""Agent-written syntheses (`mkb fill put --stage synthesis`) and the entities/claims SQL tables."""

from __future__ import annotations

from pathlib import Path

import pytest

from mkb.core.config import Secrets, Settings
from mkb.core.errors import ConfigError
from mkb.core.fsutil import split_frontmatter
from mkb.core.models import Claim, Entity, KbSnapshot, ManifestRow, VideoRecord
from mkb.core.status import Status
from mkb.kb.render import render_manifest, render_note, render_sidecar
from mkb.kb.validate import validate_bundle
from mkb.kb.wiki import MkbCompiler
from mkb.kb.write import KbWriter
from mkb.pipeline.fill import put_synthesis
from mkb.search.catalog import query
from tests.records import T0, record, summary

A, B = "7430000000000000001", "7430000000000000002"
URL = "https://www.tiktok.com/@me/collection/c-7300000000000000000"


def _records() -> list[VideoRecord]:
    s = summary().model_copy(
        update={
            "entities": (
                Entity(
                    name="Rayhaan Pacific", kind="product", inspired_by="Pacific Chill", sentiment="positive"
                ),
                Entity(name="Pacific Chill", kind="product"),
            ),
            "claims": (
                Claim(text="Rayhaan Pacific is the best clone.", at=2.0, kind="opinion", hedged=False),
            ),
        }
    )
    return [record(A, "@fitcoach", summary=s), record(B, "@liftlab")]


def _kb(tmp: Path) -> tuple[Settings, Path, KbSnapshot]:
    kb_dir = tmp / "kbs/kb"
    recs = _records()
    rows = [ManifestRow.project(r, Status.DONE, "0" * 64) for r in recs]
    changes = [c for r in recs for c in (render_note(r, "kb"), render_sidecar(r))]
    KbWriter(kb_dir, T0).apply([*changes, render_manifest(rows)])
    settings = Settings.model_validate(
        {
            "project": {"kbs_dir": str(tmp / "kbs"), "state_dir": str(tmp / "state")},
            "kbs": {
                "kb": {
                    "title": "KB",
                    "sources": [{"id": "favorites", "kind": "collection", "url": URL}],
                    "tags": {"kind": ["recipe", "tip"]},
                }
            },
        }
    )
    snap = KbSnapshot(name="kb", title="KB", description="d", source_ids=("favorites",), records=tuple(recs))
    return settings, kb_dir, snap


PAGE = f"""---
description: Products most creators name.
tags: [tip]
---
# Most mentioned products

1. Pacific Chill, with its clone Rayhaan Pacific.[^v{A}][^v{B}]

[^v{B}]: Second video.
"""


def test_put_synthesis_normalizes_and_survives_wiki(tmp_path: Path) -> None:
    settings, kb_dir, snap = _kb(tmp_path)
    rel = put_synthesis("kb", settings, "most-mentioned", PAGE)
    assert rel == "wiki/syntheses/most-mentioned.md"
    page = kb_dir / rel
    fm, body = split_frontmatter(page.read_text())
    assert fm["type"] == "Synthesis" and fm["title"] == "Most mentioned products"
    assert fm["tags"] == ["tip"] and fm["description"] == "Products most creators name."
    assert [s["id"] for s in fm["sources"]] == [f"v{A}", f"v{B}"]
    assert "updated" in fm
    assert body.count("# Most mentioned products") == 1
    assert f"[^v{A}]: @fitcoach, 2025-11-02, [" in body  # a missing definition is added
    assert body.count(f"[^v{B}]:") == 1  # the agent's own definition is kept
    before = page.read_bytes()
    w = KbWriter(kb_dir, T0)
    comp = MkbCompiler(settings, Secrets())
    w.apply(comp.compile(snap, kb_dir, None))
    w.apply(comp.compile(snap, kb_dir, None))
    assert page.read_bytes() == before
    line = "[Most mentioned products](syntheses/most-mentioned.md) - Products most creators name."
    assert line in (kb_dir / "wiki/index.md").read_text()
    assert "(most-mentioned.md)" in (kb_dir / "wiki/syntheses/index.md").read_text()
    pages = {page.resolve(), (kb_dir / "wiki/syntheses/index.md").resolve()}
    assert [p for p in validate_bundle(kb_dir, only=pages) if p.path != "index.md"] == []
    put_synthesis("kb", settings, "most-mentioned", PAGE)  # a refresh replaces the page
    assert page.read_bytes() == before


@pytest.mark.parametrize(
    ("slug", "text", "error"),
    [
        ("Bad Slug", PAGE, "slug"),
        ("x", f"No title here.[^v{A}]", "title"),
        ("x", "# T\n\nNo citations.", "cite at least one"),
        ("x", "# T\n\nUnknown.[^v7430000000000000009]", "not in this KB"),
        ("x", f"---\nauthor: me\n---\n# T\n\nx[^v{A}]", "unknown frontmatter"),
        ("x", f"---\ntags: [dessert]\n---\n# T\n\nx[^v{A}]", "vocabulary"),
    ],
)
def test_put_synthesis_rejects(tmp_path: Path, slug: str, text: str, error: str) -> None:
    settings, _, _ = _kb(tmp_path)
    with pytest.raises(ConfigError, match=error):
        put_synthesis("kb", settings, slug, text)


def test_validate_flags_a_synthesis_without_sources(tmp_path: Path) -> None:
    _, kb_dir, _ = _kb(tmp_path)
    bad = kb_dir / "wiki/syntheses/bad.md"
    bad.parent.mkdir(parents=True)
    bad.write_text("---\ntype: Synthesis\ntitle: Bad\n---\n\n# Bad\n")
    assert [p.message for p in validate_bundle(kb_dir, only={bad.resolve()}) if p.path != "index.md"] == [
        "a synthesis needs a title and at least one source"
    ]


def test_sql_exposes_entities_and_claims(tmp_path: Path) -> None:
    _, kb_dir, _ = _kb(tmp_path)
    _, rows = query(
        {"kb": kb_dir},
        "SELECT e.name, e.entity_kind, e.sentiment, e.inspired_by, v.creator, substr(v.posted_at, 1, 10) "
        "FROM entities e JOIN videos v USING (kb, key) WHERE v.video_id = '" + A + "' ORDER BY e.name",
    )
    assert rows == [
        ("Pacific Chill", "product", None, None, "@fitcoach", "2025-11-02"),
        ("Rayhaan Pacific", "product", "positive", "Pacific Chill", "@fitcoach", "2025-11-02"),
    ]
    _, claims = query(
        {"kb": kb_dir}, "SELECT text, claim_kind, hedged FROM claims WHERE key = 'tiktok:" + A + "'"
    )
    assert claims == [("Rayhaan Pacific is the best clone.", "opinion", 0)]
