"""Tags of one record: source tags (config + where the item was seen) combined with its summary tags."""

from __future__ import annotations

from mkb.core.config import KBCfg
from mkb.core.models import VideoRecord
from mkb.core.types import KbName, Tag
from mkb.state.store import StateStore


def source_ids(store: StateStore, kb: KbName, rec: VideoRecord) -> set[str]:
    """Sources the item was seen in: the store's refs (current) plus the sidecar's (survives a lost store)."""
    return {c.source_id for c in rec.attribution.collections} | {r.source_id for r in store.refs(kb, rec.key)}


def source_tags(cfg: KBCfg, store: StateStore, kb: KbName, rec: VideoRecord) -> tuple[Tag, ...]:
    return cfg.source_tags(source_ids(store, kb, rec))


def retag(cfg: KBCfg, store: StateStore, kb: KbName, rec: VideoRecord) -> VideoRecord:
    summary_tags = rec.summary.tags if rec.summary else ()
    return rec.model_copy(update={"tags": cfg.tags_for(source_ids(store, kb, rec), summary_tags)})
