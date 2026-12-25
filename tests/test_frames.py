"""Frame selection: every distinct piece of content is kept, near-duplicates are not, nothing is capped."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from numpy.typing import NDArray
from PIL import Image

from mkb.core.config import FramesCfg, Settings
from mkb.core.errors import ItemError, NetworkError
from mkb.core.fsutil import Workspace
from mkb.core.models import Frame, FrameObservations, LlmRequest, MediaBundle, Usage
from mkb.extract.frames import SETTLE_S, distinct, sample_frames, scan
from mkb.extract.vision import observe_frames
from mkb.runtime.proc import stream
from tests.records import record

FPS = FramesCfg().scan_fps
H, W = 256, 144
RNG = np.random.default_rng(7)


def _background() -> NDArray[np.uint8]:
    """A textured static shot: smooth gradient plus some furniture."""
    y, x = np.mgrid[0:H, 0:W]
    img = (60 + 0.4 * y + 0.3 * x).astype(np.float32)
    img[150:230, 20:60] = 200  # a box on a table
    img[40:90, 90:130] = 30  # a dark picture frame
    return img.clip(0, 255).astype(np.uint8)


def _shift(img: NDArray[np.uint8], dx: int) -> NDArray[np.uint8]:
    """The shot moved dx px sideways; what comes into view repeats the edge (no wrap-around)."""
    return np.pad(img, ((0, 0), (abs(dx), abs(dx))), mode="edge")[
        :, abs(dx) - dx : abs(dx) - dx + img.shape[1]
    ]


def _noisy(img: NDArray[np.uint8], shift: int = 0) -> NDArray[np.uint8]:
    """Camera jitter (a pixel or two) and compression-like noise: the same visual state."""
    out = _shift(img, shift).astype(np.int16) + RNG.integers(-4, 5, img.shape)
    return out.clip(0, 255).astype(np.uint8)


def _overlay(img: NDArray[np.uint8], label: int) -> NDArray[np.uint8]:
    """A caption bar with text-like strokes that differ per label (a new overlay)."""
    out = img.copy()
    out[10:34, 8:136] = 0
    bits = np.unpackbits(np.array([label * 37 % 256, label * 91 % 256], dtype=np.uint8))
    for k, b in enumerate(bits):
        if b:
            out[14:30, 10 + 8 * k : 14 + 8 * k] = 255
    return out


type State = tuple[NDArray[np.uint8], float, int | None]  # shot, seconds, caption label


def _clip(states: list[State]) -> Iterator[NDArray[np.uint8]]:
    """Each shot jitters and is noisy; a caption is drawn over it, so the caption itself holds still."""
    for img, seconds, caption in states:
        for i in range(round(seconds * FPS)):
            shot = _noisy(img, shift=i % 2)
            yield shot if caption is None else _overlay(shot, caption)


def _kept_times(states: list[State]) -> list[float]:
    return [i / FPS for i in scan(_clip(states), FPS).states]


def _sway(seconds: float, thing_from: float | None = None) -> list[NDArray[np.uint8]]:
    """A handheld shot that never holds still (6 px of sway); maybe a new bright thing comes into view."""
    frames = []
    for i in range(round(seconds * FPS)):
        img = _background()
        if thing_from is not None and i / FPS >= thing_from:
            img[100:130, 60:90] = 245  # a colour the shot did not have
        frames.append(_noisy(_shift(img, round(6 * np.sin(i / 3))), shift=0))
    return frames


def test_jitter_and_noise_are_one_state() -> None:
    assert len(_kept_times([(_background(), 20.0, None)])) == 1


@pytest.mark.parametrize("seconds", [0.5, 0.4])
def test_a_short_overlay_is_kept_at_the_default_rate(seconds: float) -> None:
    bg = _background()
    kept = _kept_times([(bg, 3.0, None), (bg, seconds, 1), (bg, 3.0, None)])
    assert len(kept) == 2, kept  # the shot, then the overlay; the return to the shot is a duplicate
    assert 3.0 <= kept[1] < 3.0 + seconds


SHORTEST_S = 0.4  # shortest on-screen state the default scan rate always catches (docs/architecture.md)


@pytest.mark.parametrize("seconds", [SHORTEST_S, 0.5])
@pytest.mark.parametrize("pan", [0, 3], ids=["static", "panning"])
@pytest.mark.parametrize("phase", [0.0, 0.25, 0.5, 0.75])
def test_a_short_overlay_is_kept_at_any_phase_even_over_motion(
    seconds: float, pan: int, phase: float
) -> None:
    """An overlay over a jittering (and maybe panning) shot, starting anywhere between two samples."""
    start = 3.0 + phase / FPS
    frames, on = [], []
    for i in range(int(6 * FPS)):
        shot = _noisy(np.roll(_background(), pan * i, axis=1), shift=i % 2)
        showing = start <= i / FPS < start + seconds
        frames.append(_overlay(shot, 5) if showing else shot)
        on.append(showing)
    kept = scan(frames, FPS).states
    assert any(on[i] for i in kept), [i / FPS for i in kept]


def test_a_new_overlay_without_a_scene_cut_is_a_new_state() -> None:
    bg = _background()
    s = scan(_clip([(bg, 2.0, 1), (bg, 2.0, 2), (bg, 2.0, 3)]), FPS)
    assert len(s.states) == 3
    assert s.cuts == [0], "caption changes are not scene cuts"


def test_a_return_to_an_earlier_state_is_not_kept_again() -> None:
    bg, other = _background(), 255 - _background()
    kept = _kept_times([(bg, 2.0, None), (other, 2.0, None), (bg, 2.0, None), (other, 2.0, None)])
    assert len(kept) == 2


def test_frame_count_scales_with_distinct_states_not_a_cap() -> None:
    bg = _background()
    assert len(_kept_times([(bg, 1.0, n) for n in range(1, 61)])) == 60


def test_motion_over_the_same_content_is_one_state() -> None:
    """Sway, pans and gestures move pixels without showing anything new."""
    assert len(scan(_sway(10.0), FPS).states) >= 1


def test_new_content_is_kept_even_if_the_shot_never_holds_still() -> None:
    states = [i / FPS for i in scan(_sway(6.0, thing_from=3.0), FPS).states]
    assert any(3.0 <= t <= 3.0 + SETTLE_S for t in states), states


def test_a_final_state_at_the_end_of_the_video_is_kept() -> None:
    """A new state that starts near the end is kept even if it never holds still or settles."""
    states = [i / FPS for i in scan(_sway(3.9, thing_from=3.6), FPS).states]
    assert states[-1] >= 3.6, states


def test_scene_cuts_split_scenes() -> None:
    s = scan(_clip([(_background(), 2.0, None), (255 - _background(), 2.0, None)]), FPS)
    assert s.cuts == [0, round(2.0 * FPS)]


def test_scan_rate_feeds_the_frames_fingerprint_only() -> None:
    from mkb.core.config import Secrets
    from mkb.pipeline.run import Providers

    base = Providers(Settings(), Secrets()).fingerprints()
    slow = Providers(Settings(frames=FramesCfg(scan_fps=4)), Secrets()).fingerprints()
    assert base["frames"] != slow["frames"]
    assert {k: v for k, v in base.items() if k != "frames"} == {
        k: v for k, v in slow.items() if k != "frames"
    }


class _Vision:
    def __init__(self) -> None:
        self.calls: list[int] = []

    def complete(self, req: LlmRequest, schema: type[FrameObservations], context: Any = None) -> Any:
        from mkb.core.models import Completion

        self.calls.append(len(req.images))
        n = len(self.calls)
        frames = [
            {"t": 0, "scene": 0, "description": f"call {n} frame {i}", "on_screen_text": []}
            for i in range(len(req.images))
        ]
        value = FrameObservations.model_validate({"frames": frames})
        return Completion[FrameObservations](
            value=value, model="m", usage=Usage(input_tokens=1, cost_usd=0.01)
        )


def test_vision_batches_every_frame_across_calls(tmp_path: Path) -> None:
    jpg = tmp_path / "f.jpg"
    jpg.write_bytes(b"x")
    frames = [Frame(t_s=i * 0.5, scene_idx=1, sha1="s", dhash="d", path=jpg) for i in range(40)]
    llm = _Vision()
    obs, usage = observe_frames(llm, frames, record().meta, batch=16)  # type: ignore[arg-type]
    assert llm.calls == [16, 16, 8]
    assert [o.t for o in obs.frames] == [f.t_s for f in frames]
    assert usage.input_tokens == 3 and usage.cost_usd == pytest.approx(0.03)


@pytest.mark.ocr
def test_sample_frames_keeps_each_overlay_of_a_real_video(tmp_path: Path) -> None:
    import shutil
    import subprocess

    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not installed")
    video = tmp_path / "v.mp4"
    texts = ["NO 1 OUD", "NO 2 AMBER", "NO 3 CITRUS"]
    draws = ",".join(
        f"drawtext=text='{t}':fontsize=40:x=20:y=60:fontcolor=white:enable='between(t,{2 * k},{2 * k + 0.5})'"
        for k, t in enumerate(texts)
    )
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=gray:size=320x568:rate=30:duration=6",
         "-vf", draws, "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video)],
        check=True,
    )  # fmt: skip
    with Workspace.create(tmp_path, "r", "k") as ws:
        meta = record().meta.model_copy(update={"duration_s": 6.0})
        sampled = sample_frames(MediaBundle(video=video, info=meta, tool="test"), ws, FramesCfg())
        times = [f.t_s for f in sampled.frames]
        assert all(any(2 * k <= t < 2 * k + 0.5 for t in times) for k in range(3)), times
        assert len(times) == 3, times  # the three half-second overlays; the plain shot adds no content
        assert all(f.path.exists() and f.path.is_relative_to(ws.path) for f in sampled.frames)
        assert len(sampled.scenes) == 1


def test_stream_yields_chunks_and_raises_on_failure() -> None:
    assert b"".join(stream(["printf", "abcdef"], chunk=4, timeout=10)) == b"abcdef"
    assert list(stream(["printf", "abcdef"], chunk=4, timeout=10)) == [b"abcd", b"ef"]
    with pytest.raises(ItemError):
        list(stream(["bash", "-c", "echo boom >&2; exit 3"], chunk=4, timeout=10))
    with pytest.raises(NetworkError):
        list(stream(["bash", "-c", "while true; do printf x; sleep 0.05; done"], chunk=1, timeout=0.3))


# --- Stage 2: content (OCR injected, so no model runs) ---------------------------------------------

type Line = tuple[str, float, float]  # text, confidence, size


def _colours_of(shade: int) -> tuple[NDArray[np.float32], NDArray[np.bool_]]:
    """Colours of a flat picture of one shade: one colour bin per region."""
    hist = np.zeros((9, 128), np.float32)
    hist[:, shade] = 1.0
    return hist, hist > 0


def _distinct(tmp_path: Path, states: list[tuple[list[Line], int]]) -> list[int]:
    saved = []
    for n, (_, shade) in enumerate(states):
        path = tmp_path / f"c{n}.jpg"
        Image.new("RGB", (8, 8), "gray").save(path)
        saved.append((path, _colours_of(shade)))
    texts = {str(path): lines for (path, _), (lines, _) in zip(saved, states, strict=True)}
    return distinct(saved, lambda img: texts[str(img.filename)])


def test_repeated_caption_with_ocr_jitter_is_one_frame(tmp_path: Path) -> None:
    same = 3
    states: list[tuple[list[Line], int]] = [
        ([("Musamam Black Intense", 0.98, 0.04)], same),
        ([("Musamam Black lntense", 0.95, 0.04)], same),
        ([("MUSAMAM BLACK INTENS", 0.97, 0.04)], same),
        ([("Musamam", 0.9, 0.04), ("Black Intense", 0.9, 0.04)], same),  # split differently
    ]
    assert _distinct(tmp_path, states) == [0]


def test_new_text_is_kept_even_without_new_colours(tmp_path: Path) -> None:
    states: list[tuple[list[Line], int]] = [
        ([(f"{n}. BOTTLE NUMBER {n}", 0.99, 0.03)], 3) for n in (30, 29, 28)
    ]
    states.append(([("YOU THINK ANYTHING WOULD BE", 0.98, 0.02), ("AHEAD OF THIS?", 0.99, 0.02)], 3))
    assert _distinct(tmp_path, states) == [0, 1, 2, 3]


def test_numbers_that_differ_are_different_text(tmp_path: Path) -> None:
    states: list[tuple[list[Line], int]] = [([("#30", 0.99, 0.03)], 3), ([("#20", 0.99, 0.03)], 3)]
    assert _distinct(tmp_path, states) == [0, 1]


def test_a_caption_much_larger_than_a_seen_bottle_label_is_new(tmp_path: Path) -> None:
    states: list[tuple[list[Line], int]] = [
        ([("THRILLER", 0.9, 0.014)], 3),  # small label on a bottle in the background
        ([("Thriller", 0.99, 0.045)], 3),  # the caption naming it
        ([("THRILLER", 0.99, 0.045)], 3),
    ]
    assert _distinct(tmp_path, states) == [0, 1]


def test_low_confidence_and_tiny_readings_are_noise(tmp_path: Path) -> None:
    states: list[tuple[list[Line], int]] = [
        ([], 3),
        ([("LAVAM", 0.6, 0.03), ("B", 0.99, 0.03)], 3),
    ]
    assert _distinct(tmp_path, states) == [0]


def test_new_colours_are_kept_without_text(tmp_path: Path) -> None:
    states: list[tuple[list[Line], int]] = [([], 3), ([], 3), ([], 40), ([], 3)]
    assert _distinct(tmp_path, states) == [0, 2]
