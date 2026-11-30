"""Atomic, deterministic file I/O, hashing, and the per-video temp workspace."""

from __future__ import annotations

import hashlib
import os
import shutil
from collections.abc import Iterable, Iterator
from pathlib import Path
from types import TracebackType
from typing import Self

import yaml


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fingerprint(*parts: object) -> str:
    """Stable 8-hex fingerprint of the given parts (stage, tool version, model, prompt sha, upstream)."""
    return sha256_bytes("\x1f".join(str(p) for p in parts).encode())[:8]


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


def write_if_changed(path: Path, data: bytes) -> bool:
    if path.exists() and path.read_bytes() == data:
        return False
    atomic_write(path, data)
    return True


class _Dumper(yaml.SafeDumper):
    pass


def _str_repr(dumper: yaml.SafeDumper, value: str) -> yaml.ScalarNode:
    style = "|" if "\n" in value else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


_Dumper.add_representer(str, _str_repr)
_Dumper.add_representer(tuple, lambda d, v: d.represent_list(list(v)))


def dump_yaml(data: object) -> str:
    """One YAML style everywhere: key order kept, unicode kept, no line wrapping (probe 7)."""
    return yaml.dump(data, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=10**9)


def split_frontmatter(text: str) -> tuple[dict[str, object], str]:
    """Return (frontmatter, body). A file without frontmatter returns ({}, text)."""
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---\n", 4)
    if end < 0:
        return {}, text
    loaded = yaml.safe_load(text[4:end]) or {}
    if not isinstance(loaded, dict):
        return {}, text
    return {str(k): v for k, v in loaded.items()}, text[end + 5 :]


SCRATCH = "mkb"  # reserved under project.tmp_dir; recover wipes only this tree


# Characters str.splitlines() treats as line breaks that JSON leaves raw inside strings. Escaped on
# write so every JSONL consumer (ours, jq, editors, JavaScript) sees one document per line.
_JSONL_ESCAPE = str.maketrans({"\u2028": "\\u2028", "\u2029": "\\u2029", "\x85": "\\u0085"})


def jsonl_dumps(docs: Iterable[str]) -> bytes:
    """JSONL bytes from JSON documents: one per line, `\n` only, U+2028/U+2029/U+0085 escaped."""
    lines = [d.translate(_JSONL_ESCAPE) for d in docs]
    return ("\n".join(lines) + ("\n" if lines else "")).encode()


def jsonl_lines(text: str) -> Iterator[tuple[int, str]]:
    """(line number, line) for each non-blank JSONL line. Splits on `\n` only, never on the Unicode
    line breaks that `str.splitlines()` also honors (they can sit raw inside JSON strings)."""
    for i, line in enumerate(text.split("\n"), 1):
        if line.strip():
            yield i, line


def scratch_root(tmp_dir: Path) -> Path:
    """mkb run scratch: tmp/mkb/. Runner files in tmp/ stay put."""
    return tmp_dir / SCRATCH


class Workspace:
    """One temp dir per video: tmp/mkb/<run_id>/<platform>_<video_id>/. Removed on exit, always."""

    def __init__(self, path: Path) -> None:
        self.path = path

    @classmethod
    def create(cls, tmp_root: Path, run_id: str, key: str) -> Self:
        return cls(scratch_root(tmp_root) / run_id / key.replace(":", "_"))

    def file(self, name: str) -> Path:
        p = (self.path / name).resolve()
        if not p.is_relative_to(self.path.resolve()):
            raise ValueError(f"workspace file escapes its dir: {name}")
        return p

    def __enter__(self) -> Self:
        self.path.mkdir(parents=True, exist_ok=True)
        return self

    def __exit__(
        self, et: type[BaseException] | None, ev: BaseException | None, tb: TracebackType | None
    ) -> None:
        shutil.rmtree(self.path, ignore_errors=True)
        parent = self.path.parent
        if parent.exists() and not any(parent.iterdir()):
            parent.rmdir()
