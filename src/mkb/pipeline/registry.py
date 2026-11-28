"""Static provider table (one default per stage), privacy check, lazy construction (ADR-024, ADR-032)."""

from __future__ import annotations

import importlib
import shutil
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from mkb.core.config import Secrets, Settings
from mkb.core.errors import PolicyError, ProviderUnavailable
from mkb.core.models import SourceKind
from mkb.core.types import DataPolicy, Kind

# Classes are imported lazily from these strings: no import-time registration, no entry points.
PROVIDERS: Final[Mapping[tuple[Kind, str], str]] = {
    ("collector", "ytdlp"): "mkb.acquire.ytdlp:YtDlpCollector",
    ("collector", "gallery-dl"): "mkb.acquire.gallerydl:GalleryDlCollector",  # liked / saved (v1.3)
    ("collector", "export"): "mkb.acquire.export:ExportCollector",
    ("collector", "urls"): "mkb.acquire.local:UrlListCollector",
    ("collector", "local-files"): "mkb.acquire.local:LocalFilesCollector",
    ("downloader", "local"): "mkb.acquire.local:LocalFileDownloader",
    ("downloader", "gallery-dl"): "mkb.acquire.gallerydl:GalleryDlDownloader",  # photo posts + fallback
    ("downloader", "ytdlp"): "mkb.acquire.ytdlp:YtDlpDownloader",
    ("transcriber", "default"): "mkb.extract.stt:MlxAudioTranscriber",
    ("transcriber", "mlx"): "mkb.extract.stt:MlxAudioTranscriber",
    ("transcriber", "faster-whisper"): "mkb.extract.stt:FasterWhisperTranscriber",
    ("llm", "default"): "mkb.llm.client:OpenAICompatLlm",
    ("wiki", "default"): "mkb.kb.wiki:MkbCompiler",
    ("search", "default"): "mkb.search.qmd:QmdIndex",
}

# Which collector discovers which source kind. Downloaders are tried in this order (can_fetch decides).
COLLECTOR_FOR: Final[Mapping[SourceKind, str]] = {
    "collection": "ytdlp",
    "profile": "ytdlp",
    "liked": "gallery-dl",
    "saved": "gallery-dl",
    "export": "export",
    "urls": "urls",
    "local-files": "local-files",
}
DOWNLOADER_ORDER: Final = ("local", "gallery-dl", "ytdlp")
FALLBACK_DOWNLOADER: Final = "gallery-dl"


def build[P](
    kind: Kind,
    name: str,
    settings: Settings,
    secrets: Secrets,
    proto: type[P],
    providers: Mapping[tuple[Kind, str], str] | None = None,
    **kw: Any,
) -> P:
    """Import the class, construct it, check it satisfies `proto`, and enforce privacy.local_only."""
    table = {**PROVIDERS, **(providers or {})}
    try:
        target = table[(kind, name)]
    except KeyError:
        raise ProviderUnavailable(f"no {kind} provider named {name!r}") from None
    mod_name, _, cls_name = target.partition(":")
    try:
        cls = getattr(importlib.import_module(mod_name), cls_name)
    except ImportError as e:
        raise ProviderUnavailable(f"{kind} {name!r} needs a missing extra: {e}") from e
    obj = cls(settings, secrets, **kw)
    if not isinstance(obj, proto):  # runtime_checkable: members exist
        raise TypeError(f"{target} does not implement {getattr(proto, '__name__', proto)}")
    if settings.privacy.local_only and getattr(obj, "data_policy", None) is not DataPolicy.LOCAL:
        raise PolicyError(f"{kind} {name!r} is hosted but privacy.local_only=true")
    return obj


@dataclass(frozen=True, slots=True)
class ProviderStatus:
    name: str
    ok: bool
    detail: str


def available(settings: Settings, secrets: Secrets) -> list[ProviderStatus]:
    """For `mkb doctor`: binaries, extras, keys. Never raises."""
    out: list[ProviderStatus] = []
    for binary in ("ffmpeg", "ffprobe", "qmd", "gallery-dl", "node"):
        path = shutil.which(binary)
        out.append(ProviderStatus(binary, path is not None, path or "not on PATH"))
    backend = settings.stt.resolved()
    imported: dict[str, bool] = {}
    for mod, why in (
        ("yt_dlp", "downloads"),
        ("onnxruntime", "speech gate"),
        ("mlx_audio", "Mac STT (mac extra)"),
        ("mlx_vlm", "local vision (mac extra)"),
        ("faster_whisper", "Linux STT (linux extra)"),
    ):
        try:
            m = importlib.import_module(mod)
            imported[mod] = True
            out.append(ProviderStatus(mod, True, f"{getattr(m, '__version__', 'installed')} ({why})"))
        except Exception:
            imported[mod] = False
            out.append(ProviderStatus(mod, False, f"not importable ({why})"))
    stt_mod = "faster_whisper" if backend == "faster-whisper" else "mlx_audio"
    stt_extra = "linux" if backend == "faster-whisper" else "mac"
    stt_ok = imported[stt_mod]
    stt_detail = f"{backend} (stt.backend={settings.stt.backend}, model={settings.stt.model})"
    if not stt_ok:
        stt_detail += (
            f" — not importable; uv sync --extra {stt_extra}, then uv run --no-sync "
            "(plain uv run drops extras)"
        )
    out.append(ProviderStatus("stt", stt_ok, stt_detail))
    out.append(
        ProviderStatus(
            "summarize",
            True,
            "on"
            if settings.llm.summarize
            else "off — notes keep a summary gap; see mkb fill pending --stage summary",
        )
    )
    vis = settings.llm.vision
    vis_ok = imported["mlx_vlm"] if vis == "local" else True
    vis_detail = f"{vis}"
    if vis == "external":
        vis_detail += " — notes keep a visual gap; see mkb fill pending --stage visual"
    elif vis == "local" and not vis_ok:
        vis_detail += " — not importable; uv sync --extra mac, then uv run --no-sync"
    out.append(ProviderStatus("vision", vis_ok, vis_detail))
    wiki = settings.llm.wiki
    out.append(
        ProviderStatus(
            "wiki",
            True,
            f"{wiki}" + (" — see mkb fill pending --stage wiki" if wiki == "external" else ""),
        )
    )
    hosted = [
        r
        for r in ("vision", "wiki") + (("summary",) if settings.llm.summarize else ())
        if getattr(settings.llm, r) == "openrouter"
    ]
    if hosted:
        has = secrets.openrouter_api_key is not None
        out.append(
            ProviderStatus(
                "openrouter key",
                has,
                f"needed by {', '.join(hosted)}" + ("" if has else ": set MKB_OPENROUTER_API_KEY in .env"),
            )
        )
    c = settings.network.cookies_file
    if c is not None:
        out.append(ProviderStatus("cookies file", c.exists(), str(c)))
    return out
