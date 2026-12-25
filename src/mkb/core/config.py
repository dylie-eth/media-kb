"""Layered config: defaults, user file, project mkb.toml, its sibling mkb.local.toml, MKB_* env.

The project file is `--config`, else `$MKB_CONFIG`, else the nearest mkb.toml in cwd or a parent
directory, so commands work from any subdirectory of the project.

TOML files are loaded by `TomlConfigSettingsSource` (`deep_merge=True`). Path fields are
resolved against the file that set them; leftovers (defaults and env) against cwd.
Secrets live only in `Secrets` (env + .env), so Settings stays secret-free and printable
(`mkb config show`).
"""

from __future__ import annotations

import os
import sys
from collections.abc import Collection, Mapping, Sequence
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any, ClassVar, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, SecretStr, ValidationError, model_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

from mkb.core.errors import ConfigError, PolicyError
from mkb.core.models import ExportSrc, LocalFilesSrc, OwnListSrc, SourceSpec
from mkb.core.types import KbName, LlmRole, LlmTarget, SttBackend, Tag, VisionTarget, WikiTarget


class Section(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ProjectCfg(Section):
    kbs_dir: Path = Path("kbs")
    state_dir: Path = Path("state")
    tmp_dir: Path = Path("tmp")
    model_cache_dir: Path = Path("model-cache")  # not .cache: survives box replacement
    min_free_disk_gb: float = 5.0
    lock_timeout_s: float = Field(default=300.0, gt=0)  # how long a write waits for state/mkb.lock


class PrivacyCfg(Section):
    local_only: bool = False  # true forbids every hosted call


class NetworkCfg(Section):
    cookies_file: Path | None = None  # Netscape cookies.txt; required by liked/saved sources
    proxy: str | None = None  # e.g. a residential proxy; sticky per run
    impersonate: str | None = None  # e.g. "chrome" (curl_cffi) when TikTok fingerprinting bites


class RateLimitCfg(Section):
    download_gap_s: tuple[float, float] = (5.0, 15.0)
    max_downloads_per_run: int = Field(default=300, ge=1)
    breaker_threshold: int = Field(default=5, ge=1)
    max_attempts: int = Field(default=5, ge=1)

    @model_validator(mode="after")
    def _gap_order(self) -> Self:
        lo, hi = self.download_gap_s
        if not 0 <= lo <= hi:
            raise ValueError("ratelimit.download_gap_s must be [low, high] with 0 <= low <= high")
        return self


class LanesCfg(Section):
    """Workers per pipeline stage and the queue between stages. Downloads are always one at a time."""

    cpu: int = Field(default=2, ge=1)  # extract workers (audio, VAD, frames, STT)
    net: int = Field(default=4, ge=1)  # observe and summary workers (model calls)
    buffer: int = Field(default=1, ge=0)  # items queued before each stage; bounds disk and work


class FramesCfg(Section):
    """Frame selection (extract/frames.py). Every state with new content becomes a frame; none are capped."""

    scan_fps: float = Field(default=10.0, gt=0, le=60)  # 10 always catches an on-screen state of 0.4 s
    batch: int = Field(default=16, ge=1)  # frames per vision call; more calls, never fewer frames


class LlmCfg(Section):
    vision: VisionTarget = "local"  # frames never leave the Mac by default; "external" = runner fill
    summary: LlmTarget = "openrouter"  # Haiku 5.5 via OpenRouter ZDR; "local" is the offline switch
    wiki: WikiTarget = "openrouter"  # "external" = runner fill of topic overviews
    local_model: str = "mlx-community/Qwen3-VL-4B-Instruct-4bit"
    openrouter_model: str = "anthropic/claude-haiku-5.5"
    summarize: bool = False  # true: call the summary LLM during process; else leave a summary gap
    max_usd_per_run: float = Field(default=5.0, ge=0)

    def target(self, role: LlmRole) -> LlmTarget | VisionTarget | WikiTarget:
        if role == "vision":
            return self.vision
        return self.summary if role == "summary" else self.wiki


class SttCfg(Section):
    backend: SttBackend = "auto"  # mlx on macOS, faster-whisper on Linux
    model: str = "small"  # faster-whisper size or repo; ignored by mlx

    def resolved(self) -> Literal["mlx", "faster-whisper"]:
        if self.backend != "auto":
            return self.backend
        return "mlx" if sys.platform == "darwin" else "faster-whisper"


class KBCfg(Section):
    title: str
    description: str = ""
    sources: tuple[SourceSpec, ...] = Field(min_length=1)
    tags: Mapping[Tag, tuple[Tag, ...]] = {}  # optional vocabulary: group -> allowed tags

    @model_validator(mode="after")
    def _vocabulary(self) -> Self:
        allowed = [t for group in self.tags.values() for t in group]
        if len(allowed) != len(set(allowed)):
            raise ValueError("tags: a tag may belong to one group only")
        if self.tags:
            for s in self.sources:
                if bad := sorted(set(s.tags) - set(allowed)):
                    raise ValueError(f"source {s.id!r} has tags outside the vocabulary: {', '.join(bad)}")
        return self

    def source_tags(self, source_ids: Collection[str]) -> tuple[Tag, ...]:
        """Union of the tags of the sources an item was seen in."""
        return tuple(sorted({t for s in self.sources if s.id in source_ids for t in s.tags}))

    def tags_for(self, source_ids: Collection[str], summary_tags: Sequence[Tag] = ()) -> tuple[Tag, ...]:
        """Final tags (`VideoRecord.tags`): the summary's tags when the KB has a vocabulary and the
        summary returned any; otherwise the source tags. Source tags never mix into a tagged summary."""
        if self.tags and summary_tags:
            return tuple(sorted(set(summary_tags)))
        return self.source_tags(source_ids)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="MKB_", env_nested_delimiter="__", extra="forbid", frozen=True
    )
    toml_path: ClassVar[Path | None] = None  # the project file being loaded (set by load_settings)
    _root: Path = PrivateAttr(default_factory=Path.cwd)
    _project_file: Path | None = PrivateAttr(default=None)

    project: ProjectCfg = ProjectCfg()
    privacy: PrivacyCfg = PrivacyCfg()
    network: NetworkCfg = NetworkCfg()
    ratelimit: RateLimitCfg = Field(default_factory=RateLimitCfg)
    lanes: LanesCfg = LanesCfg()
    frames: FramesCfg = FramesCfg()
    llm: LlmCfg = Field(default_factory=LlmCfg)
    stt: SttCfg = Field(default_factory=SttCfg)
    kbs: dict[KbName, KBCfg] = {}

    @model_validator(mode="after")
    def _cross_checks(self) -> Self:
        if self.privacy.local_only:
            roles = ["vision", "wiki"] + (["summary"] if self.llm.summarize else [])
            bad = [r for r in roles if getattr(self.llm, r) == "openrouter"]
            if bad:
                raise PolicyError(f"privacy.local_only=true forbids hosted llm roles: {', '.join(bad)}")
        for name, kb in self.kbs.items():
            for src in kb.sources:
                if isinstance(src, OwnListSrc) and self.network.cookies_file is None:
                    raise ValueError(
                        f"kbs.{name} source {src.id!r} ({src.kind}) needs network.cookies_file "
                        "(cookies of the account that owns the list)"
                    )
            ids = [s.id for s in kb.sources]
            if len(ids) != len(set(ids)):
                raise ValueError(f"kbs.{name}: source ids must be unique")
        return self

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # Highest first: CLI/init, MKB_* env, then TOML layers (no .env: secrets only).
        return (
            init_settings,
            env_settings,
            _TomlSource(settings_cls, toml_file=_toml_files(cls.toml_path), deep_merge=True),
        )

    @property
    def root(self) -> Path:
        """The project directory: where mkb.toml is, or cwd when there is none. Relative defaults,
        `.env`, and the `.qmd/` index live here."""
        return self._root

    def layers(self) -> str:
        """The config files that exist and were loaded, for error messages."""
        found = [str(p) for p in _toml_files(self._project_file) if p.is_file()]
        return ", ".join(found) or "none (no mkb.toml in cwd or a parent; set --config or MKB_CONFIG)"

    def kb(self, name: str) -> KBCfg:
        try:
            return self.kbs[name]
        except KeyError:
            known = ", ".join(sorted(self.kbs)) or "none"
            raise ConfigError(
                f"unknown KB {name!r} (known: {known}); config loaded: {self.layers()}"
            ) from None

    def kb_dir(self, name: str) -> Path:
        self.kb(name)  # an unknown KB fails here, not later as an empty bundle
        return self.project.kbs_dir / name

    def config_sha(self) -> str:
        from mkb.core.fsutil import fingerprint

        return fingerprint(self.model_dump_json(exclude={"kbs"}))


