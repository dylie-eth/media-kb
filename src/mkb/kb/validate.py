"""OKF basics, qmd metadata, links, citations, media only under media/, model round-trips."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from mkb.core.fsutil import jsonl_lines, split_frontmatter
from mkb.core.models import ManifestRow, VideoRecord
from mkb.core.paths import MANIFEST, MEDIA_SUFFIXES, MediaStore

_LINK = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)\)")
_FOOTREF = re.compile(r"\[\^([A-Za-z0-9_-]+)\](?!:)")
_FOOTDEF = re.compile(r"^\[\^([A-Za-z0-9_-]+)\]:", re.MULTILINE)
_OKF_TYPES = frozenset({"Video", "Creator", "Topic", "Entity", "Synthesis", "Index"})


@dataclass(frozen=True, slots=True)
class Problem:
    path: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}: {self.message}"


def _qmd_problems(meta: Any) -> list[str]:
    if not isinstance(meta, dict):
        return ["qmd.metadata must be a mapping"]
    out: list[str] = []
    for k, v in meta.items():  # pyright: ignore[reportUnknownVariableType]
        if v is None or (isinstance(v, str | list) and len(v) == 0):  # pyright: ignore[reportUnknownArgumentType]
            out.append(f"qmd.metadata.{k} is empty (qmd drops such notes from filtered search)")
        elif isinstance(v, dict):
            out.append(f"qmd.metadata.{k} is nested")
        elif isinstance(v, list) and len({type(x) for x in v}) > 1:  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
            out.append(f"qmd.metadata.{k} mixes types")
    return out


def validate_bundle(kb_dir: Path, *, only: set[Path] | None = None) -> list[Problem]:
    probs: list[Problem] = []

    def rel(p: Path) -> str:
        return str(p.relative_to(kb_dir))

    root = kb_dir / "index.md"
    if not root.exists():
        probs.append(Problem("index.md", "missing bundle root index"))
    else:
        fm, _ = split_frontmatter(root.read_text())
        if "okf_version" not in fm:
            probs.append(Problem("index.md", "root index.md must declare okf_version"))
    kept = MediaStore(kb_dir)
    for p in sorted(kb_dir.rglob("*")):
        if p.is_file() and p.suffix.lower() in MEDIA_SUFFIXES and not kept.held(p):
            probs.append(Problem(rel(p), "media file outside media/"))
    for p in sorted(kb_dir.rglob("*.md")):
        if only is not None and p.resolve() not in only:
            continue
        text = p.read_text()
        r = rel(p)
        if "[[" in text and "]]" in text:
            probs.append(Problem(r, "wikilink found; use relative markdown links (OKF §6.1)"))
        for target in _LINK.findall(text):
            if re.match(r"^[a-z]+:", target) or target.startswith("#"):
                continue
            dest = (p.parent / target.split("#")[0]).resolve()
            if not dest.exists():
                probs.append(Problem(r, f"broken link: {target}"))
        if p.name in ("index.md", "log.md") and p != root:
            continue
        fm, body = split_frontmatter(text)
        if p == root:
            continue
        if "type" not in fm:
            probs.append(Problem(r, "frontmatter is missing `type`"))
        elif fm["type"] not in _OKF_TYPES:
            probs.append(Problem(r, f"unknown type {fm['type']!r}"))
        qmd = fm.get("qmd")
        if isinstance(qmd, dict) and "metadata" in qmd:
            probs += [Problem(r, m) for m in _qmd_problems(qmd["metadata"])]  # pyright: ignore[reportUnknownArgumentType]
        sources: list[Any] = list(fm.get("sources") or [])  # pyright: ignore[reportArgumentType]
        ids = {s.get("id"): s for s in sources if isinstance(s, dict)}  # pyright: ignore[reportUnknownVariableType]
        for label in sorted(set(_FOOTREF.findall(body)) | set(_FOOTDEF.findall(body))):
            src = ids.get(label)
            if src is None:
                probs.append(Problem(r, f"citation [^{label}] does not match any sources[].id"))
                continue
            res = str(src.get("resource", ""))
            if not res.startswith("http") and not (p.parent / res).resolve().exists():
                probs.append(Problem(r, f"citation [^{label}] resolves to a missing note: {res}"))
        if fm.get("type") == "Synthesis" and not (fm.get("title") and sources):
            probs.append(Problem(r, "a synthesis needs a title and at least one source"))
        if fm.get("type") == "Video":
            side = p.with_suffix(".json")
            if not side.exists():
                probs.append(Problem(r, "video note has no sidecar"))
            else:
                try:
                    rec = VideoRecord.model_validate_json(side.read_text())
                    if rec.note_relpath() != r:
                        probs.append(Problem(r, f"sidecar says the note lives at {rec.note_relpath()}"))
                except ValidationError as e:
                    probs.append(Problem(rel(side), f"sidecar does not parse: {e.error_count()} errors"))
    man = kb_dir / MANIFEST
    if man.exists():
        for i, line in jsonl_lines(man.read_text()):
            try:
                ManifestRow.model_validate_json(line)
            except ValidationError:
                probs.append(Problem(f"manifest.jsonl:{i}", "row does not parse as ManifestRow"))
    return probs
