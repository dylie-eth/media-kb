"""Silero VAD (ONNX via onnxruntime, no torch): the speech gate that stops STT on music-only clips."""

from __future__ import annotations

import os
import urllib.request
import wave
from pathlib import Path
from typing import Any, Final

import numpy as np

from mkb.core.errors import NetworkError, ProviderUnavailable
from mkb.core.fsutil import sha256_file
from mkb.core.models import SpeechGate
from mkb.runtime.net import call

MODEL_URL: Final = "https://github.com/snakers4/silero-vad/raw/v6.2/src/silero_vad/data/silero_vad.onnx"
VERSION: Final = "silero-vad-6.2-onnx"
THRESHOLD: Final = 0.5
MIN_SPEECH_S: Final = 0.5  # below this, STT is skipped
_SR: Final = 16000
_WIN: Final = 512
_CTX: Final = 64


def model_path() -> Path:
    cache = Path(os.environ.get("MKB_CACHE_DIR", Path.home() / ".cache" / "mkb"))
    path = cache / "silero_vad.onnx"
    if not path.exists():
        cache.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".part")

        def download() -> None:
            try:
                urllib.request.urlretrieve(MODEL_URL, tmp)
            except OSError as e:
                raise NetworkError(f"could not download the Silero VAD model: {e}") from e

        try:
            call(download)
        except NetworkError as e:
            raise ProviderUnavailable(str(e)) from e
        tmp.replace(path)
    return path


def read_wav(path: Path) -> np.ndarray[Any, np.dtype[np.float32]]:
    with wave.open(str(path), "rb") as w:
        if w.getframerate() != _SR or w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise ValueError("expected 16 kHz mono 16-bit WAV")
        data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    return (data.astype(np.float32) / 32768.0).astype(np.float32)


class SpeechGater:
    """Concrete (one ONNX implementation runs everywhere); runs on the CPU lane."""

    def __init__(self) -> None:
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        self._sess = ort.InferenceSession(
            str(model_path()), sess_options=opts, providers=["CPUExecutionProvider"]
        )
        self.model_sha = sha256_file(model_path())[:8]

    def version(self) -> str:
        return f"{VERSION}+{self.model_sha}"

    def probabilities(self, audio: np.ndarray[Any, np.dtype[np.float32]]) -> list[float]:
        state = np.zeros((2, 1, 128), dtype=np.float32)
        context = np.zeros((1, _CTX), dtype=np.float32)
        sr = np.array(_SR, dtype=np.int64)
        probs: list[float] = []
        for i in range(0, len(audio) - _WIN + 1, _WIN):
            chunk = audio[i : i + _WIN].reshape(1, _WIN)
            x = np.concatenate([context, chunk], axis=1)
            out, state = self._sess.run(None, {"input": x, "state": state, "sr": sr})
            context = x[:, -_CTX:]
            probs.append(float(np.asarray(out[0]).reshape(-1)[0]))  # pyright: ignore[reportIndexIssue]
        return probs

    def gate(self, audio: Path | None) -> SpeechGate:
        if audio is None:
            return SpeechGate(speech_s=0.0, windows=(), has_speech=False)
        probs = self.probabilities(read_wav(audio))
        step = _WIN / _SR
        windows: list[tuple[float, float]] = []
        start: float | None = None
        for i, p in enumerate([*probs, 0.0]):
            if p >= THRESHOLD and start is None:
                start = i * step
            elif p < THRESHOLD - 0.15 and start is not None:
                windows.append((round(start, 2), round(i * step, 2)))
                start = None
        merged: list[tuple[float, float]] = []
        for a, b in windows:  # close gaps shorter than 0.3 s
            if merged and a - merged[-1][1] < 0.3:
                merged[-1] = (merged[-1][0], b)
            else:
                merged.append((a, b))
        speech = sum(b - a for a, b in merged)
        return SpeechGate(speech_s=speech, windows=tuple(merged), has_speech=speech >= MIN_SPEECH_S)
