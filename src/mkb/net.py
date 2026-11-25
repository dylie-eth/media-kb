"""Network identity shared by the downloader adapters: cookies, proxy, impersonation, polite pacing."""

from __future__ import annotations

from typing import Any

from mkb.config import Settings


def ytdlp_params(settings: Settings) -> dict[str, Any]:
    """yt-dlp options derived from mkb.toml (tool-native pacing is the first line of rate limiting)."""
    net = settings.network
    params: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": False,
        "sleep_interval_requests": 1.0,
        "retries": 10,
        "extractor_retries": 3,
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
    net = settings.network
    args = ["-o", "sleep-request=2.0-4.0", "-o", "sleep-429=60", "-o", "retries=4"]
    if net.cookies_file is not None:
        args += ["--cookies", str(net.cookies_file)]
    if net.proxy:
        args += ["--proxy", net.proxy]
    return args
