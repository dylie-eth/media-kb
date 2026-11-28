"""The six swap points. All sync: the pipeline decides where each call runs (its lane)."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import ClassVar, Protocol, runtime_checkable

from pydantic import BaseModel

from mkb.core.fsutil import Workspace
from mkb.core.models import (
    Completion,
    Cursor,
    Discovered,
    DiscoveryPage,
    Document,
    FileChange,
    IndexReport,
    KbSnapshot,
    LlmRequest,
    MediaBundle,
    SearchHit,
    SearchQuery,
    SourceKind,
    SourceSpec,
    SpeechGate,
    Transcript,
)
from mkb.core.types import DataPolicy, KbName, Lane, LangCode


class ProviderMeta(Protocol):
    name: ClassVar[str]

    @property
    def lane(self) -> Lane: ...

    @property
    def data_policy(self) -> DataPolicy: ...

    def version(self) -> str: ...


@runtime_checkable
class Collector(ProviderMeta, Protocol):
    kinds: ClassVar[frozenset[SourceKind]]

    def discover(self, kb: KbName, source: SourceSpec, cursor: Cursor | None) -> DiscoveryPage:
        """One page per call; the pipeline loops until next_cursor is None, saving cursors between pages."""
        ...


@runtime_checkable
class Downloader(ProviderMeta, Protocol):
    def can_fetch(self, item: Discovered) -> bool: ...

    def fetch(self, item: Discovered, ws: Workspace) -> MediaBundle:
        """Writes only inside ws.path.

        Raises RateLimited | Blocked | Unavailable | NetworkError | ExtractorBroken."""
        ...


@runtime_checkable
class Transcriber(ProviderMeta, Protocol):
    def transcribe(self, audio: Path, gate: SpeechGate, lang: LangCode | None) -> Transcript: ...


@runtime_checkable
class Llm(ProviderMeta, Protocol):
    endpoint: str
    model: str

    def complete[T: BaseModel](
        self, req: LlmRequest, schema: type[T], *, context: Mapping[str, object] | None = None
    ) -> Completion[T]:
        """Validate with schema.model_validate_json(raw, context=context).

        One repair turn, else ValidationFailed."""
        ...


@runtime_checkable
class WikiCompiler(ProviderMeta, Protocol):
    def compile(self, kb: KbSnapshot, kb_dir: Path, llm: Llm | None) -> tuple[FileChange, ...]:
        """Returns file changes and never writes; KbWriter applies them."""
        ...


@runtime_checkable
class SearchIndex(ProviderMeta, Protocol):
    def sync(self, kb: KbName, kb_dir: Path, description: str, *, embed: bool = True) -> IndexReport: ...

    def search(self, q: SearchQuery) -> tuple[SearchHit, ...]: ...

    def get(self, ref: str) -> Document: ...
