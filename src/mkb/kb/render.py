"""Pure renderers: same input, same bytes. No clock, no filesystem (generated.at is a placeholder that
KbWriter fills in, keeping the old value when nothing else changed)."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping
from functools import cache
from typing import Any, Final

import jinja2

from mkb import __version__
from mkb.core.fsutil import dump_yaml
from mkb.core.models import FileChange, KbSnapshot, ManifestRow, RunReport, Timeline, VideoRecord
from mkb.core.paths import NOTES, note_folder
from mkb.core.status import Status
from mkb.core.types import Gap
from mkb.kb.timeline import merge_timeline, mmss

GENERATED_AT: Final = "@@GENERATED_AT@@"
OKF_VERSION: Final = "0.3"


@cache
def _env() -> jinja2.Environment:
    env = jinja2.Environment(
        loader=jinja2.PackageLoader("mkb.kb", "templates"),
        undefined=jinja2.StrictUndefined,
        keep_trailing_newline=True,
        autoescape=False,
    )
    env.globals["mmss"] = mmss  # pyright: ignore[reportArgumentType]
    return env


def timeline_of(rec: VideoRecord) -> Timeline:
    obs = rec.observations.frames if rec.observations else ()
    return merge_timeline(rec.meta.duration_s or 0.0, rec.transcript.kept, rec.scenes, obs)


def source_id(rec: VideoRecord) -> str:
    return f"v{rec.attribution.video_id}"


def title_of(rec: VideoRecord) -> str:
    if rec.summary:
        return rec.summary.title
    cap = " ".join(rec.meta.caption.split())
    words = [w for w in cap.split() if not w.startswith("#")]
    base = " ".join(words)[:90].strip()
    return base or f"TikTok video by {rec.attribution.creator.handle}"


def _empty(v: object) -> bool:
    return v is None or (isinstance(v, str | list | tuple) and len(v) == 0)  # pyright: ignore[reportUnknownArgumentType]


def qmd_metadata(rec: VideoRecord) -> dict[str, Any]:
    """Flat projection for qmd filters. Omits None and empty values: qmd silently drops notes that have
    them from filtered search (ADR-019)."""
    a, m, s = rec.attribution, rec.meta, rec.summary
    raw: dict[str, Any] = {
        "kb": a.collections[0].kb,
        "creator": a.creator.handle,
        "posted_ym": int(a.posted_at.strftime("%Y%m")),
        "duration_s": round(m.duration_s, 1) if m.duration_s is not None else None,
        "views": m.stats.views,
        "likes": m.stats.likes,
        "hashtags": list(m.hashtags),
        "topics": list(s.topics) if s else [],
        "tags": list(rec.tags),
        "entities": sorted({e.name for e in s.entities}) if s else [],
        "content_type": s.content_type if s else None,
        "has_speech": bool(rec.transcript.kept),
        "language": (s.language if s else None) or rec.transcript.language,
        "kind": m.kind,
        "available": a.availability.status == "available",
        "sources": sorted({c.source_id for c in a.collections}),
    }
    return {k: v for k, v in raw.items() if not _empty(v)}


def frontmatter(rec: VideoRecord) -> dict[str, Any]:
    a, m, s, p = rec.attribution, rec.meta, rec.summary, rec.provenance
    status = "deprecated" if a.availability.status == "gone" else ("draft" if p.gaps else "stable")
    fm: dict[str, Any] = {
        "type": "Video",
        "title": title_of(rec),
        "description": (s.tldr if s else (m.caption[:280] or title_of(rec))),
        "resource": str(a.canonical_url),
        **({"tags": list(rec.tags)} if rec.tags else {}),
        "status": status,
        "generated": {"by": f"mkb/{__version__}", "at": GENERATED_AT},
        "sources": [
            {
                "id": source_id(rec),
                "resource": str(a.canonical_url),
                "title": f"TikTok video by {a.creator.handle}, posted {a.posted_at.date().isoformat()}",
                "author": f"tiktok:{a.creator.handle}",
                "last_modified": a.posted_at,
            }
        ],
        "x-mkb-source": {
            **a.model_dump(mode="json", exclude={"creator", "collections"}),
            "creator": {
                **a.creator.model_dump(mode="json", exclude_none=True),
                "profile_url": a.creator.profile_url,
            },
            "collections": [c.model_dump(mode="json", exclude_none=True) for c in a.collections],
        },
        "x-mkb-media": {
            "kind": m.kind,
            "duration_s": m.duration_s,
            "language": rec.transcript.language,
            "caption": m.caption or None,
            "hashtags": list(m.hashtags),
            "music": m.music_title,
            "stats": m.stats.model_dump(mode="json"),
            "transcript_source": rec.transcript.source,
            "speech_s": rec.transcript.speech_s,
            "content_type": s.content_type if s else None,
        },
        "x-mkb-provenance": {
            "mkb_version": p.mkb_version,
            "schema_version": rec.schema_version,
            "run_id": p.run_id,
            "tools": {k: v.model_dump(mode="json") for k, v in sorted(p.tools.items())},
            "fingerprints": dict(sorted(p.fingerprints.items())),
            "gaps": sorted(g.value for g in p.gaps),
        },
        "qmd": {"metadata": qmd_metadata(rec)},
    }
    return _jsonable(fm)


def _jsonable(v: Any) -> Any:
    from datetime import datetime

    if isinstance(v, dict):
        return {k: _jsonable(x) for k, x in v.items() if x is not None}  # pyright: ignore[reportUnknownVariableType]
    if isinstance(v, list | tuple):
        return [_jsonable(x) for x in v]  # pyright: ignore[reportUnknownVariableType]
    if isinstance(v, datetime):
        return v.isoformat().replace("+00:00", "Z")
    return v


def _provenance_line(rec: VideoRecord) -> str:
    t, tools = rec.transcript, rec.provenance.tools
    if t.source == "stt":
        speech = f"Speech: speech-to-text (`{t.model}`{', ' + t.language if t.language else ''})."
    elif t.source == "platform_captions":
        speech = f"Speech: TikTok captions ({t.language or 'unknown language'})."
    else:
        speech = f"Speech: none ({t.skipped_reason or 'not transcribed'})."
    if rec.observations:
        obs_tool = tools.get("observe")
        model = obs_tool.version if obs_tool else "vision model"
        visual = f" Visuals: {len(rec.frames)} frames over {len(rec.scenes) or 1} scenes (`{model}`)."
    else:
        visual = " Visuals: not analyzed (visual gap)." if Gap.VISUAL in rec.gaps() else ""
    return speech + visual


def _slide(t: float) -> str:
    return f"slide {int(t) + 1}"


def render_note(rec: VideoRecord, kb: str) -> FileChange:
    tl = timeline_of(rec)
    photo = rec.meta.kind == "photo"
    body = (
        _env()
        .get_template("note.md.j2")
        .render(
            title=title_of(rec),
            a=rec.attribution,
            m=rec.meta,
            s=rec.summary,
            tags=rec.tags,
            kb=kb,
            gaps={g.value for g in rec.gaps()},
            src_id=source_id(rec),
            timeline=tl,
            at=_slide if photo else mmss,
            provenance_line=_provenance_line(rec),
        )
    )
    text = f"---\n{dump_yaml(frontmatter(rec))}---\n\n{body.rstrip()}\n"
    return FileChange(path=rec.note_relpath(), content=text.encode(), kind="note")


def render_sidecar(rec: VideoRecord) -> FileChange:
    return FileChange(
        path=rec.sidecar_relpath(), content=(rec.model_dump_json(indent=1) + "\n").encode(), kind="sidecar"
    )


def render_manifest(rows: list[ManifestRow]) -> FileChange:
    lines = [r.model_dump_json() for r in sorted(rows, key=lambda r: r.video_id)]
    return FileChange(
        path="manifest.jsonl", content=("\n".join(lines) + ("\n" if lines else "")).encode(), kind="manifest"
    )


def topic_slug(topic: str) -> str:
    import re

    s = re.sub(r"[^a-z0-9]+", "-", topic.lower()).strip("-")
    return (s[:-1] if s.endswith("s") and not s.endswith("ss") and len(s) > 3 else s) or "topic"


def render_indexes(snap: KbSnapshot, config_sha: str, min_topic_videos: int = 2) -> list[FileChange]:
    recs = snap.records
    topic_members: dict[str, list[VideoRecord]] = defaultdict(list)
    titles: dict[str, Counter[str]] = defaultdict(Counter)
    for r in recs:
        for t in r.summary.topics if r.summary else ():
            topic_members[topic_slug(t)].append(r)
            titles[topic_slug(t)][t] += 1
    topics = sorted(
        (
            {
                "slug": k,
                "title": titles[k].most_common(1)[0][0].capitalize(),
                "n": len(v),
                "creators": len({x.attribution.creator.handle for x in v}),
            }
            for k, v in topic_members.items()
            if len(v) >= min_topic_videos
        ),
        key=lambda t: (-int(t["n"]), str(t["slug"])),
    )
    gone = sum(1 for r in recs if r.attribution.availability.status == "gone")
    fm = {
        "okf_version": OKF_VERSION,
        "title": snap.title,
        "description": snap.description or f"TikTok knowledgebase {snap.name}.",
        "license": "LicenseRef-personal-research",
        "generated": {"by": f"mkb/{__version__}", "at": GENERATED_AT},
        "x-mkb-kb": {
            "name": snap.name,
            "sources": list(snap.source_ids),
            "videos": len(recs),
            "unavailable": gone,
            "config_sha": config_sha,
        },
    }
    root = f"---\n{dump_yaml(fm)}---\n\n" + _env().get_template("index.md.j2").render(topics=topics)
    by_creator: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in sorted(recs, key=lambda r: (r.attribution.posted_at, r.attribution.video_id), reverse=True):
        c = r.attribution.creator
        folder = note_folder(c.handle, c.platform_user_id)
        by_creator[folder].append(
            {
                "title": title_of(r),
                "path": r.note_relpath().removeprefix(f"{NOTES}/"),
                "stem": r.attribution.video_id,
                "handle": c.handle,
                "gone": r.attribution.availability.status == "gone",
            }
        )
    groups = sorted(by_creator.items(), key=lambda kv: (kv[1][0]["handle"].lower(), kv[0]))
    notes = _env().get_template("notes_index.md.j2").render(groups=groups)
    changes = [
        FileChange(path="index.md", content=root.encode(), kind="index"),
        FileChange(path=f"{NOTES}/index.md", content=notes.encode(), kind="index"),
    ]
    for folder, rows in groups:
        body = _env().get_template("creator_notes_index.md.j2").render(handle=rows[0]["handle"], rows=rows)
        changes.append(FileChange(path=f"{NOTES}/{folder}/index.md", content=body.encode(), kind="index"))
    return changes


def render_log_entry(report: RunReport) -> str:
    c: Mapping[str, int] = report.counts
    bits = [
        f"{report.command}: {report.changed_files} files changed",
        f"{c.get(Status.DONE.value, 0)} done",
        f"{c.get(Status.GONE.value, 0)} unavailable",
        f"{c.get(Status.RETRY.value, 0)} retry",
        f"{c.get(Status.DEAD.value, 0)} dead",
    ]
    if report.discovered:
        bits.insert(1, f"{report.discovered} discovered")
    if report.breaker_tripped:
        bits.append("stopped by the rate-limit breaker")
    if report.cost_usd:
        bits.append(f"LLM cost ${report.cost_usd:.3f}")
    return f"* **Update**: {'; '.join(bits)}. Run {report.run_id}."
