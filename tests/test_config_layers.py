"""Layered config: user file < cwd mkb.toml < mkb.local.toml < env, with deep-merged [kbs]."""

from __future__ import annotations

from pathlib import Path

import pytest

from mkb.core.config import load_settings, user_config_path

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
