"""Layered config: user file < project mkb.toml < mkb.local.toml < env, with deep-merged [kbs].
The project file is found from any subdirectory, or set with MKB_CONFIG."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from mkb.core.config import load_settings, user_config_path
from mkb.core.errors import ConfigError

KB_A = """
[kbs.alpha]
title = "Alpha"
sources = [{ id = "col", kind = "collection", url = "https://www.tiktok.com/@a/collection/x-1" }]
"""

KB_B = """
[kbs.beta]
title = "Beta"
sources = [{ id = "col", kind = "collection", url = "https://www.tiktok.com/@b/collection/y-2" }]
"""


def _write(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    return path


def test_user_project_local_and_env_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    _write(
        user_config_path(),
        '[llm]\nvision = "openrouter"\nsummary = "local"\nwiki = "local"\n' + KB_A,
    )
    project = _write(
        tmp_path / "proj" / "mkb.toml",
        '[llm]\nsummary = "openrouter"\n' + KB_B,
    )
    _write(tmp_path / "proj" / "mkb.local.toml", '[llm]\nwiki = "external"\n')
    monkeypatch.chdir(tmp_path / "proj")

    s = load_settings(project)
    assert s.llm.vision == "openrouter"  # user
    assert s.llm.summary == "openrouter"  # project overrides user
    assert s.llm.wiki == "external"  # local overrides project
    assert set(s.kbs) == {"alpha", "beta"}  # kbs tables merge

    monkeypatch.setenv("MKB_LLM__WIKI", "local")
    s = load_settings(project)
    assert s.llm.wiki == "local"  # env wins


def test_relative_kbs_dir_resolves_against_the_file_that_set_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    _write(user_config_path(), '[project]\nkbs_dir = "from-user"\n')
    project = _write(tmp_path / "proj" / "mkb.toml", KB_A)
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.chdir(tmp_path / "elsewhere")
    s = load_settings(project)
    assert s.project.kbs_dir == (tmp_path / "xdg" / "mkb" / "from-user").resolve()
    assert s.kb_dir("alpha") == s.project.kbs_dir / "alpha"


def test_project_kbs_dir_overrides_user_and_anchors_to_project_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    _write(user_config_path(), '[project]\nkbs_dir = "from-user"\n')
    project = _write(tmp_path / "proj" / "mkb.toml", '[project]\nkbs_dir = "data"\n' + KB_A)
    monkeypatch.chdir(tmp_path)
    s = load_settings(project)
    assert s.project.kbs_dir == (tmp_path / "proj" / "data").resolve()


def test_missing_project_file_uses_user_and_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    _write(user_config_path(), '[llm]\nvision = "external"\n' + KB_A)
    (tmp_path / "empty").mkdir()
    monkeypatch.chdir(tmp_path / "empty")
    s = load_settings()
    assert s.llm.vision == "external"
    assert "alpha" in s.kbs
    assert s.project.state_dir == (tmp_path / "empty" / "state").resolve()


def test_same_kb_name_higher_layer_replaces_that_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    _write(
        user_config_path(),
        '[kbs.alpha]\ntitle = "From user"\n'
        'sources = [{ id = "from-user", kind = "collection", url = "https://www.tiktok.com/@u/collection/x-1" }]\n',
    )
    project = _write(
        tmp_path / "mkb.toml",
        '[kbs.alpha]\ntitle = "From project"\n'
        'sources = [{ id = "from-project", kind = "collection", url = "https://www.tiktok.com/@p/collection/y-2" }]\n',
    )
    monkeypatch.chdir(tmp_path)
    s = load_settings(project)
    assert s.kbs["alpha"].title == "From project"
    assert s.kbs["alpha"].sources[0].id == "from-project"


def test_project_config_is_found_from_a_subdirectory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("MKB_CONFIG", raising=False)
    proj = tmp_path / "proj"
    _write(proj / "mkb.toml", KB_A)
    _write(proj / "mkb.local.toml", KB_B)
    (proj / "tmp" / "worker").mkdir(parents=True)
    monkeypatch.chdir(proj / "tmp" / "worker")
    s = load_settings()
    assert set(s.kbs) == {"alpha", "beta"}
    assert s.root == proj.resolve()
    assert s.project.state_dir == proj.resolve() / "state"  # defaults anchor to the project, not cwd
    assert s.kb_dir("alpha") == proj.resolve() / "kbs" / "alpha"


def test_mkb_config_env_points_at_the_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    project = _write(tmp_path / "proj" / "mkb.toml", KB_A)
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.chdir(tmp_path / "elsewhere")
    monkeypatch.setenv("MKB_CONFIG", str(project))
    assert set(load_settings().kbs) == {"alpha"}
    monkeypatch.setenv("MKB_CONFIG", str(tmp_path / "missing.toml"))
    with pytest.raises(ConfigError, match="MKB_CONFIG"):
        load_settings()


def test_unknown_kb_says_which_config_was_loaded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("MKB_CONFIG", raising=False)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ConfigError, match=r"config loaded: none .*MKB_CONFIG"):
        load_settings().kb_dir("food")  # before: an empty bundle, then "no wiki topic"


def test_a_project_with_only_mkb_local_toml_is_found(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("MKB_CONFIG", raising=False)
    proj = tmp_path / "proj"
    _write(proj / "mkb.local.toml", KB_B)
    (proj / "docs").mkdir()
    monkeypatch.chdir(proj / "docs")
    assert set(load_settings().kbs) == {"beta"}
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MKB_CONFIG", str(proj))  # a directory works too
    assert set(load_settings().kbs) == {"beta"}
    assert load_settings().root == proj.resolve()


def _source_with(bounds: str) -> str:
    return (
        '[kbs.alpha]\ntitle = "Alpha"\n\n  [[kbs.alpha.sources]]\n  id = "col"\n  kind = "collection"\n'
        '  url = "https://www.tiktok.com/@a/collection/x-1"\n' + bounds
    )


@pytest.mark.parametrize(
    ("bounds", "after", "before"),
    [
        ("  after = 2026-01-01\n", date(2026, 1, 1), None),
        ('  after = "2026-01-01"\n', date(2026, 1, 1), None),
        ("  before = 2026-01-01\n", None, date(2026, 1, 1)),
        ('  before = "2026-01-01"\n', None, date(2026, 1, 1)),
        ('  after = 2025-06-01\n  before = "2026-01-01"\n', date(2025, 6, 1), date(2026, 1, 1)),
    ],
)
def test_source_date_bounds_parse_quoted_and_unquoted(
    tmp_path: Path, bounds: str, after: date | None, before: date | None
) -> None:
    src = load_settings(_write(tmp_path / "mkb.toml", _source_with(bounds))).kbs["alpha"].sources[0]
    assert (src.after, src.before) == (after, before)


@pytest.mark.parametrize(
    "bounds",
    ["  after = 2026-01-01\n  before = 2026-01-01\n", "  after = 2026-02-01\n  before = 2026-01-01\n"],
)
def test_source_date_bounds_must_leave_a_range(tmp_path: Path, bounds: str) -> None:
    with pytest.raises(ConfigError, match="after must be earlier than before"):
        load_settings(_write(tmp_path / "mkb.toml", _source_with(bounds)))
