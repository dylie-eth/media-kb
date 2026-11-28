"""Opt-in network checks (`uv run pytest -m live`). Run from a home connection only, rarely."""

from __future__ import annotations

import os

import pytest

from mkb.acquire.ytdlp import YtDlpCollector
from mkb.core.config import Settings, load_secrets
from mkb.core.models import ProfileSrc

pytestmark = pytest.mark.live


def test_ytdlp_lists_a_public_profile() -> None:
    url = os.environ.get("MKB_LIVE_PROFILE", "https://www.tiktok.com/@tiktok")
    src = ProfileSrc(id="live", kind="profile", urls=(url,), limit=3)  # type: ignore[arg-type]
    page = YtDlpCollector(Settings.model_validate({}), load_secrets()).discover("live", src, None)
    assert page.items and all(d.key.startswith("tiktok:") for d in page.items)
