"""STT backends and the hallucination filters every transcript goes through.

mlx-audio (Parakeet / Whisper turbo) on Apple Silicon; faster-whisper (CTranslate2, CPU int8) on Linux.
"""

from __future__ import annotations

import importlib.metadata
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any, ClassVar, Final

from mkb.core.config import Secrets, Settings
from mkb.core.errors import ModelError, ProviderUnavailable
from mkb.core.models import Segment, SpeechGate, Transcript
from mkb.core.types import DataPolicy, Lane, LangCode

PARAKEET: Final = "mlx-community/parakeet-tdt-0.6b-v3"
WHISPER: Final = "mlx-community/whisper-large-v3-turbo"
# Parakeet TDT v3 covers 25 European languages.
PARAKEET_LANGS: Final = frozenset(
    [
        "bg",
        "hr",
        "cs",
        "da",
        "nl",
        "en",
        "et",
        "fi",
        "fr",
        "de",
        "el",
        "hu",
        "it",
        "lv",
        "lt",
        "mt",
        "pl",
        "pt",
        "ro",
        "sk",
        "sl",
        "es",
        "sv",
        "ru",
        "uk",
    ]
)
MIN_LOGPROB: Final = -1.0
MAX_NO_SPEECH_PROB: Final = 0.6  # whisper: drop likely-nonspeech segments (music, noise)
_BOILERPLATE: Final = re.compile(
    r"^(thank you for watching|thanks for watching|subtitles by|please subscribe|like and subscribe|"
    r"see you (in the )?next (time|video)|amara\.org)",
    re.IGNORECASE,
)


def filter_segments(segs: Sequence[Segment], gate: SpeechGate, duration: float | None) -> tuple[Segment, ...]:
    """Mark (never delete) segments that are likely hallucinations; dropped ones stay in the sidecar."""
    out: list[Segment] = []
    prev = ""
    for s in segs:
        text = s.text.strip()
        reason: Any = None
        if s.avg_logprob is not None and s.avg_logprob < MIN_LOGPROB:
            reason = "low_logprob"
        elif text.casefold() == prev.casefold():
            reason = "repeat"
        elif _BOILERPLATE.match(text):
            reason = "boilerplate"
        elif (duration is not None and s.start_s > duration + 0.5) or (
            gate.windows and not any(a - 0.5 <= s.end_s and s.start_s <= b + 0.5 for a, b in gate.windows)
        ):
            reason = "outside_speech"
        out.append(s.model_copy(update={"text": text, "dropped": reason}))
        if reason is None:
            prev = text
    return tuple(out)


class MlxAudioTranscriber:
    name: ClassVar[str] = "mlx-audio"
    lane: ClassVar[Lane] = Lane.GPU
    data_policy: ClassVar[DataPolicy] = DataPolicy.LOCAL

    def __init__(self, settings: Settings, secrets: Secrets) -> None:
        try:
            self._ver = importlib.metadata.version("mlx-audio")
            from mlx_audio.stt.utils import load_model  # pyright: ignore[reportMissingImports]
        except (ImportError, importlib.metadata.PackageNotFoundError) as e:
            raise ProviderUnavailable(
                'speech-to-text needs the mac extra: uv tool install -e ".[mac]"'
            ) from e
        self._load: Any = load_model
        self._models: dict[str, Any] = {}

    def version(self) -> str:
        return f"mlx-audio/{self._ver}+{PARAKEET.split('/')[-1]}|{WHISPER.split('/')[-1]}"

    def _model(self, repo: str) -> Any:
        if repo not in self._models:
            self._models[repo] = self._load(repo)
        return self._models[repo]

    def transcribe(self, audio: Path, gate: SpeechGate, lang: LangCode | None) -> Transcript:
        if not gate.has_speech:
            return Transcript(source="none", skipped_reason="no_speech", speech_s=gate.speech_s)
        use_parakeet = lang is None or lang.split("-")[0] in PARAKEET_LANGS
        repo = PARAKEET if use_parakeet else WHISPER
        try:
            if use_parakeet:
                res = self._model(repo).generate(str(audio))
                segs = [
                    Segment(
                        start_s=max(0.0, float(s.start)),
                        end_s=max(float(s.end), float(s.start), 0.0),
                        text=str(s.text),
                    )
                    for s in res.sentences
                    if str(s.text).strip()
                ]
                language = (lang or "en").split("-")[0]
            else:
                res = self._model(repo).generate(str(audio), language=lang)
                segs = [
                    Segment(
                        start_s=max(0.0, float(s["start"])),
                        end_s=max(float(s["end"]), float(s["start"])),
                        text=str(s["text"]),
                        avg_logprob=float(s.get("avg_logprob", 0.0)),
                    )
                    for s in (res.segments or [])
                    if str(s["text"]).strip()
                ]
                language = str(res.language or lang or "und")[:3].lower()
        except Exception as e:  # MLX raises plain RuntimeErrors
            raise ModelError(f"{repo}: {e}") from e
        kept = filter_segments(segs, gate, None)
        return Transcript(
            source="stt",
            language=language if re.fullmatch(r"[a-z]{2,3}", language) else None,
            model=repo.split("/")[-1],
            segments=kept,
            speech_s=gate.speech_s,
        )


class FasterWhisperTranscriber:
    name: ClassVar[str] = "faster-whisper"
    lane: ClassVar[Lane] = Lane.CPU
    data_policy: ClassVar[DataPolicy] = DataPolicy.LOCAL

    def __init__(self, settings: Settings, secrets: Secrets) -> None:
        try:
            from faster_whisper import WhisperModel  # pyright: ignore[reportMissingImports]

            self._ver = importlib.metadata.version("faster-whisper")
        except (ImportError, importlib.metadata.PackageNotFoundError) as e:
            raise ProviderUnavailable(
                'speech-to-text needs the linux extra: uv tool install -e ".[linux]"'
            ) from e
        self._WhisperModel = WhisperModel
        self._name = settings.stt.model
        self._cache = settings.project.model_cache_dir
        self._model: Any = None

    def version(self) -> str:
        return f"faster-whisper/{self._ver}+{self._name}+int8"

    def _load(self) -> Any:
        if self._model is None:
            root = self._cache.expanduser()
            root.mkdir(parents=True, exist_ok=True)
            self._model = self._WhisperModel(
                self._name, device="cpu", compute_type="int8", download_root=str(root)
            )
        return self._model

    def transcribe(self, audio: Path, gate: SpeechGate, lang: LangCode | None) -> Transcript:
        if not gate.has_speech:
            return Transcript(source="none", skipped_reason="no_speech", speech_s=gate.speech_s)
        code = lang.split("-")[0] if lang else None
        try:
            segments, info = self._load().transcribe(str(audio), language=code, vad_filter=False, beam_size=1)
            segs = [
                Segment(
                    start_s=max(0.0, float(s.start)),
                    end_s=max(float(s.end), float(s.start), 0.0),
                    text=str(s.text).strip(),
                    avg_logprob=float(s.avg_logprob) if s.avg_logprob is not None else None,
                )
                for s in segments
                if str(s.text).strip() and float(getattr(s, "no_speech_prob", 0) or 0) <= MAX_NO_SPEECH_PROB
            ]
            language = str(info.language or code or "und")[:3].lower()
        except Exception as e:
            raise ModelError(f"{self._name}: {e}") from e
        return Transcript(
            source="stt",
            language=language if re.fullmatch(r"[a-z]{2,3}", language) else None,
            model=self._name,
            segments=filter_segments(segs, gate, None),
            speech_s=gate.speech_s,
        )
