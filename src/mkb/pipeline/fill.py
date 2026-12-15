"""Pending / put for external fill (visuals, summaries, wiki, creator enrichment, syntheses). Same models and
renderer as the LLM path. Every put holds state/mkb.lock, so it interleaves safely with a run."""

from __future__ import annotations

import re
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal

from mkb.core.config import KBCfg, Secrets, Settings
from mkb.core.errors import ConfigError
from mkb.core.fsutil import sha256_file
from mkb.core.models import (
    FileChange,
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
from mkb.core.types import Gap, Tag, utcnow
from mkb.extract.prompts import env
from mkb.extract.summarize import user_prompt
from mkb.kb.manifest import read_records
from mkb.kb.render import render_manifest, render_note, render_sidecar, timeline_of
from mkb.kb.wiki import (
    CheckedSynthesis,
    MkbCompiler,
    needs_wiki,
    synthesis_page,
    synthesis_user_prompt,
    topic_groups,
    topic_inputs_sha,
)
from mkb.kb.write import KbWriter, set_region
from mkb.pipeline.tags import retag, source_tags
from mkb.state.store import StateStore

type Stage = Literal["visual", "summary", "wiki"]
type RecordStage = Literal["visual", "summary"]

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


def _summary_user(rec: VideoRecord, enrichment: str, cfg: KBCfg, src_tags: tuple[Tag, ...]) -> str:
    return user_prompt(
        rec.meta,
        rec.transcript,
        timeline_of(rec),
        enrichment=enrichment,
        vocabulary=cfg.tags,
        source_tags=src_tags,
    )


def _schema(stage: Stage, vocabulary: Mapping[str, Sequence[str]] = {}) -> dict[str, Any]:
    """The model's JSON schema; for summaries, `tags` is narrowed to this KB's vocabulary."""
    model = {"visual": FrameObservations, "summary": VideoSummary, "wiki": Synthesis}[stage]
    schema = model.model_json_schema()
    if stage == "summary":
        tags = schema["properties"]["tags"]
        allowed = sorted({t for group in vocabulary.values() for t in group})
        tags.update({"items": {"type": "string", "enum": allowed}} if allowed else {"maxItems": 0})
    return schema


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
    cfg = settings.kb(kb)
    state = StateStore(settings.project.state_dir / "mkb.db")
    items: list[dict[str, Any]] = []
    for r in recs:
        enrichment = creator_enrichment(kb_dir, r.attribution.creator.slug) if stage == "summary" else ""
        user = (
            _summary_user(r, enrichment, cfg, source_tags(cfg, state, kb, r))
            if stage == "summary"
            else env().get_template("observe_user.md.j2").render(meta=r.meta, frames=r.frames)
        )
        item: dict[str, Any] = {
            "key": r.key,
            "video_id": r.attribution.video_id,
            "note_path": r.note_relpath(),
            "sidecar_path": r.sidecar_relpath(),
            "creator_profile_url": r.attribution.creator.profile_url,
            "user": user,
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
    state.close()
    out: dict[str, Any] = {
        "stage": stage,
        "system": _system(stage),
        "schema": _schema(stage, cfg.tags),
        "items": items,
    }
    if stage == "visual":
        out["frames_per_call"] = settings.frames.batch  # view and describe frames in groups this size
    return out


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


@contextmanager
def _locked(settings: Settings) -> Generator[StateStore]:
    """The write lock for one put. Waits for a run's short write (or another put), up to
    project.lock_timeout_s. Reads happen inside it too, so a put never writes over a newer file."""
    store = StateStore(settings.project.state_dir / "mkb.db")
    try:
        with store.write_lock(settings.project.lock_timeout_s):
            yield store
    finally:
        store.close()


def _write(kb: str, settings: Settings, store: StateStore, rec: VideoRecord) -> VideoRecord:
    kb_dir = settings.kb_dir(kb)
    writer = KbWriter(kb_dir, utcnow())
    rec = retag(settings.kb(kb), store, kb, rec)
    writer.apply([render_note(rec, kb), render_sidecar(rec)])
    recs = read_records(kb_dir)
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
    return rec


def put_wiki(kb: str, settings: Settings, secrets: Secrets, slug: str, raw: str) -> str:
    kb_dir = settings.kb_dir(kb)
    with _locked(settings):
        recs = read_records(kb_dir)
        grouped = topic_groups(recs)
        if slug not in grouped:
            raise ConfigError(
                f"no wiki topic {slug!r} in {kb}: {len(grouped)} topics from {len(recs)} notes under "
                f"{kb_dir} (config loaded: {settings.layers()})"
            )
        name, members = grouped[slug]
        members_ids = {r.attribution.video_id for r in members}
        synthesis = CheckedSynthesis.model_validate_json(raw, context={"members": members_ids})
        compiler = MkbCompiler(settings, secrets)
        change = compiler.write_synthesis(kb_dir, slug, name, members, synthesis, synthesized_by="fill-put")
        KbWriter(kb_dir, utcnow()).apply([change])
    return change.path


def put_enrichment(kb: str, settings: Settings, secrets: Secrets, slug: str, text: str) -> str:
    """Set the `<!-- mkb:enrichment -->` region of wiki/creators/<slug>.md. Creates the page when the
    run has not compiled it yet. Later `mkb wiki` runs keep the region; summary payloads include it."""
    body = text.strip()
    if not body:
        raise ConfigError("enrichment text is empty")
    if "<!--" in body:
        raise ConfigError("enrichment text must not contain HTML comments (mkb region markers)")
    kb_dir = settings.kb_dir(kb)
    with _locked(settings):
        members = [r for r in read_records(kb_dir) if r.attribution.creator.slug == slug]
        if not members:
            raise ConfigError(f"no notes by creator {slug!r} in {kb}")
        page = MkbCompiler(settings, secrets).creator_page(kb_dir, slug, members)
        content = set_region(page.content.decode(), "enrichment", body)
        KbWriter(kb_dir, utcnow()).apply([FileChange(path=page.path, content=content.encode(), kind="wiki")])
    return page.path


def put_synthesis(kb: str, settings: Settings, slug: str, text: str) -> str:
    """Write wiki/syntheses/<slug>.md (an agent's answer or analysis) with mkb-owned frontmatter.
    Replaces a page of the same slug; `mkb wiki` never rewrites it and lists it in the indexes."""
    kb_dir = settings.kb_dir(kb)
    vocabulary = {t for group in settings.kb(kb).tags.values() for t in group}
    with _locked(settings):
        change = synthesis_page(slug, text, read_records(kb_dir), vocabulary, utcnow().date())
        KbWriter(kb_dir, utcnow()).apply([change])
    return change.path


def put(
    kb: str, settings: Settings, secrets: Secrets, stage: RecordStage, video_id: str, raw: str
) -> VideoRecord:
    kb_dir = settings.kb_dir(kb)
    with _locked(settings) as store:
        side = find_sidecar(kb_dir, video_id)
        if side is None:
            raise ConfigError(
                f"no sidecar for video {video_id} under {kb_dir} (config loaded: {settings.layers()})"
            )
        rec = VideoRecord.model_validate_json(side.read_text())
        from mkb.pipeline.run import Providers

        fps = Providers(settings, secrets).fingerprints()
        run_id = f"fill-put-{stage}-{utcnow().strftime('%Y%m%dT%H%M%SZ')}"
        tool = ToolInfo(name="fill-put", version=stage)
        if stage == "visual":
            submitted = FrameObservations.model_validate_json(raw)
            if len(submitted.frames) != len(rec.frames):
                n, got = len(rec.frames), len(submitted.frames)
                raise ConfigError(f"expected {n} frame observations, got {got}")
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
            rec = _write(kb, settings, store, rec)
            MediaStore(kb_dir).drop_frames(video_id)
            return rec
        if Gap.VISUAL in rec.gaps():
            raise ConfigError(f"{video_id} still has a visual gap; fill visuals before the summary")
        summary = VideoSummary.model_validate_json(
            raw, context={"timeline": timeline_of(rec), "vocabulary": settings.kb(kb).tags}
        )
        rec = _attach_summary(rec, summary, tool, fingerprint=fps["summary"], run_id=run_id)
        return _write(kb, settings, store, rec)
