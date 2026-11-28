"""TikTok "Download your data" (JSON or ZIP) importer: the zero-risk seed for favorites and likes."""

from __future__ import annotations

import json
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any, ClassVar

from mkb.core.config import Secrets, Settings
from mkb.core.errors import ConfigError
from mkb.core.models import (
    CollectionRef,
    Cursor,
    Discovered,
    DiscoveryPage,
    ExportSrc,
    SourceKind,
    SourceSpec,
)
from mkb.core.types import DataPolicy, KbName, Lane

# Key names seen in TikTok exports (they vary by export version); matched case-insensitively.
LIST_KEYS = {
    "favorites": ("favoritevideolist", "favorite videos"),
    "liked": ("itemfavoritelist", "like list"),
}


def _load(path: Path) -> Any:
    if not path.exists():
        raise ConfigError(f"export file not found: {path}")
    if path.suffix == ".zip":
        with zipfile.ZipFile(path) as z:
            name = next((n for n in z.namelist() if n.endswith(".json")), None)
            if name is None:
                raise ConfigError(f"no JSON inside {path}")
            return json.loads(z.read(name))
    return json.loads(path.read_text())


def _walk(node: Any, wanted: tuple[str, ...], inside: bool = False) -> Iterator[dict[str, Any]]:
    if isinstance(node, dict):
        for k, v in node.items():
            hit = inside or any(w == str(k).lower() for w in wanted)
            yield from _walk(v, wanted, hit)
    elif isinstance(node, list):
        for x in node:
            if inside and isinstance(x, dict) and any(str(k).lower() == "link" for k in x):
                yield x
            else:
                yield from _walk(x, wanted, inside)


def export_links(data: Any, lists: tuple[str, ...]) -> list[str]:
    """Pure: the video links of the requested lists, oldest first, de-duplicated."""
    links: list[tuple[str, str]] = []
    for name in lists:
        for item in _walk(data, LIST_KEYS[name]):
            low = {str(k).lower(): v for k, v in item.items()}
            links.append((str(low.get("date", "")), str(low.get("link", ""))))
    out: list[str] = []
    for _, link in sorted(links):
        if link and link not in out:
            out.append(link)
    return out


class ExportCollector:
    name: ClassVar[str] = "tiktok-export"
    kinds: ClassVar[frozenset[SourceKind]] = frozenset({"export"})
    lane: ClassVar[Lane] = Lane.IO
    data_policy: ClassVar[DataPolicy] = DataPolicy.LOCAL

    def __init__(self, settings: Settings, secrets: Secrets) -> None:
        pass

    def version(self) -> str:
        return "tiktok-export/1"

    def discover(self, kb: KbName, source: SourceSpec, cursor: Cursor | None) -> DiscoveryPage:
        if not isinstance(source, ExportSrc):
            raise TypeError(f"export collector cannot read {source.kind} sources")
        links = export_links(_load(source.path), source.lists)
        items: list[Discovered] = []
        for pos, link in enumerate(links, 1):
            ref = CollectionRef(
                kb=kb,
                source_id=source.id,
                source_kind="export",
                discovered_via=self.version(),
                locator=str(source.path.name),
                position=pos,
            )
            d = Discovered.from_url(link, ref)
            if d is not None:
                items.append(d)
        if source.limit:
            items = items[-source.limit :]
        return DiscoveryPage(items=tuple(items), next_cursor=None)
