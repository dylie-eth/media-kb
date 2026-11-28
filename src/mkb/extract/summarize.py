"""Summary call: metadata + merged Timeline (text only) -> VideoSummary, validated against the timeline."""

from __future__ import annotations

from mkb.core.models import Completion, LlmRequest, Timeline, Transcript, VideoMeta, VideoSummary
from mkb.core.protocols import Llm
from mkb.extract.prompts import SUMMARY_VERSION, env, prompt_sha


def summary_version(llm: Llm) -> str:
    return (
        f"{llm.version()}+prompt:{SUMMARY_VERSION}:{prompt_sha('summary_system.md.j2', 'summary_user.md.j2')}"
    )


def summarize(
    llm: Llm, meta: VideoMeta, transcript: Transcript, timeline: Timeline
) -> Completion[VideoSummary]:
    req = LlmRequest(
        system=env().get_template("summary_system.md.j2").render(),
        user=env()
        .get_template("summary_user.md.j2")
        .render(meta=meta, transcript=transcript, timeline=timeline),
        purpose="summary",
        max_tokens=2000,
    )
    return llm.complete(req, VideoSummary, context={"timeline": timeline})
