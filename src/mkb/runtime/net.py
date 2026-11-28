"""Network identity for downloaders, and one retry policy for every external call.

pacing.py spaces successful downloads. Tool options like yt-dlp `sleep_interval_requests`
space extractor HTTP after success. This module retries transient failures (429, 5xx,
timeouts, connection errors) with exponential backoff and full jitter, honoring Retry-After.
The backoff budget is cumulative wait time only; a long download does not eat the cap.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

from mkb.core.config import Settings
from mkb.core.errors import ItemError, NetworkError, RateLimited, classify

MAX_ATTEMPTS = 5
MAX_WAIT_S = 120.0  # cumulative backoff; call duration does not count
WAIT_MIN_S = 1.0
WAIT_MAX_S = 30.0  # cap for exponential backoff; Retry-After may use the remaining budget


def retry_after_seconds(exc: BaseException) -> float | None:
    """Retry-After from a RateLimited, or from an HTTP response on the exception chain."""
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, RateLimited) and cur.retry_after is not None:
            return cur.retry_after
        resp = getattr(cur, "response", None)
        headers = getattr(resp, "headers", None) if resp is not None else None
        if headers is not None:
            raw = headers.get("Retry-After") or headers.get("retry-after")
            parsed = _parse_retry_after(raw) if raw is not None else None
            if parsed is not None:
                return parsed
        cur = cur.__cause__ or cur.__context__
    return None


def _parse_retry_after(raw: object) -> float | None:
    text = str(raw).strip()
    if not text:
        return None
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError, OverflowError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - datetime.now(UTC)).total_seconds())


def is_transient(exc: BaseException) -> bool:
    """429 / timeouts / connection failures / 5xx (mapped to NetworkError). Not 403, 404, or 4xx."""
    err = exc if isinstance(exc, ItemError) else classify(exc)
    return isinstance(err, RateLimited | NetworkError)


def _backoff(attempt: int) -> float:
    """Full jitter: uniform in [0, min(WAIT_MAX, WAIT_MIN * 2^(attempt-1))]."""
    cap = min(WAIT_MAX_S, WAIT_MIN_S * (2 ** (attempt - 1)))
    return random.uniform(0.0, cap)


def retrying[**P, T](fn: Callable[P, T], *, sleep: Callable[[float], None] | None = None) -> Callable[P, T]:
    """Wrap an external call with the shared retry policy."""
    nap = sleep or time.sleep

    def wrapped(*args: P.args, **kwargs: P.kwargs) -> T:
        idle = 0.0
        attempt = 0
        while True:
            attempt += 1
            try:
                return fn(*args, **kwargs)
            except BaseException as e:
                if not is_transient(e) or attempt >= MAX_ATTEMPTS:
                    raise
                remaining = MAX_WAIT_S - idle
                after = retry_after_seconds(e)
                if after is not None:
                    if after > remaining:
                        raise
                    wait = after
                else:
                    if remaining <= 0:
                        raise
                    wait = min(_backoff(attempt), remaining)
                nap(wait)
                idle += wait

    return wrapped


def call[**P, T](fn: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """Run fn under the shared retry policy."""
    return retrying(fn)(*args, **kwargs)


def ytdlp_params(settings: Settings) -> dict[str, Any]:
    """yt-dlp options from mkb.toml. Tool-native request spacing; retries are owned by `retrying`."""
    net = settings.network
    params: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": False,
        "sleep_interval_requests": 1.0,
        "retries": 0,
        "extractor_retries": 0,
        "socket_timeout": 30,
        "check_formats": False,
    }
    if net.cookies_file is not None:
        params["cookiefile"] = str(net.cookies_file)
    if net.proxy:
        params["proxy"] = net.proxy
    if net.impersonate:
        from yt_dlp.networking.impersonate import ImpersonateTarget  # pyright: ignore[reportMissingTypeStubs]

        params["impersonate"] = ImpersonateTarget.from_str(net.impersonate)
    return params


def gallerydl_args(settings: Settings) -> list[str]:
    """gallery-dl CLI flags. `sleep-request` is pacing; 429 retries are owned by `retrying`."""
    net = settings.network
    args = ["-o", "sleep-request=2.0-4.0", "-o", "retries=0"]
    if net.cookies_file is not None:
        args += ["--cookies", str(net.cookies_file)]
    if net.proxy:
        args += ["--proxy", net.proxy]
    return args
