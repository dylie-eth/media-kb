"""mkb.toml + optional gitignored mkb.local.toml + MKB_* env. Secrets live only in `Secrets`
(env + .env), so Settings stays secret-free and printable (`mkb config show`)."""

from __future__ import annotations

import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, ClassVar, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, model_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

from mkb.errors import ConfigError, PolicyError
from mkb.models import ExportSrc, LocalFilesSrc, OwnListSrc, SourceSpec
from mkb.types import KbName, LlmRole, LlmTarget, SttBackend, VisionTarget, WikiTarget


class Section(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ProjectCfg(Section):
    kbs_dir: Path = Path("kbs")
    state_dir: Path = Path("state")
    tmp_dir: Path = Path("tmp")
    model_cache_dir: Path = Path("model-cache")  # not .cache: survives box replacement
    min_free_disk_gb: float = 5.0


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


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        toml_file="mkb.toml", env_prefix="MKB_", env_nested_delimiter="__", extra="forbid", frozen=True
    )
    toml_path: ClassVar[Path] = Path("mkb.toml")

    project: ProjectCfg = ProjectCfg()
    privacy: PrivacyCfg = PrivacyCfg()
    network: NetworkCfg = NetworkCfg()
    ratelimit: RateLimitCfg = Field(default_factory=RateLimitCfg)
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
        # precedence: CLI/init > MKB_* env > mkb.local.toml > mkb.toml. No .env here: secrets only.
        sources: list[PydanticBaseSettingsSource] = [init_settings, env_settings]
        local = cls.toml_path.with_name("mkb.local.toml")
        if local.is_file():
            sources.append(TomlConfigSettingsSource(settings_cls, toml_file=local))
        sources.append(TomlConfigSettingsSource(settings_cls, toml_file=cls.toml_path))
        return tuple(sources)

    def kb(self, name: str) -> KBCfg:
        try:
            return self.kbs[name]
        except KeyError:
            known = ", ".join(sorted(self.kbs)) or "none"
            raise ConfigError(f"unknown KB {name!r} (known: {known}); add [kbs.{name}] to mkb.toml") from None

    def kb_dir(self, name: str) -> Path:
        return self.project.kbs_dir / name

    def config_sha(self) -> str:
        from mkb.fsutil import fingerprint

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


def _expand(settings: Settings) -> Settings:
    """Expand ~ in user paths once, at the boundary."""
    net = settings.network
    if net.cookies_file is not None:
        net = net.model_copy(update={"cookies_file": net.cookies_file.expanduser()})
    kbs: dict[str, KBCfg] = {}
    for name, kb in settings.kbs.items():
        srcs = tuple(
            s.model_copy(update={"path": s.path.expanduser()})
            if isinstance(s, ExportSrc | LocalFilesSrc)
            else s
            for s in kb.sources
        )
        kbs[name] = kb.model_copy(update={"sources": srcs})
    return settings.model_copy(update={"network": net, "kbs": kbs})


def load_settings(path: Path = Path("mkb.toml"), **overrides: Any) -> Settings:
    """Parse mkb.toml, optional mkb.local.toml, and env. Validation problems become one ConfigError."""
    if not path.exists() and path != Path("mkb.toml"):
        raise ConfigError(f"config file not found: {path}")
    Settings.toml_path = path
    try:
        return _expand(Settings(**overrides))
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
        raise ConfigError(f"invalid config ({path}):\n  " + "\n  ".join(lines)) from None


def load_secrets() -> Secrets:
    return Secrets()
