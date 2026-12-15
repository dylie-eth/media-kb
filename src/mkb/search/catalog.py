"""`mkb sql`: a read-only, in-memory SQLite catalog derived from manifest.jsonl, plus the summary's entities
and claims from the sidecars (no DuckDB, ADR-006)."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from mkb.kb.manifest import read_manifest, read_records

TABLES = {
    "videos": (
        "key, video_id, url, creator, creator_id, posted_at, posted_ym, collected_at, "
        "kind, duration_s, caption, title, content_type, language, views, likes, comments, "
        "shares, status, availability, transcript_source, has_speech, note_path"
    ),
    "hashtags": "key, hashtag",
    "topics": "key, topic",
    "tags": "key, tag",
    "sources": "key, source_id",
    "entities": "key, name, entity_kind, sentiment, inspired_by",
    "claims": "key, text, claim_kind, hedged, at_s",
}


def build_catalog(kb_dirs: dict[str, Path]) -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    for t, cols in TABLES.items():
        db.execute(f"CREATE TABLE {t} (kb, {cols})")
    for kb, d in kb_dirs.items():
        for r in read_manifest(d):
            db.execute(
                f"INSERT INTO videos VALUES ({','.join('?' * 24)})",
                (
                    kb,
                    r.key,
                    r.video_id,
                    str(r.url),
                    r.creator_handle,
                    r.creator_id,
                    r.posted_at.isoformat(),
                    r.posted_at.strftime("%Y-%m"),
                    r.collected_at.isoformat(),
                    r.kind,
                    r.duration_s,
                    r.caption,
                    r.title,
                    r.content_type,
                    r.language,
                    r.stats.views,
                    r.stats.likes,
                    r.stats.comments,
                    r.stats.shares,
                    r.status.value,
                    r.availability,
                    r.transcript_source,
                    int(r.has_speech),
                    r.note_path,
                ),
            )
            db.executemany("INSERT INTO hashtags VALUES (?,?,?)", [(kb, r.key, h) for h in r.hashtags])
            db.executemany("INSERT INTO topics VALUES (?,?,?)", [(kb, r.key, t) for t in r.topics])
            db.executemany("INSERT INTO tags VALUES (?,?,?)", [(kb, r.key, t) for t in r.tags])
            db.executemany("INSERT INTO sources VALUES (?,?,?)", [(kb, r.key, s) for s in r.sources])
        for rec in read_records(d):
            s = rec.summary
            if s is None:
                continue
            db.executemany(
                "INSERT INTO entities VALUES (?,?,?,?,?,?)",
                [(kb, rec.key, e.name, e.kind, e.sentiment, e.inspired_by) for e in s.entities],
            )
            db.executemany(
                "INSERT INTO claims VALUES (?,?,?,?,?,?)",
                [(kb, rec.key, c.text, c.kind, int(c.hedged), c.at) for c in s.claims],
            )
    db.commit()
    db.execute("PRAGMA query_only = ON")
    return db


def query(kb_dirs: dict[str, Path], sql: str) -> tuple[list[str], list[tuple[Any, ...]]]:
    db = build_catalog(kb_dirs)
    try:
        cur = db.execute(sql)
        cols = [c[0] for c in cur.description or []]
        return cols, [tuple(r) for r in cur.fetchall()]
    finally:
        db.close()
