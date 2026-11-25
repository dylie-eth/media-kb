"""qmd CLI adapter (ADR-007): one collection per KB in a project-local .qmd/ index (git-ignored)."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, ClassVar

from mkb.config import Secrets, Settings
from mkb.errors import ProviderUnavailable
from mkb.models import Document, IndexReport, MetaFilter, SearchHit, SearchQuery
from mkb.paths import NOTE_FILE, NOTES, QMD_MASK, migrate_videos_dir
from mkb.proc import run
from mkb.types import DataPolicy, KbName, Lane

# log.md and manifest are not search documents (see QMD_MASK in mkb.paths)


def filter_json(filters: tuple[MetaFilter, ...]) -> str | None:
    """Pure: our filters -> qmd's JSON AST (multiple conditions need an explicit `and`)."""
    nodes: list[dict[str, Any]] = []
    for f in filters:
        value: Any = list(f.value) if isinstance(f.value, tuple) else f.value
        nodes.append({"field": f.field, "operator": f.operator, "value": True if value is None else value})
    if not nodes:
        return None
    return json.dumps(nodes[0] if len(nodes) == 1 else {"operator": "and", "operands": nodes})


class QmdIndex:
    name: ClassVar[str] = "qmd"
    lane: ClassVar[Lane] = Lane.CPU
    data_policy: ClassVar[DataPolicy] = DataPolicy.LOCAL

    def __init__(self, settings: Settings, secrets: Secrets, *, root: Path | None = None) -> None:
        self.root = (root or Path.cwd()).resolve()

    def _qmd(self, *args: str, timeout: float = 600, check: bool = True) -> str:
        return run(["qmd", *args], timeout=timeout, cwd=self.root, check=check).stdout

    def version(self) -> str:
        try:
            return self._qmd("--version", timeout=30).strip()
        except ProviderUnavailable:
            raise ProviderUnavailable("qmd not found: npm i -g @tobilu/qmd (Node >= 22)") from None

    def ensure_index(self) -> None:
        if not (self.root / ".qmd" / "index.yml").exists():
            self._qmd("init", timeout=60)

    def sync(self, kb: KbName, kb_dir: Path, description: str, *, embed: bool = True) -> IndexReport:
        t0 = time.monotonic()
        migrate_videos_dir(kb_dir)
        self.ensure_index()
        shown = run(["qmd", "collection", "show", kb], timeout=60, cwd=self.root, check=False)
        if shown.returncode != 0:
            self._qmd(
                "collection", "add", str(kb_dir.resolve()), "--name", kb, "--mask", QMD_MASK, timeout=300
            )
            self._qmd(
                "context", "add", f"qmd://{kb}", description or f"TikTok knowledgebase {kb}", timeout=60
            )
            self._qmd(
                "context",
                "add",
                f"qmd://{kb}/{NOTES}",
                "One note per video, grouped by posted year: summary + full timeline",
                timeout=60,
            )
            self._qmd(
                "context",
                "add",
                f"qmd://{kb}/wiki",
                "Compiled pages: creators, topics, syntheses",
                timeout=60,
            )
        self._qmd("update", timeout=1800)
        if embed:
            self._qmd("embed", "-c", kb, timeout=3600)
        files = sum(1 for p in kb_dir.rglob("*.md") if p.name != "log.md")
        return IndexReport(
            kb=kb, files=files, updated=files, embedded=embed, duration_s=time.monotonic() - t0
        )

    def search(self, q: SearchQuery) -> tuple[SearchHit, ...]:
        cmd = {"hybrid": "query", "bm25": "search", "vector": "vsearch"}[q.mode]
        args = [cmd, q.text, "--format", "json", "-n", str(q.limit)]
        if q.kb:
            args += ["-c", q.kb]
        if (fj := filter_json(q.filters)) is not None:
            args += ["--filter", fj]
        out = self._qmd(*args, timeout=600)
        rows: list[dict[str, Any]] = json.loads(out or "[]") if out.strip().startswith("[") else []
        hits: list[SearchHit] = []
        for r in rows:
            file = str(r.get("file", ""))
            kb, _, path = file.removeprefix("qmd://").partition("/")
            m = NOTE_FILE.search(path)
            hits.append(
                SearchHit(
                    kb=kb,
                    path=path,
                    docid=str(r.get("docid", "")),
                    score=float(r.get("score") or 0),
                    title=str(r.get("title", "")),
                    snippet=str(r.get("snippet", "")),
                    key=f"tiktok:{m.group(1)}" if m else None,
                )
            )
        return tuple(hits)

    def get(self, ref: str) -> Document:
        return Document(path=ref, text=self._qmd("get", ref, "--no-line-numbers", timeout=60))
