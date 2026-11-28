"""Scene cuts (PySceneDetect) and frame picks: one frame per scene plus fill-ins, resized, dHash-deduped."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from PIL import Image

from mkb.core.fsutil import Workspace
from mkb.core.models import Frame, MediaBundle, Sampled, SceneCut

MAX_FRAMES: Final = 16
MIN_INTERVAL_S: Final = 4.0  # at least one frame every 4 s
LONG_SIDE_PX: Final = 1024
DHASH_MAX_DIST: Final = 4
VERSION: Final = f"frames-v1:max{MAX_FRAMES}:every{MIN_INTERVAL_S}:px{LONG_SIDE_PX}"


def dhash(img: Image.Image, size: int = 8) -> str:
    g = img.convert("L").resize((size + 1, size), Image.Resampling.LANCZOS)
    px: list[int] = [int(v) for v in g.tobytes()]
    bits = "".join(
        "1" if px[r * (size + 1) + c] > px[r * (size + 1) + c + 1] else "0"
        for r in range(size)
        for c in range(size)
    )
    return f"{int(bits, 2):016x}"


def _hamming(a: str, b: str) -> int:
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def plan_times(scenes: Sequence[SceneCut], duration: float) -> list[tuple[float, int]]:
    """Pure: the middle of each scene, plus fill-ins so no gap exceeds MIN_INTERVAL_S, capped."""
    picks: list[tuple[float, int]] = []
    for sc in scenes:
        span = sc.end_s - sc.start_s
        n = max(1, int(span // MIN_INTERVAL_S))
        picks += [(sc.start_s + span * (i + 0.5) / n, sc.index) for i in range(n)]
    if len(picks) > MAX_FRAMES:  # keep scene starts first, then evenly thin the rest
        firsts = {s: t for t, s in reversed(picks)}
        rest = [p for p in picks if firsts[p[1]] != p[0]]
        keep = sorted((t, s) for s, t in firsts.items())[:MAX_FRAMES]
        room = MAX_FRAMES - len(keep)
        if room > 0 and rest:
            step = len(rest) / room
            keep += [rest[int(i * step)] for i in range(room)]
        picks = sorted(keep)
    return [(round(min(t, max(duration - 0.05, 0.0)), 2), s) for t, s in picks]


def detect_scenes(video: Path, duration: float) -> tuple[SceneCut, ...]:
    from scenedetect import AdaptiveDetector, detect

    cuts = detect(str(video), AdaptiveDetector(), show_progress=False)
    if not cuts:
        return (SceneCut(index=1, start_s=0.0, end_s=duration),)
    return tuple(
        SceneCut(index=i, start_s=float(a.seconds), end_s=float(b.seconds))
        for i, (a, b) in enumerate(cuts, 1)
    )


def _save(img: Image.Image, path: Path) -> Image.Image:
    img = img.convert("RGB")
    img.thumbnail((LONG_SIDE_PX, LONG_SIDE_PX))
    img.save(path, "JPEG", quality=85)
    return img


def sample_frames(media: MediaBundle, ws: Workspace) -> Sampled:
    frames: list[Frame] = []
    if media.images:  # photo post: every slide is a frame; t = slide index (not capped)
        for i, p in enumerate(media.images):
            out = ws.file(f"f{i:04d}.jpg")
            img = _save(Image.open(p), out)
            frames.append(
                Frame(
                    t_s=float(i),
                    scene_idx=i + 1,
                    sha1=hashlib.sha1(out.read_bytes()).hexdigest(),
                    dhash=dhash(img),
                    path=out,
                )
            )
        scenes = tuple(SceneCut(index=f.scene_idx, start_s=f.t_s, end_s=f.t_s + 1) for f in frames)
        return Sampled(frames=tuple(frames), scenes=scenes)
    assert media.video is not None
    import cv2

    duration = media.info.duration_s or 0.0
    scenes = detect_scenes(media.video, duration)
    cap = cv2.VideoCapture(str(media.video))
    try:
        for t, scene in plan_times(scenes, duration or scenes[-1].end_s):
            cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
            ok, bgr = cap.read()
            if not ok:
                continue
            img = Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
            h = dhash(img)
            if frames and _hamming(h, frames[-1].dhash) <= DHASH_MAX_DIST and frames[-1].scene_idx == scene:
                continue  # near-duplicate of the previous frame in the same scene
            out = ws.file(f"f{len(frames):04d}.jpg")
            _save(img, out)
            frames.append(
                Frame(
                    t_s=t, scene_idx=scene, sha1=hashlib.sha1(out.read_bytes()).hexdigest(), dhash=h, path=out
                )
            )
    finally:
        cap.release()
    return Sampled(frames=tuple(frames), scenes=scenes)
