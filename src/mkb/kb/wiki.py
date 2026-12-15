"""mkb-compiler: the compiled wiki layer (ADR-009). Deterministic regions always; LLM synthesis only when a
page's inputs changed; citations enforced; human text outside <!-- mkb:... --> regions is never touched."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Collection, Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any, ClassVar

from pydantic import ValidationInfo, model_validator

from mkb import __version__
from mkb.core.config import Secrets, Settings
from mkb.core.errors import ConfigError, ItemError
from mkb.core.fsutil import dump_yaml, fingerprint, split_frontmatter
from mkb.core.models import FileChange, KbSnapshot, LlmRequest, Synthesis, VideoRecord
from mkb.core.paths import NOTES, note_folder
from mkb.core.protocols import Llm
from mkb.core.types import DataPolicy, Lane
from mkb.extract.prompts import WIKI_VERSION, env, prompt_sha
from mkb.kb.render import GENERATED_AT, source_id, title_of, topic_slug
from mkb.kb.timeline import mmss
from mkb.kb.write import merge_regions

MIN_TOPIC_VIDEOS = 2

NOT_SYNTHESIZED = (
    "*Not synthesized yet: run `mkb wiki <kb>` with an LLM, or `mkb fill pending --kb <kb> --stage wiki`.*"
)


def needs_wiki(path: Path, inputs: str) -> bool:
    """True when the topic page is missing, still a placeholder, or the member summaries changed."""
    if not path.exists():
        return True
    text = path.read_text()
    if "Not synthesized yet" in text:
        return True
    fm, _ = split_frontmatter(text)
    extra: Mapping[str, Any] = fm.get("x-mkb-wiki") or {}  # pyright: ignore[reportAssignmentType]
    return extra.get("inputs_sha") != inputs


def topic_inputs_sha(members: Sequence[VideoRecord]) -> str:
    return fingerprint(*sorted(r.model_dump_json(include={"key", "summary"}) for r in members))


def topic_groups(records: Sequence[VideoRecord]) -> dict[str, tuple[str, list[VideoRecord]]]:
    """Slug -> (display name, members) for topics that have at least MIN_TOPIC_VIDEOS videos."""
    recs = [r for r in records if r.attribution.availability.status == "available"] or list(records)
    by_topic: dict[str, list[VideoRecord]] = defaultdict(list)
    names: dict[str, Counter[str]] = defaultdict(Counter)
    for r in recs:
        for t in r.summary.topics if r.summary else ():
            if r not in by_topic[topic_slug(t)]:
                by_topic[topic_slug(t)].append(r)
            names[topic_slug(t)][t] += 1
    return {
        slug: (names[slug].most_common(1)[0][0], members)
        for slug, members in by_topic.items()
        if len(members) >= MIN_TOPIC_VIDEOS
    }


def synthesis_user_prompt(name: str, members: Sequence[VideoRecord]) -> str:
    """The user prompt the in-process wiki LLM and `mkb fill --stage wiki` both send."""
    lines = [f"Subject: {name}", "<videos>"]
    for r in members:
        s = r.summary
        assert s is not None
        lines.append(
            f"- id: {r.attribution.video_id} | {r.attribution.creator.handle} | "
            f"{r.attribution.posted_at.date().isoformat()}\n  summary: {s.summary}"
        )
        if r.tags:
            lines.append(f"  tags: {', '.join(r.tags)}")
        lines += [f"  point ({p.at:.0f}s): {p.text}" for p in s.key_points]
        lines += [f"  claim ({c.at:.0f}s, {c.kind}): {c.text}" for c in s.claims]
    lines.append("</videos>")
    return "\n".join(lines)


class CheckedSynthesis(Synthesis):
    """Synthesis whose citations must all be member videos (context={"members": set_of_ids})."""

    @model_validator(mode="after")
    def _cited_members_only(self, info: ValidationInfo) -> CheckedSynthesis:
        ctx = info.context if isinstance(info.context, Mapping) else {}
        members = ctx.get("members")
        if isinstance(members, set | frozenset):
            bad = sorted({v for c in self.claims for v in c.video_ids if v not in members})
            if bad:
                raise ValueError(f"claims cite videos that are not members of this page: {', '.join(bad)}")
        return self


def _page(
    kind: str,
    title: str,
    description: str,
    members: Sequence[VideoRecord],
    rel_to_videos: str,
    extra: dict[str, Any],
) -> str:
    fm = {
        "type": kind,
        "title": title,
        "description": description,
        "generated": {"by": f"mkb/{__version__}", "at": GENERATED_AT},
        "sources": [
            {
                "id": source_id(r),
                "resource": f"{rel_to_videos}/{r.note_relpath()}",
                "author": f"tiktok:{r.attribution.creator.handle}",
            }
            for r in members
        ],
        "x-mkb-wiki": extra,
    }
    return f"---\n{dump_yaml(fm)}---\n\n# {title}\n\n"


def _table(members: Sequence[VideoRecord], up: str) -> str:
    rows = ["| Posted | Creator | Video | Likes |", "|---|---|---|---:|"]
    for r in sorted(members, key=lambda r: (r.attribution.posted_at, r.attribution.video_id), reverse=True):
        a = r.attribution
        likes = f"{r.meta.stats.likes:,}" if r.meta.stats.likes is not None else ""
        title = title_of(r).replace("|", "\\|")
        rows.append(
            f"| {a.posted_at.date().isoformat()} | [{a.creator.handle}]({up}/creators/{a.creator.slug}.md) "
            f"| [{title}]({up}/../{r.note_relpath()}) | {likes} |"
        )
    return "\n".join(rows)


def _synthesis_md(s: Synthesis, by_id: Mapping[str, VideoRecord]) -> str:
    lines = ["## What the videos say", "", s.overview, ""]
    cited: list[str] = []
    for c in s.claims:
        refs = "".join(f"[^v{v}]" for v in c.video_ids)
        cited += [v for v in c.video_ids if v not in cited]
        lines.append(f"- {c.text} ({mmss(c.at)}){refs}")
    if s.disagreements:
        lines += ["", "### Points of disagreement", *(f"- {d}" for d in s.disagreements)]
    if s.open_questions:
        lines += ["", "### Open questions", *(f"- {q}" for q in s.open_questions)]
    lines.append("")
    for v in cited:
        r = by_id[v]
        lines.append(f"[^v{v}]: {r.attribution.creator.handle}, {r.attribution.posted_at.date().isoformat()}")
    return "\n".join(lines)


def _auto(text: str) -> str:
    return f"<!-- mkb:auto -->\n{text}\n<!-- /mkb:auto -->\n"


class MkbCompiler:
    name: ClassVar[str] = "mkb-compiler"
    lane: ClassVar[Lane] = Lane.CPU
    data_policy: ClassVar[DataPolicy] = DataPolicy.LOCAL

    def __init__(self, settings: Settings, secrets: Secrets) -> None:
        self.errors: list[str] = []

    def version(self) -> str:
        return f"mkb-compiler/{__version__}+prompt:{WIKI_VERSION}:{prompt_sha('wiki_system.md.j2')}"

    def compile(self, kb: KbSnapshot, kb_dir: Path, llm: Llm | None) -> tuple[FileChange, ...]:
        by_creator: dict[str, list[VideoRecord]] = defaultdict(list)
        for r in kb.records:
            c = r.attribution.creator
            by_creator[note_folder(c.handle, c.platform_user_id)].append(r)
        grouped = topic_groups(kb.records)
        topics = {slug: members for slug, (_name, members) in grouped.items()}
        names: dict[str, Counter[str]] = defaultdict(Counter)
        for slug, (name, _members) in grouped.items():
            names[slug][name] += 1
        changes: list[FileChange] = []
        for folder, members in sorted(by_creator.items()):
            changes.append(self.creator_page(kb_dir, folder, members))
        for slug, members in sorted(topics.items()):
            changes.append(self._topic(kb_dir, slug, names[slug].most_common(1)[0][0], members, llm))
        changes += self._indexes(kb, kb_dir, by_creator, topics, names)
        changes += self._tag_pages(kb)
        return tuple(changes)

    def creator_page(self, kb_dir: Path, folder: str, members: Sequence[VideoRecord]) -> FileChange:
        """wiki/creators/<folder>.md, merged with the page on disk (regions outside mkb:auto are kept)."""
        c = members[0].attribution.creator
        extra = {
            "members": len(members),
            "handle": c.handle,
            "profile_url": c.profile_url,
            "platform_user_id": c.platform_user_id,
        }
        if c.bio:
            extra["bio"] = c.bio
        if c.bio_link:
            extra["bio_link"] = c.bio_link
        head = _page("Creator", c.handle, f"Videos by {c.handle} in this KB.", members, "../..", extra)
        lines = [f"Profile: [{c.handle}]({c.profile_url})"]
        if c.bio:
            lines.append(f"Bio: {c.bio}")
        if c.bio_link:
            lines.append(f"Bio link: {c.bio_link}")
        lines.append(f"Notes: [{folder}/](../../{NOTES}/{folder}/index.md)")
        body = _auto("\n".join(lines) + f"\n\n## Videos ({len(members)})\n\n{_table(members, '..')}")
        return self._merge(kb_dir, f"wiki/creators/{folder}.md", head + body)

    def _tag_pages(self, kb: KbSnapshot) -> list[FileChange]:
        """wiki/tags/<tag>.md for every tag in use or in the vocabulary, plus wiki/tags/index.md. Fully
        generated: no human regions."""
        by_tag: dict[str, list[VideoRecord]] = {t: [] for ts in kb.tag_groups.values() for t in ts}
        for r in kb.records:
            for t in r.tags:
                by_tag.setdefault(t, []).append(r)
        if not by_tag:
            return []
        group_of = {t: g for g, ts in kb.tag_groups.items() for t in ts}
        stamp = {"by": f"mkb/{__version__}", "at": GENERATED_AT}
        changes: list[FileChange] = []
        for tag, members in by_tag.items():
            extra: dict[str, Any] = {"members": len(members)}
            if tag in group_of:
                extra["group"] = group_of[tag]
            fm = {
                "type": "Index",
                "title": tag,
                "description": f"Notes tagged {tag}.",
                "generated": stamp,
                "x-mkb-wiki": extra,
            }
            body = _table(members, "..") if members else "*No notes yet.*"
            text = f"---\n{dump_yaml(fm)}---\n\n# {tag}\n\n{body}\n"
            changes.append(FileChange(path=f"wiki/tags/{tag}.md", content=text.encode(), kind="wiki"))
        sections = kb.tag_groups or {"": tuple(sorted(by_tag))}
        lines = ["# Tags", ""]
        for group, tags in sections.items():
            lines += [f"## {group}", ""] if group else []
            lines += [f"* [{t}]({t}.md) - {len(by_tag[t])} notes" for t in tags]
            lines.append("")
        changes.append(FileChange(path="wiki/tags/index.md", content="\n".join(lines).encode(), kind="wiki"))
        return changes

    def _topic(
        self, kb_dir: Path, slug: str, name: str, members: list[VideoRecord], llm: Llm | None
    ) -> FileChange:
        rel = f"wiki/topics/{slug}.md"
        path = kb_dir / rel
        old_fm, _ = split_frontmatter(path.read_text()) if path.exists() else ({}, "")
        old_extra: Mapping[str, Any] = old_fm.get("x-mkb-wiki") or {}  # pyright: ignore[reportAssignmentType]
        inputs = topic_inputs_sha(members)
        synth_md: str | None = None
        synthesized_by = old_extra.get("synthesized_by")
        inputs_sha = old_extra.get("inputs_sha")
        if llm is not None and inputs != inputs_sha:
            try:
                synth_md = self._synthesize(llm, name, members)
                synthesized_by, inputs_sha = f"{llm.version()}+prompt:{WIKI_VERSION}", inputs
            except ItemError as e:
                self.errors.append(f"{rel}: synthesis kept previous version ({type(e).__name__})")
        if synth_md is None and not path.exists():
            synth_md = NOT_SYNTHESIZED
        creators = {r.attribution.creator.handle for r in members}
        posted = sorted(r.attribution.posted_at.date().isoformat() for r in members)
        extra: dict[str, Any] = {
            "members": len(members),
            "creators": len(creators),
            "first_posted": posted[0],
            "last_posted": posted[-1],
        }
        if inputs_sha:
            extra |= {"inputs_sha": inputs_sha, "synthesized_by": synthesized_by}
        head = _page(
            "Topic",
            name.capitalize(),
            f"What {len(creators)} creators in this KB say about {name}.",
            members,
            "../..",
            extra,
        )
        body = ""
        if synth_md is not None:
            body += f"<!-- mkb:synthesis -->\n{synth_md}\n<!-- /mkb:synthesis -->\n\n"
        body += _auto(f"## Videos ({len(members)})\n\n{_table(members, '..')}")
        if not path.exists():
            body += "\n## My notes\n\n"
        return self._merge(kb_dir, rel, head + body)

    def write_synthesis(
        self,
        kb_dir: Path,
        slug: str,
        name: str,
        members: list[VideoRecord],
        synthesis: Synthesis,
        synthesized_by: str,
    ) -> FileChange:
        """Write a validated Synthesis into the topic page (same path as the in-process LLM)."""
        rel = f"wiki/topics/{slug}.md"
        inputs = topic_inputs_sha(members)
        synth_md = _synthesis_md(synthesis, {r.attribution.video_id: r for r in members})
        creators = {r.attribution.creator.handle for r in members}
        posted = sorted(r.attribution.posted_at.date().isoformat() for r in members)
        extra: dict[str, Any] = {
            "members": len(members),
            "creators": len(creators),
            "first_posted": posted[0],
            "last_posted": posted[-1],
            "inputs_sha": inputs,
            "synthesized_by": synthesized_by,
        }
        head = _page(
            "Topic",
            name.capitalize(),
            f"What {len(creators)} creators in this KB say about {name}.",
            members,
            "../..",
            extra,
        )
        body = f"<!-- mkb:synthesis -->\n{synth_md}\n<!-- /mkb:synthesis -->\n\n"
        body += _auto(f"## Videos ({len(members)})\n\n{_table(members, '..')}")
        path = kb_dir / rel
        if not path.exists():
            body += "\n## My notes\n\n"
        return self._merge(kb_dir, rel, head + body)

    def _synthesize(self, llm: Llm, name: str, members: list[VideoRecord]) -> str:
        req = LlmRequest(
            system=env().get_template("wiki_system.md.j2").render(),
            user=synthesis_user_prompt(name, members),
            purpose="wiki",
            max_tokens=2500,
        )
        members_ids = {r.attribution.video_id for r in members}
        got = llm.complete(req, CheckedSynthesis, context={"members": members_ids}).value
        return _synthesis_md(got, {r.attribution.video_id: r for r in members})

    def _merge(self, kb_dir: Path, rel: str, generated: str) -> FileChange:
        path = kb_dir / rel
        existing = path.read_text() if path.exists() else None
        return FileChange(path=rel, content=merge_regions(existing, generated).encode(), kind="wiki")

    def _indexes(
        self,
        kb: KbSnapshot,
        kb_dir: Path,
        creators: Mapping[str, list[VideoRecord]],
        topics: Mapping[str, list[VideoRecord]],
        names: Mapping[str, Counter[str]],
    ) -> list[FileChange]:
        topic_rows = sorted(topics.items(), key=lambda kv: (-len(kv[1]), kv[0]))
        creator_rows = sorted(creators.items(), key=lambda kv: (-len(kv[1]), kv[0]))
        none_topics = "*None yet (needs 2+ videos per topic).*"
        none_creators = "*None yet.*"
        has_tags = bool(kb.tag_groups) or any(r.tags for r in kb.records)

        def topic_line(slug: str, members: list[VideoRecord], prefix: str) -> str:
            title = names[slug].most_common(1)[0][0].capitalize()
            return f"* [{title}]({prefix}{slug}.md) - {len(members)} videos"

        def creator_line(slug: str, members: list[VideoRecord], prefix: str) -> str:
            handle = members[0].attribution.creator.handle
            return f"* [{handle}]({prefix}{slug}.md) - {len(members)} videos"

        syntheses = synthesis_links(kb_dir, "syntheses/")
        tl = [topic_line(s, m, "") for s, m in topic_rows]
        cl = [creator_line(s, m, "") for s, m in creator_rows]
        topics_md = "# Topics\n\n" + (chr(10).join(tl) or none_topics) + "\n"
        creators_md = "# Creators\n\n" + (chr(10).join(cl) or none_creators) + "\n"
        wiki = (
            f"# {kb.title}: wiki\n\n"
            f"Compiled pages. Video notes are in [../{NOTES}/](../{NOTES}/index.md).\n\n"
            "## Topics\n\nSee [all topics](topics/index.md).\n\n"
            + (chr(10).join(topic_line(s, m, "topics/") for s, m in topic_rows) or none_topics)
            + "\n\n## Creators\n\nSee [all creators](creators/index.md).\n\n"
            + (chr(10).join(creator_line(s, m, "creators/") for s, m in creator_rows) or none_creators)
            + "\n\n## Syntheses\n\nSaved answers and analyses: [syntheses/](syntheses/index.md).\n\n"
            + (chr(10).join(syntheses) or "*None yet.*")
            + "\n"
            + ("\n## Tags\n\nSee [all tags](tags/index.md).\n" if has_tags else "")
        )
        return [
            FileChange(path="wiki/index.md", content=wiki.encode(), kind="wiki"),
            FileChange(path="wiki/topics/index.md", content=topics_md.encode(), kind="wiki"),
            FileChange(path="wiki/creators/index.md", content=creators_md.encode(), kind="wiki"),
            self._syntheses_index(kb_dir),
        ]

    def _syntheses_index(self, kb_dir: Path) -> FileChange:
        body = (
            "# Syntheses\n\n"
            "Saved answers and analyses (`type: Synthesis`), written by `mkb fill put --stage synthesis`.\n\n"
            + _auto("\n".join(synthesis_links(kb_dir, "")) or "*None yet.*")
        )
        return self._merge(kb_dir, "wiki/syntheses/index.md", body)


def synthesis_links(kb_dir: Path, prefix: str) -> list[str]:
    """One `* [title](link) - description` line per page under wiki/syntheses/, by file name."""
    folder = kb_dir / "wiki/syntheses"
    pages = sorted(p for p in folder.glob("*.md") if p.name != "index.md") if folder.exists() else []
    items: list[str] = []
    for page in pages:
        fm, _ = split_frontmatter(page.read_text())
        title = str(fm.get("title") or page.stem)
        desc = f" - {fm['description']}" if fm.get("description") else ""
        items.append(f"* [{title}]({prefix}{page.name}){desc}")
    return items


SYNTHESIS_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")
_CITE = re.compile(r"\[\^v(\d{15,20})\](?!:)")
_FOOTDEF = re.compile(r"^\[\^(v\d{15,20})\]:", re.MULTILINE)
_AGENT_KEYS = frozenset({"title", "description", "tags"})
_MKB_KEYS = frozenset({"type", "sources", "updated"})


def synthesis_page(
    slug: str,
    text: str,
    records: Sequence[VideoRecord],
    vocabulary: Collection[str],
    today: date,
) -> FileChange:
    """wiki/syntheses/<slug>.md from an agent's markdown. The agent gives title (frontmatter or first
    `# ` line), optional description and tags, and a body citing videos as `[^v<video_id>]`. mkb owns
    type, sources (one per cited video), updated, and missing footnote definitions."""
    if not SYNTHESIS_SLUG.match(slug):
        raise ConfigError(f"slug {slug!r} must match {SYNTHESIS_SLUG.pattern}")
    fm, body = split_frontmatter(text)
    if extra := sorted(set(fm) - _AGENT_KEYS - _MKB_KEYS):
        raise ConfigError(f"unknown frontmatter keys: {', '.join(extra)} (allowed: title, description, tags)")
    body = body.strip()
    title = str(fm.get("title") or "").strip()
    if body.startswith("# "):
        heading, _, body = body.partition("\n")
        title = title or heading[2:].strip()
        body = body.strip()
    if not title:
        raise ConfigError("a synthesis needs a title (frontmatter `title` or a first `# ` line)")
    if "<!-- mkb:" in body:
        raise ConfigError("a synthesis must not contain mkb region markers")
    raw_tags = fm.get("tags") or []
    if not isinstance(raw_tags, list):
        raise ConfigError("tags must be a list")
    tags = sorted({str(t) for t in raw_tags})
    if bad := [t for t in tags if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", t)]:
        raise ConfigError(f"tags must be lowercase slugs: {', '.join(bad)}")
    if vocabulary and (bad := [t for t in tags if t not in vocabulary]):
        raise ConfigError(f"tags outside this KB's vocabulary: {', '.join(bad)}")
    by_id = {r.attribution.video_id: r for r in records}
    cited = list(dict.fromkeys(_CITE.findall(body)))
    if not cited:
        raise ConfigError("a synthesis must cite at least one video as [^v<video_id>]")
    if missing := [v for v in cited if v not in by_id]:
        raise ConfigError(f"cited videos not in this KB: {', '.join(missing)}")
    defined = set(_FOOTDEF.findall(body))
    defs: list[str] = []
    for v in cited:
        r = by_id[v]
        if f"v{v}" not in defined:
            a = r.attribution
            note = f"../../{r.note_relpath()}"
            defs.append(
                f"[^v{v}]: {a.creator.handle}, {a.posted_at.date().isoformat()}, [{title_of(r)}]({note})"
            )
    out: dict[str, Any] = {"type": "Synthesis", "title": title}
    if fm.get("description"):
        out["description"] = str(fm["description"]).strip()
    if tags:
        out["tags"] = tags
    out["sources"] = [
        {
            "id": source_id(by_id[v]),
            "resource": f"../../{by_id[v].note_relpath()}",
            "author": f"tiktok:{by_id[v].attribution.creator.handle}",
        }
        for v in cited
    ]
    out["updated"] = today.isoformat()
    tail = "\n\n" + "\n".join(defs) if defs else ""
    content = f"---\n{dump_yaml(out)}---\n\n# {title}\n\n{body}{tail}\n"
    return FileChange(path=f"wiki/syntheses/{slug}.md", content=content.encode(), kind="wiki")
