"""Summary call: metadata + merged Timeline (text only) -> VideoSummary, validated against the timeline."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from mkb.core.models import Completion, LlmRequest, Timeline, Transcript, VideoMeta, VideoSummary
from mkb.core.protocols import Llm
from mkb.extract.prompts import SUMMARY_VERSION, env, prompt_sha


def summary_version(llm: Llm) -> str:
    return (
        f"{llm.version()}+prompt:{SUMMARY_VERSION}:{prompt_sha('summary_system.md.j2', 'summary_user.md.j2')}"
    )


def user_prompt(
    meta: VideoMeta,
    transcript: Transcript,
    timeline: Timeline,
    *,
    enrichment: str = "",
    vocabulary: Mapping[str, Sequence[str]] = {},
    source_tags: Sequence[str] = (),
) -> str:
    """The entities and tags blocks are not in prompt_sha: guidance for optional fields must not mark
    existing summaries stale."""
    text = (
        env()
        .get_template("summary_user.md.j2")
        .render(meta=meta, transcript=transcript, timeline=timeline, enrichment=enrichment)
    )
    text += env().get_template("summary_entities.md.j2").render()
    if vocabulary:
        text += (
            env().get_template("summary_tags.md.j2").render(vocabulary=vocabulary, source_tags=source_tags)
        )
    return text


def summarize(
    llm: Llm,
    meta: VideoMeta,
    transcript: Transcript,
    timeline: Timeline,
    *,
    vocabulary: Mapping[str, Sequence[str]] = {},
    source_tags: Sequence[str] = (),
) -> Completion[VideoSummary]:
    req = LlmRequest(
        system=env().get_template("summary_system.md.j2").render(),
        user=user_prompt(meta, transcript, timeline, vocabulary=vocabulary, source_tags=source_tags),
        purpose="summary",
        max_tokens=2000,
    )
    return llm.complete(req, VideoSummary, context={"timeline": timeline, "vocabulary": vocabulary})
