"""Pending / put for the external summarizer. Same VideoSummary model and note renderer as the LLM path."""

from __future__ import annotations

from typing import Any

from mkb.config import Secrets, Settings
from mkb.errors import ConfigError
from mkb.extract.prompts import env
from mkb.fsutil import sha256_file
from mkb.kb.manifest import read_records
from mkb.kb.render import render_manifest, render_note, render_sidecar, timeline_of
from mkb.kb.write import KbWriter
from mkb.models import ManifestRow, ToolInfo, VideoRecord, VideoSummary
from mkb.paths import find_sidecar
from mkb.state import StateStore
from mkb.states import Status
from mkb.types import Gap, utcnow


def _system() -> str:
    return env().get_template("summary_system.md.j2").render()


def _user(rec: VideoRecord) -> str:
    return (
        env()
        .get_template("summary_user.md.j2")
        .render(meta=rec.meta, transcript=rec.transcript, timeline=timeline_of(rec))
    )


def pending(kb: str, settings: Settings) -> dict[str, Any]:
    recs = [r for r in read_records(settings.kb_dir(kb)) if Gap.SUMMARY in r.gaps()]
    return {
        "system": _system(),
        "schema": VideoSummary.model_json_schema(),
        "items": [
            {
                "key": r.key,
                "video_id": r.attribution.video_id,
                "note_path": r.note_relpath(),
                "sidecar_path": r.sidecar_relpath(),
                "user": _user(r),
            }
            for r in recs
        ],
    }


def attach(
    rec: VideoRecord, summary: VideoSummary, tool: ToolInfo, *, fingerprint: str, run_id: str
) -> VideoRecord:
    prov = rec.provenance.model_copy(
        update={
            "gaps": tuple(g for g in rec.provenance.gaps if g is not Gap.SUMMARY),
            "tools": {**rec.provenance.tools, "summary": tool},
            "fingerprints": {**rec.provenance.fingerprints, "summary": fingerprint},
            "run_id": run_id,
        }
    )
    return rec.model_copy(update={"summary": summary, "provenance": prov}).roundtrip()


def put(kb: str, settings: Settings, secrets: Secrets, video_id: str, raw: str) -> VideoRecord:
    kb_dir = settings.kb_dir(kb)
    side = find_sidecar(kb_dir, video_id)
    if side is None:
        raise ConfigError(f"no sidecar for video {video_id} in {kb}")
    rec = VideoRecord.model_validate_json(side.read_text())
    summary = VideoSummary.model_validate_json(raw, context={"timeline": timeline_of(rec)})
    from mkb.pipeline import Providers

    rec = attach(
        rec,
        summary,
        ToolInfo(name="summaries-put", version="1"),
        fingerprint=Providers(settings, secrets).fingerprints()["summary"],
        run_id=f"summaries-put-{utcnow().strftime('%Y%m%dT%H%M%SZ')}",
    )
    writer = KbWriter(kb_dir, utcnow())
    writer.apply([render_note(rec, kb), render_sidecar(rec)])
    recs = read_records(kb_dir)
    store = StateStore(settings.project.state_dir / "mkb.db")
    try:
        statuses = {i.key: i.status for i in store.items(kb)}
        item = store.get(kb, rec.key)
        sha = sha256_file(kb_dir / rec.note_relpath())
        if item is not None:
            store.transition(item, item.status, gaps=rec.gaps(), content_sha256=sha)
        rows = [
            ManifestRow.project(
                r,
                statuses.get(r.key, Status.DONE),
                sha if r.key == rec.key else sha256_file(kb_dir / r.note_relpath()),
            )
            for r in recs
        ]
        writer.apply([render_manifest(rows)])
    finally:
        store.close()
    return rec
