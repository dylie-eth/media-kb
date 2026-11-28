"""Import rules (ARCHITECTURE §5) as a test: the layering stays true without anyone remembering it."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).parent.parent / "src" / "mkb"

# module prefix -> mkb modules it must never import
_ABOVE_RUNTIME = (
    "mkb.state",
    "mkb.pipeline",
    "mkb.acquire",
    "mkb.extract",
    "mkb.kb",
    "mkb.llm",
    "mkb.search",
)
FORBIDDEN: dict[str, tuple[str, ...]] = {
    "mkb.core": ("mkb.runtime", "mkb.cli", "mkb.mcp", *_ABOVE_RUNTIME),
    "mkb.runtime": ("mkb.cli", "mkb.mcp", *_ABOVE_RUNTIME),
    "mkb.core.types": ("mkb",),
    "mkb.core.errors": ("mkb.core.models", "mkb.core.config", "mkb.state", "mkb.pipeline"),
    "mkb.core.models": (
        "mkb.core.config",
        "mkb.state",
        "mkb.pipeline",
        "mkb.cli",
        "mkb.kb",
        "mkb.extract",
    ),
    "mkb.kb": (
        "mkb.pipeline",
        "mkb.cli",
        "mkb.state",
        "mkb.acquire",
        "mkb.llm.client",
        "mkb.extract.stt",
        "mkb.extract.vad",
    ),
    "mkb.extract": (
        "mkb.pipeline",
        "mkb.cli",
        "mkb.state",
        "mkb.acquire",
        "mkb.kb.write",
    ),
    "mkb.acquire": ("mkb.pipeline", "mkb.cli", "mkb.state", "mkb.extract", "mkb.kb", "mkb.llm"),
    "mkb.llm": ("mkb.pipeline", "mkb.cli", "mkb.state", "mkb.acquire", "mkb.kb"),
    "mkb.search": (
        "mkb.pipeline",
        "mkb.cli",
        "mkb.state",
        "mkb.acquire",
        "mkb.extract",
    ),
    "mkb.state": (
        "mkb.pipeline",
        "mkb.cli",
        "mkb.kb",
        "mkb.extract",
        "mkb.acquire",
    ),
}
ONLY_HERE = {
    "ThreadPoolExecutor": {"mkb.runtime.lanes"},
    "sqlite3": {"mkb.state.store", "mkb.search.catalog"},
    "subprocess": {"mkb.runtime.proc"},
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
    from mkb.pipeline.registry import PROVIDERS

    kinds = {k for k, _ in PROVIDERS}
    for kind in kinds - {"collector", "downloader"}:
        assert (kind, "default") in PROVIDERS, kind


def test_no_package_file_is_gitignored() -> None:
    """hatchling leaves gitignored files out of the wheel, so an ignored module would break `uv tool install`."""
    import subprocess

    files = [str(p) for p in SRC.rglob("*") if p.is_file() and "__pycache__" not in p.parts]
    r = subprocess.run(["git", "check-ignore", *files], cwd=SRC, capture_output=True, text=True, check=False)
    if r.returncode == 128:
        pytest.skip("not a git checkout")
    assert not r.stdout.strip(), f"gitignored package files: {r.stdout}"
