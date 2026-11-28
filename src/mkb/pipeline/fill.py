"""Pending / put for external fill (visuals, summaries, wiki). Same models and renderer as the LLM path."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal

from mkb.core.config import Secrets, Settings
from mkb.core.errors import ConfigError
from mkb.core.fsutil import sha256_file
from mkb.core.models import (
    FrameObs,
    FrameObservations,
    ManifestRow,
    Synthesis,
    ToolInfo,
    VideoRecord,
    VideoSummary,
)
from mkb.core.paths import MediaStore, find_sidecar
from mkb.core.status import Status
from mkb.core.types import Gap, utcnow
from mkb.extract.prompts import env
from mkb.kb.manifest import read_records
from mkb.kb.render import render_manifest, render_note, render_sidecar, timeline_of
from mkb.kb.wiki import (
    CheckedSynthesis,
    MkbCompiler,
    needs_wiki,
    synthesis_user_prompt,
    topic_groups,
    topic_inputs_sha,
)
from mkb.kb.write import KbWriter
from mkb.state.store import StateStore

type Stage = Literal["visual", "summary", "wiki"]

_ENRICHMENT = re.compile(r"<!-- mkb:enrichment -->(.*?)<!-- /mkb:enrichment -->", re.DOTALL)


def creator_enrichment(kb_dir: Path, slug: str) -> str:
    """Cached agent notes from the creator wiki page, if a preserved enrichment region exists."""
    path = kb_dir / "wiki" / "creators" / f"{slug}.md"
    if not path.is_file():
        return ""
    m = _ENRICHMENT.search(path.read_text())
    return m.group(1).strip() if m else ""


def _system(stage: Stage) -> str:
    name = {
        "visual": "observe_system.md.j2",
        "summary": "summary_system.md.j2",
        "wiki": "wiki_system.md.j2",
    }[stage]
    return env().get_template(name).render()


def _user(stage: Literal["visual", "summary"], rec: VideoRecord, *, enrichment: str = "") -> str:
    if stage == "visual":
        return env().get_template("observe_user.md.j2").render(meta=rec.meta, frames=rec.frames)
    return (
        env()
        .get_template("summary_user.md.j2")
        .render(meta=rec.meta, transcript=rec.transcript, timeline=timeline_of(rec), enrichment=enrichment)
    )


def _schema(stage: Stage) -> dict[str, Any]:
    model = {"visual": FrameObservations, "summary": VideoSummary, "wiki": Synthesis}[stage]
    return model.model_json_schema()


def _pending_wiki(kb: str, settings: Settings) -> dict[str, Any]:
    kb_dir = settings.kb_dir(kb)
    grouped = topic_groups(read_records(kb_dir))
    items: list[dict[str, Any]] = []
    for slug, (name, members) in grouped.items():
        inputs = topic_inputs_sha(members)
        rel = f"wiki/topics/{slug}.md"
        if not needs_wiki(kb_dir / rel, inputs):
            continue
        items.append(
            {
                "slug": slug,
                "name": name,
                "note_path": rel,
                "member_ids": [r.attribution.video_id for r in members],
                "user": synthesis_user_prompt(name, members),
            }
        )
    return {"stage": "wiki", "system": _system("wiki"), "schema": _schema("wiki"), "items": items}


def pending(kb: str, settings: Settings, stage: Stage) -> dict[str, Any]:
    if stage == "wiki":
        return _pending_wiki(kb, settings)
    recs = read_records(settings.kb_dir(kb))
    if stage == "visual":
        recs = [r for r in recs if Gap.VISUAL in r.gaps()]
    else:
        # visuals first: a summary prompt is incomplete until observations are in the timeline
        recs = [r for r in recs if Gap.SUMMARY in r.gaps() and Gap.VISUAL not in r.gaps()]
    store = MediaStore(settings.kb_dir(kb))
    kb_dir = settings.kb_dir(kb)
    items: list[dict[str, Any]] = []
    for r in recs:
        enrichment = creator_enrichment(kb_dir, r.attribution.creator.slug) if stage == "summary" else ""
        item: dict[str, Any] = {
            "key": r.key,
            "video_id": r.attribution.video_id,
            "note_path": r.note_relpath(),
            "sidecar_path": r.sidecar_relpath(),
            "creator_profile_url": r.attribution.creator.profile_url,
            "user": _user(stage, r, enrichment=enrichment),
        }
        if enrichment:
            item["creator_enrichment"] = enrichment
        if stage == "visual":
            files = store.find_frames(r.attribution.video_id)
            jpegs = sorted(files.glob("*.jpg")) if files else []
            item["frames"] = [
                {
                    "t": f.t_s,
                    "scene": f.scene_idx,
                    "path": str((jpegs[i] if i < len(jpegs) else f.path).resolve()),
                }
                for i, f in enumerate(r.frames)
            ]
        items.append(item)
    return {"stage": stage, "system": _system(stage), "schema": _schema(stage), "items": items}


def _attach_visual(
    rec: VideoRecord, obs: FrameObservations, tool: ToolInfo, *, fingerprint: str, run_id: str
) -> VideoRecord:
    prov = rec.provenance.model_copy(
        update={
            "gaps": tuple(g for g in rec.provenance.gaps if g is not Gap.VISUAL),
            "tools": {**rec.provenance.tools, "observe": tool},
            "fingerprints": {**rec.provenance.fingerprints, "observe": fingerprint},
            "run_id": run_id,
        }
    )
    rec = rec.model_copy(update={"observations": obs, "provenance": prov}).roundtrip()
    # music-only clips have no summary gap until visuals exist to summarize
    if rec.summary is None and timeline_of(rec).events and Gap.SUMMARY not in rec.gaps():
        rec = rec.model_copy(
            update={
                "provenance": rec.provenance.model_copy(update={"gaps": (*rec.provenance.gaps, Gap.SUMMARY)})
            }
        ).roundtrip()
    return rec


def _attach_summary(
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


def _write(kb: str, settings: Settings, rec: VideoRecord) -> VideoRecord:
    kb_dir = settings.kb_dir(kb)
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


def put_wiki(kb: str, settings: Settings, secrets: Secrets, slug: str, raw: str) -> str:
    kb_dir = settings.kb_dir(kb)
    grouped = topic_groups(read_records(kb_dir))
    if slug not in grouped:
        raise ConfigError(f"no wiki topic {slug!r} in {kb}")
    name, members = grouped[slug]
    members_ids = {r.attribution.video_id for r in members}
    synthesis = CheckedSynthesis.model_validate_json(raw, context={"members": members_ids})
    compiler = MkbCompiler(settings, secrets)
    change = compiler.write_synthesis(kb_dir, slug, name, members, synthesis, synthesized_by="fill-put")
    KbWriter(kb_dir, utcnow()).apply([change])
    return change.path


def put(kb: str, settings: Settings, secrets: Secrets, stage: Stage, video_id: str, raw: str) -> VideoRecord:
    kb_dir = settings.kb_dir(kb)
    side = find_sidecar(kb_dir, video_id)
    if side is None:
        raise ConfigError(f"no sidecar for video {video_id} in {kb}")
    rec = VideoRecord.model_validate_json(side.read_text())
    from mkb.pipeline.run import Providers

    fps = Providers(settings, secrets).fingerprints()
    run_id = f"fill-put-{stage}-{utcnow().strftime('%Y%m%dT%H%M%SZ')}"
    tool = ToolInfo(name="fill-put", version=stage)
    if stage == "visual":
        submitted = FrameObservations.model_validate_json(raw)
        if len(submitted.frames) != len(rec.frames):
            raise ConfigError(f"expected {len(rec.frames)} frame observations, got {len(submitted.frames)}")
        obs = FrameObservations(
            frames=tuple(
                FrameObs(
                    t=f.t_s,
                    scene=f.scene_idx,
                    description=o.description,
                    on_screen_text=o.on_screen_text,
                )
                for f, o in zip(rec.frames, submitted.frames, strict=True)
            )
        )
        rec = _attach_visual(rec, obs, tool, fingerprint=fps["observe"], run_id=run_id)
        rec = _write(kb, settings, rec)
        MediaStore(kb_dir).drop_frames(video_id)
        return rec
    if Gap.VISUAL in rec.gaps():
        raise ConfigError(f"{video_id} still has a visual gap; fill visuals before the summary")
    summary = VideoSummary.model_validate_json(raw, context={"timeline": timeline_of(rec)})
    rec = _attach_summary(rec, summary, tool, fingerprint=fps["summary"], run_id=run_id)
    return _write(kb, settings, rec)
