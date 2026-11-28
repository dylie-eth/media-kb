"""Prompt templates. Their sha is part of the observe/summary fingerprints."""

from __future__ import annotations

from functools import cache
from importlib.resources import files

import jinja2

from mkb.core.fsutil import sha256_bytes

OBSERVE_VERSION = "observe-v1"
SUMMARY_VERSION = "summary-v1"
WIKI_VERSION = "wiki-v1"


@cache
def env() -> jinja2.Environment:
    return jinja2.Environment(
        loader=jinja2.PackageLoader("mkb.extract", "prompts"),
        undefined=jinja2.StrictUndefined,
        autoescape=False,
        keep_trailing_newline=True,
    )


def prompt_sha(*names: str) -> str:
    root = files("mkb.extract") / "prompts"
    return sha256_bytes(b"".join((root / n).read_bytes() for n in names))[:8]
