"""Frame selection: a dense low-res scan keeps one frame per distinct visual state.

ffmpeg decodes the video once at `frames.scan_fps`. Each sample is compared, as a small gray picture in
tiles, with every kept frame. It is a new state when MIN_TILES tiles changed beyond SHIFT cells of
movement (a new bottle, a cut), or at all on rigid tiles (an overlay). Camera jitter and a nudged bottle
are not new states. A state counts once the picture holds still for HOLD_S; an overlay-only change counts
at once; content that never holds still is kept at its stillest sample after SETTLE_S. Nothing is capped
or sampled at fixed intervals: more states mean more frames, and vision batches them (`frames.batch`).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

import numpy as np
from numpy.typing import NDArray
from PIL import Image

from mkb.core.config import FramesCfg
from mkb.core.fsutil import Workspace
from mkb.core.models import Frame, MediaBundle, Sampled, SceneCut
from mkb.runtime.proc import run, stream

SCAN_LONG, SCAN_SHORT = 256, 144  # scan picture, oriented like the video; both divide by CELL * TILE
CELL: Final = 2  # px per cell (box-averaged; removes compression noise)
TILE: Final = 8  # cells per tile side (16 px of the scan, about 1/16 of the frame width)
SHIFT: Final = 3  # cells of movement tolerated when comparing two pictures
FINE: Final = 0  # tolerance on rigid tiles, where overlays live: thin text strokes must not blur away
STILL: Final = 1  # tolerance between consecutive samples (stillness and scene cuts)
RIGID: Final = 1.5  # mean gray-level change between samples under which a tile is pixel-still
RIGID_S: Final = 0.3  # a tile pixel-still this long is rigid (an overlay; a held hand still trembles)
DIFF: Final = 12.0  # mean gray-level change that marks a tile as changed
MIN_TILES: Final = 2  # changed tiles that make a new state
CUT: Final = 0.5  # share of tiles changed between consecutive samples that starts a new scene
HOLD_S: Final = 0.3  # a state counts once the picture holds still this long (talking hands rarely do)
SETTLE_S: Final = 1.0  # content that never holds still is kept after this long
LONG_SIDE_PX: Final = 1024
VERSION: Final = (
    f"frames-v2:scan{SCAN_LONG}x{SCAN_SHORT}:cell{CELL}:tile{TILE}:shift{SHIFT}:fine{FINE}:still{STILL}:rigid{RIGID}for{RIGID_S}:diff{DIFF}"
    f":min{MIN_TILES}:cut{CUT}:hold{HOLD_S}:settle{SETTLE_S}:px{LONG_SIDE_PX}"
)

type Cells = NDArray[np.int16]


def _cells(gray: NDArray[np.uint8]) -> Cells:
    h, w = gray.shape
    return gray.reshape(h // CELL, CELL, w // CELL, CELL).mean(axis=(1, 3)).round().astype(np.int16)


def _range(x: Cells, r: int) -> tuple[Cells, Cells]:
    """Per-cell min and max over a (2r+1)^2 neighbourhood (separable)."""
    h, w = x.shape
    p = np.pad(x, r, mode="edge")
    rows = [p[dy : dy + h] for dy in range(2 * r + 1)]
    lo_r, hi_r = np.minimum.reduce(rows), np.maximum.reduce(rows)
    cols_lo = [lo_r[:, dx : dx + w] for dx in range(2 * r + 1)]
    cols_hi = [hi_r[:, dx : dx + w] for dx in range(2 * r + 1)]
    return np.minimum.reduce(cols_lo), np.maximum.reduce(cols_hi)


def _changed(x: Cells, xr: tuple[Cells, Cells], y: Cells, yr: tuple[Cells, Cells]) -> NDArray[np.bool_]:
    """Tiles where x and y differ beyond the shift tolerance; y may carry a leading batch axis."""
    (xlo, xhi), (ylo, yhi) = xr, yr
    d = np.maximum(np.maximum(x - yhi, ylo - x), np.maximum(y - xhi, xlo - y))
    np.maximum(d, 0, out=d)
    h, w = d.shape[-2:]
    tiles = d.reshape(*d.shape[:-2], h // TILE, TILE, w // TILE, TILE).sum(axis=(-3, -1), dtype=np.int32)
    return tiles > DIFF * TILE * TILE


@dataclass
class _Pick:
    i: int
    moving: int
    x: Cells
    xr: tuple[Cells, Cells]  # SHIFT ranges
    fr: tuple[Cells, Cells]  # FINE ranges
    rigid: NDArray[np.bool_]
    since: int
    overlay: int = 0  # rigid tiles changed since the last kept frame: the pick of a moving stretch


def _still(x: Cells, prev: Cells) -> NDArray[np.bool_]:
    h, w = x.shape
    return np.abs(x - prev).reshape(h // TILE, TILE, w // TILE, TILE).mean(axis=(1, 3)) < RIGID


def _rank(p: _Pick) -> tuple[int, int]:
    """Pick of a moving stretch: the biggest overlay change (small ones are noise), then the stillest."""
    return (p.overlay if p.overlay >= 2 * MIN_TILES else 0, -p.moving)


@dataclass
class Scanner:
    """Pure state machine over scan samples. push() each gray picture, then read kept and cuts.

    A sample differs from a kept picture when MIN_TILES tiles changed beyond SHIFT cells of movement,
    or, on rigid tiles (pixel-still for RIGID_S, like an overlay), beyond FINE cells."""

    fps: float
    kept: list[int] = field(default_factory=list[int])
    cuts: list[int] = field(default_factory=list[int])  # sample index of each scene start
    _n: int = 0
    _prev: tuple[Cells, tuple[Cells, Cells]] | None = None
    _still_for: NDArray[np.int32] | None = None  # consecutive pixel-still samples per tile
    _held: int = 0  # consecutive samples with at most one moving tile
    _pending: _Pick | None = None
    _buf: NDArray[np.int16] | None = None  # kept pictures: [x, shift lo, shift hi, fine lo, fine hi]

    @property
    def samples(self) -> int:
        return self._n

    def push(self, gray: NDArray[np.uint8]) -> None:
        i, x = self._n, _cells(gray)
        self._n += 1
        fr, xr, near = _range(x, FINE), _range(x, SHIFT), _range(x, STILL)
        prev, self._prev = self._prev, (x, near)
        if prev is None:
            self.cuts.append(i)
            self._keep(_Pick(i, 0, x, xr, fr, np.zeros((1, 1), bool), i))
            return
        moved = _changed(x, near, *prev)
        if moved.mean() >= CUT:
            self.cuts.append(i)
        still = _still(x, prev[0])
        self._still_for = np.where(still, (0 if self._still_for is None else self._still_for) + 1, 0)
        rigid = self._still_for >= max(1, round(RIGID_S * self.fps))
        pick = _Pick(i, int(moved.sum()), x, xr, fr, rigid, i)
        self._held = self._held + 1 if pick.moving <= 1 else 0
        coarse, fine = self._novelty(pick, last_only=True)
        if not (coarse or fine):
            self._pending = None  # back in the last kept state
            return
        held = self._held >= max(1, round(HOLD_S * self.fps))
        if fine and not coarse and self._differs(pick):  # only an overlay changed: keep it now
            self._pending = None
            self._keep(pick)
            return
        if held:
            self._pending = None
            if self._differs(pick):
                self._keep(pick)
            return
        assert self._buf is not None
        last = self._buf[:, len(self.kept) - 1]
        pick.overlay = int((_changed(x, fr, last[0], (last[3], last[4])) & rigid).sum())
        p = self._pending
        if p is None or _rank(pick) > _rank(p):
            pick.since = p.since if p is not None else i
            self._pending = p = pick
        if (i - p.since) / self.fps >= SETTLE_S:
            self._pending = None
            if self._differs(p):
                self._keep(p)

    def _differs(self, p: _Pick) -> bool:
        """True when p differs from every kept picture."""
        coarse, fine = self._novelty(p)
        return coarse or fine

    def _novelty(self, p: _Pick, *, last_only: bool = False) -> tuple[bool, bool]:
        """(coarse, fine): p differs from every kept picture (or the last) on the coarse or the rigid path."""
        assert self._buf is not None
        k = len(self.kept)
        ys, lo, hi, flo, fhi = self._buf[:, k - 1 : k] if last_only else self._buf[:, :k]
        coarse = _changed(p.x, p.xr, ys, (lo, hi)).sum(axis=(-2, -1))
        fine = (_changed(p.x, p.fr, ys, (flo, fhi)) & p.rigid).sum(axis=(-2, -1))
        c, f = coarse >= MIN_TILES, fine >= MIN_TILES
        return bool((c | f).all() and c.all()), bool((c | f).all() and f.all())

    def _keep(self, p: _Pick) -> None:
        k = len(self.kept)
        if self._buf is None or k == self._buf.shape[1]:
            grown = np.empty((5, max(16, 2 * k), *p.x.shape), np.int16)
            if self._buf is not None:
                grown[:, :k] = self._buf
            self._buf = grown
        self._buf[:, k] = (p.x, *p.xr, *p.fr)
        self.kept.append(p.i)


def scan(samples: Iterable[NDArray[np.uint8]], fps: float) -> Scanner:
    s = Scanner(fps)
    for g in samples:
        s.push(g)
    return s


def dhash(img: Image.Image, size: int = 8) -> str:
    g = img.convert("L").resize((size + 1, size), Image.Resampling.LANCZOS)
    px: list[int] = [int(v) for v in g.tobytes()]
    bits = "".join(
        "1" if px[r * (size + 1) + c] > px[r * (size + 1) + c + 1] else "0"
        for r in range(size)
        for c in range(size)
    )
    return f"{int(bits, 2):016x}"


def _save(img: Image.Image, path: Path) -> Image.Image:
    img = img.convert("RGB")
    img.thumbnail((LONG_SIDE_PX, LONG_SIDE_PX))
    img.save(path, "JPEG", quality=85)
    return img


def _frame(img: Image.Image, out: Path, t: float, scene: int) -> Frame:
    small = _save(img, out)
    return Frame(
        t_s=t, scene_idx=scene, sha1=hashlib.sha1(out.read_bytes()).hexdigest(), dhash=dhash(small), path=out
    )


def _display_size(video: Path) -> tuple[int, int]:
    """Width and height as decoded (rotation applied), scaled to fit LONG_SIDE_PX, even."""
    out = run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height:stream_side_data=rotation",
            "-of",
            "json",
            str(video),
        ],
        timeout=60,
    ).stdout
    st = (json.loads(out or "{}").get("streams") or [{}])[0]
    w, h = int(st.get("width") or 0), int(st.get("height") or 0)
    rot = next((abs(int(d["rotation"])) for d in st.get("side_data_list", []) if "rotation" in d), 0)
    if rot % 180 == 90:
        w, h = h, w
    k = min(1.0, LONG_SIDE_PX / max(w, h, 1))
    return max(2, round(w * k / 2) * 2), max(2, round(h * k / 2) * 2)


def _rgb(yuv: bytes, w: int, h: int) -> Image.Image:
    """yuv420p (limited range, BT.709) to RGB."""
    a = np.frombuffer(yuv, np.uint8)
    y = a[: w * h].reshape(h, w).astype(np.float32) - 16
    u, v = (
        np.repeat(np.repeat(p.reshape(h // 2, w // 2), 2, 0), 2, 1).astype(np.float32) - 128
        for p in (a[w * h : w * h * 5 // 4], a[w * h * 5 // 4 :])
    )
    y *= 255 / 219
    u *= 255 / 224
    v *= 255 / 224
    rgb = np.stack([y + 1.5748 * v, y - 0.1873 * u - 0.4681 * v, y + 1.8556 * u], axis=-1)
    return Image.fromarray(rgb.clip(0, 255).astype(np.uint8), "RGB")


def sample_frames(media: MediaBundle, ws: Workspace, cfg: FramesCfg) -> Sampled:
    """One decode at scan_fps: each sample is scanned at low res; a kept one is saved at full size from a
    short ring buffer (a settled pick is at most SETTLE_S old)."""
    if media.images:  # photo post: every slide is a frame; t = slide index
        frames = [
            _frame(Image.open(p), ws.file(f"f{i:04d}.jpg"), float(i), i + 1)
            for i, p in enumerate(media.images)
        ]
        scenes = tuple(SceneCut(index=f.scene_idx, start_s=f.t_s, end_s=f.t_s + 1) for f in frames)
        return Sampled(frames=tuple(frames), scenes=scenes)
    assert media.video is not None
    video, fps = media.video, cfg.scan_fps
    w, h = _display_size(video)
    scan_size = (SCAN_LONG, SCAN_SHORT) if w > h else (SCAN_SHORT, SCAN_LONG)
    argv = [
        "ffmpeg", "-v", "error", "-nostdin", "-i", str(video), "-an", "-sn",
        "-vf", f"fps={fps},scale={w}:{h}", "-pix_fmt", "yuv420p", "-f", "rawvideo", "-",
    ]  # fmt: skip
    size = w * h * 3 // 2
    s = Scanner(fps)
    ring: dict[int, bytes] = {}
    keep_back = int(SETTLE_S * fps) + 2
    frames: list[Frame] = []
    timeout = 120 + 3 * (media.info.duration_s or 600)
    for i, raw in enumerate(stream(argv, chunk=size, timeout=timeout)):
        if len(raw) != size:
            break
        ring[i] = raw
        ring.pop(i - keep_back, None)
        luma = Image.frombuffer("L", (w, h), raw[: w * h])
        s.push(np.asarray(luma.resize(scan_size, Image.Resampling.BOX)))
        for k in s.kept[len(frames) :]:
            scene = sum(1 for c in s.cuts if c <= k)
            frames.append(
                _frame(_rgb(ring[k], w, h), ws.file(f"f{len(frames):04d}.jpg"), round(k / fps, 2), scene)
            )
    duration = media.info.duration_s or s.samples / fps
    starts = [c / fps for c in s.cuts]
    scenes = tuple(
        SceneCut(
            index=n + 1,
            start_s=round(a, 2),
            end_s=round(starts[n + 1] if n + 1 < len(starts) else duration, 2),
        )
        for n, a in enumerate(starts)
    )
    return Sampled(frames=tuple(frames), scenes=scenes)
