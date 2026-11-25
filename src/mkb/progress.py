"""Logging setup with secret redaction (ADR-026): keys and cookie values never reach logs or the terminal."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable

from rich.logging import RichHandler

_PATTERNS = [
    re.compile(r"sk-or-v1-[A-Za-z0-9]{8,}"),
    re.compile(r"sk-(?:ant-)?[A-Za-z0-9_-]{20,}"),
    re.compile(
        r"(?i)(sessionid(?:_ss)?|sid_tt|msToken|tt_csrf_token|authorization|api[_-]?key)([=:]\s*)[^\s;,&\"']+"
    ),
]


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    for s in secrets:
        if len(s) >= 8:
            text = text.replace(s, "***")
    for p in _PATTERNS:
        text = p.sub(
            lambda m: f"{m.group(1)}{m.group(2)}***" if m.lastindex and m.lastindex >= 2 else "***", text
        )
    return text


class RedactFilter(logging.Filter):
    def __init__(self, secrets: Iterable[str] = ()) -> None:
        super().__init__()
        self.secrets = tuple(secrets)

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.getMessage(), self.secrets)
        record.args = None
        return True


def setup_logging(verbose: bool = False, secrets: Iterable[str] = ()) -> None:
    handler = RichHandler(show_path=False, markup=False, rich_tracebacks=False)
    handler.addFilter(RedactFilter(secrets))
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO, handlers=[handler], format="%(message)s", force=True
    )
    for noisy in ("httpx", "openai", "urllib3", "PIL", "scenedetect", "pyscenedetect", "filelock"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
