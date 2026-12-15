"""Observe calls: sampled frames -> FrameObservations through the Llm protocol (role `vision`).

Frames go in batches of `frames.batch` per call; a long video makes more calls, never fewer frames."""

from __future__ import annotations

from collections.abc import Sequence

from mkb.core.models import Frame, FrameObs, FrameObservations, ImagePart, LlmRequest, Usage, VideoMeta
from mkb.core.protocols import Llm
from mkb.extract.prompts import OBSERVE_VERSION, env, prompt_sha


def observe_version(llm: Llm) -> str:
    return (
        f"{llm.version()}+prompt:{OBSERVE_VERSION}:{prompt_sha('observe_system.md.j2', 'observe_user.md.j2')}"
    )


def batches[T](items: Sequence[T], size: int) -> list[Sequence[T]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def _plus(a: Usage, b: Usage) -> Usage:
    cost = None if a.cost_usd is None and b.cost_usd is None else (a.cost_usd or 0.0) + (b.cost_usd or 0.0)
    return Usage(
        input_tokens=a.input_tokens + b.input_tokens,
        output_tokens=a.output_tokens + b.output_tokens,
        cost_usd=cost,
    )


def observe_frames(
    llm: Llm, frames: Sequence[Frame], meta: VideoMeta, batch: int
) -> tuple[FrameObservations, Usage]:
    """Returns observations aligned to the input frames (times and scenes come from us, not the model)."""
    system = env().get_template("observe_system.md.j2").render()
    out: list[FrameObs] = []
    usage = Usage()
    for part in batches(frames, batch):
        req = LlmRequest(
            system=system,
            user=env().get_template("observe_user.md.j2").render(meta=meta, frames=part),
            images=tuple(ImagePart(media_type="image/jpeg", data=f.path.read_bytes()) for f in part),
            purpose="observe",
            max_tokens=300 + 200 * len(part),
        )
        done = llm.complete(req, FrameObservations)
        out += [
            FrameObs(t=f.t_s, scene=f.scene_idx, description=o.description, on_screen_text=o.on_screen_text)
            for f, o in zip(part, done.value.frames, strict=False)
        ]
        usage = _plus(usage, done.usage)
    return FrameObservations(frames=tuple(out)), usage
