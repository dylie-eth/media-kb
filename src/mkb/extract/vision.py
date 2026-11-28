"""Observe call: sampled frames -> FrameObservations through the Llm protocol (role `vision`)."""

from __future__ import annotations

from collections.abc import Sequence

from mkb.core.models import Frame, FrameObs, FrameObservations, ImagePart, LlmRequest, Usage, VideoMeta
from mkb.core.protocols import Llm
from mkb.extract.prompts import OBSERVE_VERSION, env, prompt_sha


def observe_version(llm: Llm) -> str:
    return (
        f"{llm.version()}+prompt:{OBSERVE_VERSION}:{prompt_sha('observe_system.md.j2', 'observe_user.md.j2')}"
    )


def observe_frames(llm: Llm, frames: Sequence[Frame], meta: VideoMeta) -> tuple[FrameObservations, Usage]:
    """Returns observations aligned to the input frames (times and scenes come from us, not the model)."""
    if not frames:
        return FrameObservations(frames=()), Usage()
    req = LlmRequest(
        system=env().get_template("observe_system.md.j2").render(),
        user=env().get_template("observe_user.md.j2").render(meta=meta, frames=frames),
        images=tuple(ImagePart(media_type="image/jpeg", data=f.path.read_bytes()) for f in frames),
        purpose="observe",
        max_tokens=300 + 200 * len(frames),
    )
    done = llm.complete(req, FrameObservations)
    got = done.value.frames
    aligned = tuple(
        FrameObs(t=f.t_s, scene=f.scene_idx, description=o.description, on_screen_text=o.on_screen_text)
        for f, o in zip(frames, got, strict=False)
    )
    return FrameObservations(frames=aligned), done.usage
