"""Exception hierarchy and the error-class policy table."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import ClassVar, Final

from mkb.core.types import Gap


class ErrorClass(StrEnum):
    RATE_LIMITED = "rate_limited"
    BLOCKED = "blocked"
    UNAVAILABLE = "unavailable"
    NETWORK = "network"
    EXTRACTOR = "extractor"
    MODEL = "model"
    VALIDATION = "validation"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class ErrorPolicy:
    retry_in_stage: bool  # retried by mkb.runtime.net during the external call
    item_retry: bool  # the item goes to `retry` with backoff (else terminal)
    trips_breaker: bool
    gone: bool  # terminal status is GONE (else DEAD when not retryable)
    gap: Gap | None = None  # an extraction failure can end as a gap


POLICY: Final[Mapping[ErrorClass, ErrorPolicy]] = {
    ErrorClass.RATE_LIMITED: ErrorPolicy(True, True, True, False),  # in-stage: backoff + Retry-After
    ErrorClass.BLOCKED: ErrorPolicy(False, True, True, False),
    ErrorClass.UNAVAILABLE: ErrorPolicy(False, False, False, True),
    ErrorClass.NETWORK: ErrorPolicy(True, True, False, False),
    ErrorClass.EXTRACTOR: ErrorPolicy(False, True, False, False),
    ErrorClass.MODEL: ErrorPolicy(False, True, False, False),  # 4xx / local model failures are not transient
    ErrorClass.VALIDATION: ErrorPolicy(False, False, False, False, gap=Gap.VISUAL),
    ErrorClass.UNKNOWN: ErrorPolicy(False, True, False, False),
}


class MkbError(Exception):
    """Base of every mkb error."""


class ConfigError(MkbError):
    """Fatal at load; names the TOML key."""


class PolicyError(ConfigError):
    """A hosted role was requested while privacy.local_only is true."""


class ProviderUnavailable(MkbError):
    """Missing extra, binary, model, or key; fatal for the run."""


class RunActive(MkbError):
    """Another mkb run holds state/mkb.run.lock."""


class LockTimeout(MkbError):
    """state/mkb.lock stayed held for longer than project.lock_timeout_s."""


class BreakerOpen(MkbError):
    """Too many rate-limited/blocked outcomes in a row; exit code 3."""


class BudgetExceeded(MkbError):
    """llm.max_usd_per_run reached; exit code 4."""


class IllegalTransition(MkbError):
    """A status change not in TRANSITIONS; a bug."""


class ItemError(MkbError):
    """Per-video failure; never stops the run by itself."""

    error_class: ClassVar[ErrorClass] = ErrorClass.UNKNOWN

    def __init__(self, message: str, *, key: str | None = None) -> None:
        super().__init__(message)
        self.key = key


class RateLimited(ItemError):
    error_class = ErrorClass.RATE_LIMITED

    def __init__(self, message: str, *, key: str | None = None, retry_after: float | None = None) -> None:
        super().__init__(message, key=key)
        self.retry_after = retry_after


class Blocked(ItemError):
    error_class = ErrorClass.BLOCKED


class Unavailable(ItemError):
    error_class = ErrorClass.UNAVAILABLE


class NetworkError(ItemError):
    error_class = ErrorClass.NETWORK


class ExtractorBroken(ItemError):
    error_class = ErrorClass.EXTRACTOR


class ModelError(ItemError):
    error_class = ErrorClass.MODEL


class ValidationFailed(ItemError):
    error_class = ErrorClass.VALIDATION


class UnknownItemError(ItemError):
    error_class = ErrorClass.UNKNOWN


# Ordered: first match wins. Adding a pattern is one row plus one test.
_PATTERNS: Final[tuple[tuple[re.Pattern[str], type[ItemError]], ...]] = tuple(
    (re.compile(p, re.IGNORECASE), cls)
    for p, cls in (
        (r"\b429\b|too many requests|rate.?limit", RateLimited),
        (r"\b403\b|forbidden|captcha|verify you are human|log ?in (is )?required|login", Blocked),
        (r"unable to extract.*(json|data)|empty (json|response)", Blocked),
        (
            r"video (is )?unavailable|not available|private|has been removed|deleted|\b404\b|status ?10204",
            Unavailable,
        ),
        (r"timed? ?out|connection (reset|refused|aborted)|temporary failure|network|ssl", NetworkError),
        (r"unsupported url|no video formats|extractor|unable to download webpage", ExtractorBroken),
        (r"out of memory|\boom\b|decode|metal", ModelError),
    )
)


def classify(exc: BaseException) -> ItemError:
    """Map any exception to an ItemError subclass through one ordered pattern table."""
    if isinstance(exc, ItemError):
        return exc
    text = f"{type(exc).__name__}: {exc}"
    for pattern, cls in _PATTERNS:
        if pattern.search(text):
            return cls(str(exc))
    return UnknownItemError(text)
