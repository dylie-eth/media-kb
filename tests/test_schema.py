"""Committed JSON Schemas must match the models (regenerate with `mkb schema export`)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mkb.cli import SCHEMAS

ROOT = Path(__file__).parent.parent / "schemas"


@pytest.mark.parametrize("name", sorted(SCHEMAS))
def test_schema_has_not_drifted(name: str) -> None:
    committed = json.loads((ROOT / f"{name}.schema.json").read_text())
    assert committed == json.loads(json.dumps(SCHEMAS[name].model_json_schema())), (
        f"schemas/{name}.schema.json is stale: run `uv run mkb schema export`"
    )
