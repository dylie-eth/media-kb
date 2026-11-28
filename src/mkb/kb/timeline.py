"""Merge transcript, scene cuts and frame observations into one timeline (pure; INTERFACES §9.2)."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Final

from mkb.core.models import Event, FrameObs, SceneCut, Segment, Timeline, norm_text, similar

RANK: Final = {"scene": 0, "on_screen": 1, "visual": 2, "speech": 3}
_SENTENCE_END = re.compile(r"[.?!…]$")


def _overlap(a: str, b: str) -> float:
    ta, tb = set(norm_text(a).split()), set(norm_text(b).split())
    return len(ta & tb) / max(1, len(ta))


def speech_lines(segs: Sequence[Segment], min_s: float = 3.0, max_s: float = 12.0) -> list[Event]:
    """Join segments until >= min_s and ending on punctuation, or >= max_s."""
    out: list[Event] = []
    buf: list[Segment] = []
    for s in segs:
        buf.append(s)
        span = buf[-1].end_s - buf[0].start_s
        if (span >= min_s and _SENTENCE_END.search(s.text.strip())) or span >= max_s:
            out.append(Event(t=buf[0].start_s, kind="speech", text=" ".join(b.text.strip() for b in buf)))
            buf = []
    if buf:
        out.append(Event(t=buf[0].start_s, kind="speech", text=" ".join(b.text.strip() for b in buf)))
    return out


def merge_timeline(
    duration: float, segments: Sequence[Segment], scenes: Sequence[SceneCut], observations: Sequence[FrameObs]
) -> Timeline:
    duration = max(duration, 0.0)

    def clamp(t: float) -> float:
        return min(max(t, 0.0), duration)

    speech = [
        e.model_copy(update={"t": clamp(e.t)}) for e in speech_lines([s for s in segments if s.text.strip()])
    ]
    events: list[Event] = list(speech)
    obs = sorted(observations, key=lambda o: (o.t, o.scene))

    by_scene: dict[int, list[FrameObs]] = {}
    for o in obs:
        by_scene.setdefault(o.scene, []).append(o)
    scene_start = {sc.index: sc for sc in scenes}
    for idx, frames in sorted(by_scene.items()):
        sc = scene_start.get(idx)
        t0 = clamp(sc.start_s if sc else frames[0].t)
        events.append(
            Event(t=t0, kind="scene", text=frames[0].description, until=clamp(sc.end_s) if sc else None)
        )
        last = frames[0].description
        for f in frames[1:]:
            if _overlap(f.description, last) < 0.6:
                events.append(Event(t=clamp(f.t), kind="visual", text=f.description))
                last = f.description

    # On-screen text: opens at the first frame showing it, closes at the first frame without it.
    active: dict[str, float] = {}
    spans: list[tuple[float, float, str]] = []
    for i, o in enumerate(obs):
        seen: set[str] = set()
        for txt in (t.strip() for t in o.on_screen_text):
            if not txt:
                continue
            key = next((k for k in active if similar(k, txt)), None)
            if key is None:
                key = txt
                active[key] = o.t
            seen.add(key)
        for k in [k for k in active if k not in seen]:
            spans.append((active.pop(k), o.t, k))
        if i + 1 == len(obs):
            spans.extend((t0, duration, k) for k, t0 in active.items())
    groups: dict[tuple[float, float], list[str]] = {}
    for t0, t1, txt in spans:
        near = " ".join(s.text for s in speech if abs(s.t - t0) <= 3 or s.t <= t0 <= s.t + 12)
        if near and _overlap(txt, near) >= 0.8:
            continue  # burned-in caption repeating the speech
        groups.setdefault((t0, t1), []).append(txt)
    for (t0, t1), txts in groups.items():
        events.append(Event(t=clamp(t0), kind="on_screen", text=" / ".join(txts), until=clamp(t1)))

    events.sort(key=lambda e: (int(e.t), RANK[e.kind], e.t, e.text))
    return Timeline(duration=duration, events=tuple(events))


def mmss(t: float) -> str:
    s = int(t)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"