class Secrets(BaseSettings):
    """Only from the process environment, `.env`, and a secrets dir. No TOML source: a key cannot
    be put in mkb.toml. Read only by registry.build()."""

    model_config = SettingsConfigDict(env_prefix="MKB_", env_file=".env", extra="ignore", frozen=True)
    openrouter_api_key: SecretStr | None = None

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (init_settings, env_settings, dotenv_settings, file_secret_settings)

    def values(self) -> tuple[str, ...]:
        return tuple(v.get_secret_value() for v in (self.openrouter_api_key,) if v is not None)


def user_config_path() -> Path:
    """`$XDG_CONFIG_HOME/mkb/mkb.toml`, or `~/.config/mkb/mkb.toml` when XDG_CONFIG_HOME is unset."""
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "mkb" / "mkb.toml"


def _toml_files(project_path: Path | None) -> list[Path]:
    """Lowest to highest: user file, project mkb.toml, sibling mkb.local.toml."""
    if project_path is None:
        return [user_config_path()]
    return [user_config_path(), project_path, project_path.with_name("mkb.local.toml")]


def _has_config(d: Path) -> bool:
    return (d / "mkb.toml").is_file() or (d / "mkb.local.toml").is_file()


def _project_file(given: Path, what: str) -> Path:
    """A project mkb.toml from `--config` / MKB_CONFIG: a config file, or the project directory."""
    path = given.expanduser().resolve()
    if path.is_dir() and _has_config(path):
        return path / "mkb.toml"
    if path.is_file():
        return path
    raise ConfigError(f"{what} is not a config file or a directory with mkb.toml / mkb.local.toml: {given}")


