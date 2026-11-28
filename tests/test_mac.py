"""Opt-in on the Mac (`uv run pytest -m mac`): the real MLX stages on the generated clips."""

from __future__ import annotations

from pathlib import Path

import pytest

from mkb.core.config import Settings, load_secrets
from mkb.kb.manifest import read_records
from mkb.kb.validate import validate_bundle
from mkb.pipeline.run import RunOptions, run_kb

pytestmark = pytest.mark.mac


def test_real_stt_and_local_vision_build_a_valid_kb(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Phase 0 smoke: real Parakeet STT + Qwen3-VL via mlx_vlm.server, all roles local (no key needed)."""
    monkeypatch.setenv("MKB_LLM__SUMMARY", "local")
    monkeypatch.setenv("MKB_LLM__WIKI", "local")
    from mkb.core.config import load_settings

    s: Settings = load_settings(Path("mkb.example.toml"))
    report = run_kb("demo", s, load_secrets(), RunOptions(index=False))
    assert report.counts.get("done") == 3, report
    kb = project / "kbs" / "demo"
    assert validate_bundle(kb) == []
    speech = next(r for r in read_records(kb) if r.attribution.video_id.endswith("1"))
    text = " ".join(seg.text for seg in speech.transcript.kept).lower()
    assert "creatine" in text and "five grams" in text.replace("5 grams", "five grams")
    assert speech.observations is not None and any(
        "5G" in " ".join(o.on_screen_text).upper() for o in speech.observations.frames
    )
