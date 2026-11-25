"""Import rules (ARCHITECTURE §5) as a test: the layering stays true without anyone remembering it."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).parent.parent / "src" / "mkb"

# module prefix -> mkb modules it must never import
FORBIDDEN: dict[str, tuple[str, ...]] = {
    "mkb.types": ("mkb",),
    "mkb.errors": ("mkb.models", "mkb.config", "mkb.state", "mkb.pipeline"),
    "mkb.models": ("mkb.config", "mkb.state", "mkb.pipeline", "mkb.cli", "mkb.kb", "mkb.extract"),
    "mkb.kb": (
        "mkb.pipeline",
        "mkb.cli",
        "mkb.state",
        "mkb.collectors",
        "mkb.download",
        "mkb.llm.client",
        "mkb.extract.stt",
        "mkb.extract.vad",
    ),
    "mkb.extract": ("mkb.pipeline", "mkb.cli", "mkb.state", "mkb.collectors", "mkb.download", "mkb.kb.write"),
    "mkb.collectors": ("mkb.pipeline", "mkb.cli", "mkb.state", "mkb.extract", "mkb.kb", "mkb.llm"),
    "mkb.download": ("mkb.pipeline", "mkb.cli", "mkb.state", "mkb.extract", "mkb.kb", "mkb.llm"),
    "mkb.llm": ("mkb.pipeline", "mkb.cli", "mkb.state", "mkb.collectors", "mkb.download", "mkb.kb"),
    "mkb.search": ("mkb.pipeline", "mkb.cli", "mkb.state", "mkb.collectors", "mkb.download", "mkb.extract"),
    "mkb.state": ("mkb.pipeline", "mkb.cli", "mkb.kb", "mkb.extract", "mkb.collectors", "mkb.download"),
}
ONLY_HERE = {
    "ThreadPoolExecutor": {"mkb.lanes"},
    "sqlite3": {"mkb.state", "mkb.search.catalog"},
    "subprocess": {"mkb.proc"},
}


def _modules() -> list[tuple[str, ast.Module]]:
    out = []
    for p in sorted(SRC.rglob("*.py")):
        rel = p.relative_to(SRC.parent).with_suffix("")
        name = ".".join(rel.parts).removesuffix(".__init__")
        out.append((name, ast.parse(p.read_text())))
    return out


def _imports(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names |= {f"{node.module}.{a.name}" for a in node.names}
    return names


MODULES = _modules()


@pytest.mark.parametrize(("name", "tree"), MODULES, ids=[m for m, _ in MODULES])
def test_module_respects_layering(name: str, tree: ast.Module) -> None:
    imported = _imports(tree)
    for prefix, banned in FORBIDDEN.items():
        if name == prefix or name.startswith(prefix + "."):
            bad = sorted(i for i in imported for b in banned if i == b or i.startswith(b + "."))
            assert not bad, f"{name} imports {bad}"


@pytest.mark.parametrize(("thing", "owners"), sorted(ONLY_HERE.items()))
def test_single_owner_of_dangerous_capabilities(thing: str, owners: set[str]) -> None:
    users = {name for name, tree in MODULES if any(thing in i.split(".") for i in _imports(tree))}
    assert users <= owners, f"{thing} used outside {owners}: {users - owners}"


def test_one_default_provider_per_kind() -> None:
    from mkb.registry import PROVIDERS

    kinds = {k for k, _ in PROVIDERS}
    for kind in kinds - {"collector", "downloader"}:
        assert (kind, "default") in PROVIDERS, kind
