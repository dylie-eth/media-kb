"""Frame selection: a dense low-res scan keeps one frame per distinct piece of content.

ffmpeg decodes the video once at `frames.scan_fps`. Two stages:
1. States (Scanner). Each sample is compared, as a small gray picture in tiles, with every state so far. It
   is a new state when MIN_TILES tiles changed beyond SHIFT cells of movement, or at all on rigid tiles (an
   overlay). A state counts once the picture holds still for HOLD_S; an overlay-only change counts at once;
   content that never holds still is taken at its stillest sample after SETTLE_S, and at the end of the
   video a pending state that never held still nor settled is taken the same way.
2. Content (distinct). A state is kept as a frame only when it shows something no kept frame shows: new
   on-screen text (read by local OCR, matched fuzzily so OCR jitter on the same caption is not new) or new
   colours (NEW of a region in colours absent from that region of every kept frame: a new bottle, a new
   scene). A person gesturing or a camera swaying makes new states, not content.
Nothing is capped or sampled at fixed intervals: more content means more frames, and vision batches them
(`frames.batch`).
"""

from __future__ import annotations

import difflib
import functools
import hashlib
import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, Protocol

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
GRID: Final = 3  # colour regions per side
Y_BINS, C_BINS = 8, 4  # luma and chroma bins of the colour histogram
EDGE: Final = 24  # gray-level span around a cell above which it blends two colours: not counted
ABSENT: Final = 0.002  # a colour under this share of a region and its neighbours is absent there
NEW: Final = 0.04  # share of a region in absent colours that makes new content
LONG_SIDE_PX: Final = 1024
OCR_SCORE: Final = 0.8  # OCR lines below this confidence are noise (bottle texture, logos)
OCR_CHARS: Final = 3  # shorter lines are noise, unless they are a number (a ranking, a step)
SAME_LINE: Final = 0.75  # similarity ratio above which two lines are the same text
SAME_WORD: Final = 0.8  # similarity ratio above which two words are the same word
GROWN: Final = 2.0  # a seen text shown this many times taller is new again
VERSION: Final = (
    f"frames-v4:scan{SCAN_LONG}x{SCAN_SHORT}:cell{CELL}:tile{TILE}:shift{SHIFT}:fine{FINE}:still{STILL}:rigid{RIGID}for{RIGID_S}:diff{DIFF}"
    f":min{MIN_TILES}:cut{CUT}:hold{HOLD_S}:settle{SETTLE_S}"
    f":content:grid{GRID}:bins{Y_BINS}x{C_BINS}:edge{EDGE}:absent{ABSENT}:new{NEW}"
    f":ocr:rapidocr:score{OCR_SCORE}:chars{OCR_CHARS}:line{SAME_LINE}:word{SAME_WORD}:grown{GROWN}:px{LONG_SIDE_PX}"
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


def _colours(x: Cells, uv: NDArray[np.uint8] | None) -> tuple[NDArray[np.float32], NDArray[np.bool_]]:
    """Colour histogram per region (GRID x GRID; edges skipped) and the colours present in each region or
    a neighbour. uv: the two chroma planes at half the cell grid, when the video has colour."""
    h, w = x.shape
    y = x.reshape(h // 2, 2, w // 2, 2).mean(axis=(1, 3)).round().astype(np.int16)
    lo, hi = _range(y, 1)
    flat = (hi - lo < EDGE).astype(np.float32)
    q = y.astype(np.int32) * Y_BINS // 256
    n = Y_BINS
    if uv is not None:
        u, v = (c.astype(np.int32) * C_BINS // 256 for c in uv)
        q, n = (q * C_BINS + u) * C_BINS + v, Y_BINS * C_BINS * C_BINS
    rh, rw = q.shape[0] // GRID, q.shape[1] // GRID

    def regions[T: np.generic](a: NDArray[T]) -> NDArray[T]:
        return a[: rh * GRID, : rw * GRID].reshape(GRID, rh, GRID, rw).swapaxes(1, 2).reshape(GRID * GRID, -1)

    q = regions(q) + (np.arange(GRID * GRID) * n)[:, None]
    hist = np.bincount(q.ravel(), regions(flat).ravel(), GRID * GRID * n).reshape(GRID, GRID, n) / (rh * rw)
    p = np.pad(hist, ((1, 1), (1, 1), (0, 0)))
    near = np.maximum.reduce([p[dy : dy + GRID, dx : dx + GRID] for dy in range(3) for dx in range(3)])
    return hist.reshape(GRID * GRID, n).astype(np.float32), (near >= ABSENT).reshape(GRID * GRID, n)


def _absent(hist: NDArray[np.float32], present: NDArray[np.bool_]) -> float:
    """Largest share of a region in colours absent from that region of a kept frame."""
    return float((hist * ~present).sum(axis=-1).max())


@dataclass
class _Pick:
    i: int
    moving: int
    x: Cells
    xr: tuple[Cells, Cells]  # SHIFT ranges
    fr: tuple[Cells, Cells]  # FINE ranges
    rigid: NDArray[np.bool_]
    since: int
    overlay: int = 0  # rigid tiles changed since the last state: the pick of a moving stretch
    colours: tuple[NDArray[np.float32], NDArray[np.bool_]] | None = None


def _still(x: Cells, prev: Cells) -> NDArray[np.bool_]:
    h, w = x.shape
    return np.abs(x - prev).reshape(h // TILE, TILE, w // TILE, TILE).mean(axis=(1, 3)) < RIGID


def _rank(p: _Pick) -> tuple[int, int]:
    """Pick of a moving stretch: the biggest overlay change (small ones are noise), then the stillest."""
    return (p.overlay if p.overlay >= 2 * MIN_TILES else 0, -p.moving)


@dataclass
class Scanner:
    """Pure state machine over scan samples (stage 1). push() each gray picture (and its chroma), then
    finish() at the end; states, their colours and cuts are the result."""

    fps: float
    states: list[int] = field(default_factory=list[int])  # sample index of each candidate state
    colours: list[tuple[NDArray[np.float32], NDArray[np.bool_]]] = field(
        default_factory=list[tuple[NDArray[np.float32], NDArray[np.bool_]]]
    )  # colour histogram and present colours of each state, for the content stage
    cuts: list[int] = field(default_factory=list[int])  # sample index of each scene start
    _n: int = 0
    _prev: tuple[Cells, tuple[Cells, Cells]] | None = None
    _still_for: NDArray[np.int32] | None = None  # consecutive pixel-still samples per tile
    _held: int = 0  # consecutive samples with at most one moving tile
    _pending: _Pick | None = None
    _buf: NDArray[np.int16] | None = None  # state pictures: [x, shift lo, shift hi, fine lo, fine hi]

    @property
    def samples(self) -> int:
        return self._n

    def push(self, gray: NDArray[np.uint8], uv: NDArray[np.uint8] | None = None) -> None:
        """gray: the scan picture; uv: its two chroma planes at half the cell grid, if it has colour."""
        i, x = self._n, _cells(gray)
        self._n += 1
        fr, xr, near = _range(x, FINE), _range(x, SHIFT), _range(x, STILL)
        prev, self._prev = self._prev, (x, near)
        if prev is None:
            self.cuts.append(i)
            none = np.zeros((x.shape[0] // TILE, x.shape[1] // TILE), bool)
            self._state(_Pick(i, 0, x, xr, fr, none, i, colours=_colours(x, uv)))
            return
        moved = _changed(x, near, *prev)
        if moved.mean() >= CUT:
            self.cuts.append(i)
        still = _still(x, prev[0])
        self._still_for = np.where(still, (0 if self._still_for is None else self._still_for) + 1, 0)
        rigid = self._still_for >= max(1, round(RIGID_S * self.fps))
        pick = _Pick(i, int(moved.sum()), x, xr, fr, rigid, i, colours=_colours(x, uv))
        self._held = self._held + 1 if pick.moving <= 1 else 0
        coarse, fine = self._novelty(pick, last_only=True)
        if not (coarse or fine):
            self._pending = None  # back in the last state
            return
        held = self._held >= max(1, round(HOLD_S * self.fps))
        if fine and not coarse and self._differs(pick):  # only an overlay changed: keep it now
            self._pending = None
            self._state(pick)
            return
        if held:
            self._pending = None
            if self._differs(pick):
                self._state(pick)
            return
        assert self._buf is not None
        last = self._buf[:, len(self.states) - 1]
        pick.overlay = int((_changed(x, fr, last[0], (last[3], last[4])) & rigid).sum())
        p = self._pending
        if p is None or _rank(pick) > _rank(p):
            pick.since = p.since if p is not None else i
            self._pending = p = pick
        if (i - p.since) / self.fps >= SETTLE_S:
            self._pending = None
            if self._differs(p):
                self._state(p)

    def finish(self) -> None:
        """End of the video: judge a pending state that never held still nor settled."""
        p, self._pending = self._pending, None
        if p is not None and self._differs(p):
            self._state(p)

    def _differs(self, p: _Pick) -> bool:
        """True when p differs from every state."""
        coarse, fine = self._novelty(p)
        return coarse or fine

    def _novelty(self, p: _Pick, *, last_only: bool = False) -> tuple[bool, bool]:
        """(coarse, fine): p differs from every state (or the last) on the coarse or the rigid path."""
        assert self._buf is not None
        k = len(self.states)
        ys, lo, hi, flo, fhi = self._buf[:, k - 1 : k] if last_only else self._buf[:, :k]
        coarse = _changed(p.x, p.xr, ys, (lo, hi)).sum(axis=(-2, -1))
        fine = (_changed(p.x, p.fr, ys, (flo, fhi)) & p.rigid).sum(axis=(-2, -1))
        c, f = coarse >= MIN_TILES, fine >= MIN_TILES
        return bool((c | f).all() and c.all()), bool((c | f).all() and f.all())

    def _state(self, p: _Pick) -> None:
        """Record a new candidate state."""
        k = len(self.states)
        if self._buf is None or k == self._buf.shape[1]:
            grown = np.empty((5, max(16, 2 * k), *p.x.shape), np.int16)
            if self._buf is not None:
                grown[:, :k] = self._buf
            self._buf = grown
        self._buf[:, k] = (p.x, *p.xr, *p.fr)
        self.states.append(p.i)
        assert p.colours is not None
        self.colours.append(p.colours)


def scan(samples: Iterable[NDArray[np.uint8]], fps: float) -> Scanner:
    s = Scanner(fps)
    for g in samples:
        s.push(g)
    s.finish()
    return s


# --- Stage 2: content ---------------------------------------------------------------------------------


class ReadText(Protocol):
    """Reads the text lines of an image as (text, confidence, size) triples; size is the line's text height
    as a share of the image height."""

    def __call__(self, img: Image.Image) -> Sequence[tuple[str, float, float]]: ...


@functools.cache
def _engine() -> ReadText:
    from rapidocr import RapidOCR
    from rapidocr.utils.output import RapidOCROutput

    engine = RapidOCR(params={"Global.log_level": "error"})

    def run(img: Image.Image) -> list[tuple[str, float, float]]:
        out = engine(img)
        if not isinstance(out, RapidOCROutput) or out.txts is None or out.scores is None or out.boxes is None:
            return []
        sizes = [min(np.ptp(b[:, 0]), np.ptp(b[:, 1])) / img.height for b in out.boxes]
        return list(zip(out.txts, out.scores, sizes, strict=True))

    return run


def read_text(img: Image.Image) -> Sequence[tuple[str, float, float]]:
    """Local OCR (RapidOCR on onnxruntime; its models ship inside the package)."""
    return _engine()(img)


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def _similar(a: str, b: str, ratio: float) -> bool:
    return difflib.SequenceMatcher(None, a, b).ratio() >= ratio


def _matches(n: str, m: str) -> bool:
    """Same line, allowing OCR jitter (THRILLER / TNRILLER) and a line that is most of another."""
    if n == m:
        return True
    if re.findall(r"\d+", n) != re.findall(r"\d+", m):
        return False  # a different number is different text: #30 vs #20, step 1 vs step 2
    short, long = sorted((len(n), len(m)))
    return _similar(n, m, SAME_LINE) or (short >= 5 and short >= 0.7 * long and (n in m or m in n))


class _SeenText:
    """Text read so far, each line with the largest size it was seen at. A line is new unless it matches a
    seen line, or every word of it was seen before (a bottle label repeating its caption). A seen line is
    new again when it appears much larger: a caption naming what a small bottle label already showed."""

    def __init__(self) -> None:
        self.lines: list[tuple[str, float]] = []
        self.words: set[str] = set()

    def add(self, lines: Sequence[tuple[str, float, float]]) -> bool:
        """Remember the confident lines; True when one of them is new."""
        kept = [
            (n, _words(t), size)
            for t, score, size in lines
            if score >= OCR_SCORE and len(n := _norm(t)) >= (1 if n.isdigit() else OCR_CHARS)
        ]
        new = any(self._new(n, ws, size) for n, ws, size in kept)
        for n, ws, size in kept:
            self.lines.append((n, size))
            self.words.update(ws)
        return new

    def _new(self, n: str, ws: list[str], size: float) -> bool:
        if matched := [sz for m, sz in self.lines if _matches(n, m)]:
            return size >= GROWN * max(matched)
        sig = [w for w in ws if len(w) >= OCR_CHARS or w.isdigit()]
        return not (sig and all(self._word_seen(w) for w in sig))

    def _word_seen(self, w: str) -> bool:
        if w in self.words:
            return True
        if len(w) < OCR_CHARS:
            return False
        return any(
            (len(m) >= OCR_CHARS and _similar(w, m, SAME_WORD)) or (len(w) >= 4 and w in m)
            for m in self.words
        )


def distinct(
    states: Sequence[tuple[Path, tuple[NDArray[np.float32], NDArray[np.bool_]]]],
    ocr: ReadText = read_text,
) -> list[int]:
    """Stage 2: indices of the candidate states (saved image, colours) that show new text or new colours."""
    seen, kept = _SeenText(), []
    chosen: list[int] = []
    for n, (path, (hist, present)) in enumerate(states):
        with Image.open(path) as img:
            new_text = seen.add(ocr(img))
        new_colours = all(_absent(hist, k) > NEW for k in kept)
        if not kept or new_text or new_colours:
            kept.append(present)
            chosen.append(n)
    return chosen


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


def sample_frames(media: MediaBundle, ws: Workspace, cfg: FramesCfg, ocr: ReadText = read_text) -> Sampled:
    """One decode at scan_fps: each sample is scanned at low res; each candidate state is saved at full
    size from a short ring buffer (a settled pick is at most SETTLE_S old) as JPEG, then the content stage
    keeps the states with new text or new colours."""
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
    chroma_size = (scan_size[0] // (2 * CELL), scan_size[1] // (2 * CELL))
    argv = [
        "ffmpeg", "-v", "error", "-nostdin", "-i", str(video), "-an", "-sn",
        "-vf", f"fps={fps},scale={w}:{h}", "-pix_fmt", "yuv420p", "-f", "rawvideo", "-",
    ]  # fmt: skip
    size = w * h * 3 // 2
    s = Scanner(fps)
    ring: dict[int, bytes] = {}
    keep_back = int(SETTLE_S * fps) + 2
    saved = 0
    timeout = 120 + 3 * (media.info.duration_s or 600)

    def save_states() -> None:
        nonlocal saved
        for k in s.states[saved:]:
            _save(_rgb(ring[k], w, h), ws.file(f"c{saved:04d}.jpg"))
            saved += 1

    for i, raw in enumerate(stream(argv, chunk=size, timeout=timeout)):
        if len(raw) != size:
            break
        ring[i] = raw
        ring.pop(i - keep_back, None)
        luma = Image.frombuffer("L", (w, h), raw[: w * h])
        uv = np.stack(
            [
                np.asarray(
                    Image.frombuffer("L", (w // 2, h // 2), c).resize(chroma_size, Image.Resampling.BOX)
                )
                for c in (raw[w * h : w * h * 5 // 4], raw[w * h * 5 // 4 :])
            ]
        )
        s.push(np.asarray(luma.resize(scan_size, Image.Resampling.BOX)), uv)
        save_states()
    s.finish()
    save_states()
    candidates = [(ws.file(f"c{n:04d}.jpg"), c) for n, c in enumerate(s.colours)]
    chosen = distinct(candidates, ocr)
    frames: list[Frame] = []
    for n in chosen:
        src = candidates[n][0]
        out = ws.file(f"f{len(frames):04d}.jpg")
        src.rename(out)
        k = s.states[n]
        with Image.open(out) as img:
            frames.append(
                Frame(
                    t_s=round(k / fps, 2),
                    scene_idx=sum(1 for c in s.cuts if c <= k),
                    sha1=hashlib.sha1(out.read_bytes()).hexdigest(),
                    dhash=dhash(img),
                    path=out,
                )
            )
    for src, _ in candidates:
        src.unlink(missing_ok=True)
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