def find_project_config(start: Path | None = None) -> Path | None:
    """`$MKB_CONFIG` when set, else `mkb.toml` in the nearest directory (cwd or a parent) that has an
    mkb.toml or mkb.local.toml. The returned mkb.toml may be absent when only the local file exists."""
    if env := os.environ.get("MKB_CONFIG"):
        return _project_file(Path(env), "MKB_CONFIG")
    here = (start or Path.cwd()).resolve()
    return next((d / "mkb.toml" for d in (here, *here.parents) if _has_config(d)), None)


def _abs(value: str | Path, root: Path) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else (root / path).resolve()


def _resolve_paths(data: dict[str, Any], root: Path) -> dict[str, Any]:
    """Resolve relative path fields against the directory of the file that set them."""
    project = data.get("project")
    if isinstance(project, dict):
        for key in ("kbs_dir", "state_dir", "tmp_dir", "model_cache_dir"):
            if project.get(key):
                project[key] = str(_abs(project[key], root))
    network = data.get("network")
    if isinstance(network, dict) and network.get("cookies_file"):
        network["cookies_file"] = str(_abs(network["cookies_file"], root))
    for kb in (data.get("kbs") or {}).values():
        if not isinstance(kb, dict):
            continue
        for src in kb.get("sources") or []:
            if isinstance(src, dict) and src.get("path"):
                src["path"] = str(_abs(src["path"], root))
    return data


class _TomlSource(TomlConfigSettingsSource):
    """TomlConfigSettingsSource, with path fields resolved against the file that set them.

    Built-in loading has no hook for per-file roots, so this subclass is the one custom piece.
    Nested tables deep-merge (`deep_merge=True`); lists and scalars at the same key replace.
    """

    def _read_file(self, file_path: Path | Traversable) -> dict[str, Any]:
        root = file_path.parent if isinstance(file_path, Path) else Path.cwd()
        return _resolve_paths(super()._read_file(file_path), root)


def _expand(settings: Settings, project_file: Path | None) -> Settings:
    """Resolve remaining relative paths (defaults and env) against the project directory."""
    root = project_file.parent if project_file is not None else Path.cwd()
    proj = settings.project
    proj = proj.model_copy(
        update={
            key: _abs(getattr(proj, key), root)
            for key in ("kbs_dir", "state_dir", "tmp_dir", "model_cache_dir")
        }
    )
    net = settings.network
    if net.cookies_file is not None:
        net = net.model_copy(update={"cookies_file": _abs(net.cookies_file, root)})
    kbs: dict[str, KBCfg] = {}
    for name, kb in settings.kbs.items():
        srcs = tuple(
            s.model_copy(update={"path": _abs(s.path, root)})
            if isinstance(s, ExportSrc | LocalFilesSrc)
            else s
            for s in kb.sources
        )
        kbs[name] = kb.model_copy(update={"sources": srcs})
    out = settings.model_copy(update={"project": proj, "network": net, "kbs": kbs})
    out._root, out._project_file = root, project_file  # pyright: ignore[reportPrivateUsage]
    return out


def load_settings(path: Path | None = None, **overrides: Any) -> Settings:
    """Load layered config. `path` is the project mkb.toml; when omitted, see `find_project_config`."""
    path = _project_file(path, "--config") if path is not None else find_project_config()
    Settings.toml_path = path
    try:
        return _expand(Settings(**overrides), path)
    except PolicyError:
        raise
    except ValidationError as e:
        lines = []
        for err in e.errors():
            loc = ".".join(str(x) for x in err["loc"])
            ctx: Mapping[str, Any] = err.get("ctx") or {}
            inner = ctx.get("error")
            if isinstance(inner, PolicyError):
                raise inner from None
            lines.append(f"{loc or '<root>'}: {err['msg']}")
        label = path or user_config_path()
        raise ConfigError(f"invalid config ({label}):\n  " + "\n  ".join(lines)) from None


def load_secrets() -> Secrets:
    """MKB_* env, then `.env` in the project directory (beside the loaded mkb.toml, else cwd)."""
    root = Settings.toml_path.parent if Settings.toml_path is not None else Path.cwd()
    return Secrets(_env_file=root / ".env")  # pyright: ignore[reportCallIssue]
