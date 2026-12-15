"""Optional MCP server (extra `mcp`): read-only tools over the KBs for agents that prefer MCP to the CLI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from mkb.core.config import load_secrets, load_settings
from mkb.core.errors import ProviderUnavailable
from mkb.core.models import SearchQuery
from mkb.pipeline.run import Providers
from mkb.search.catalog import query as sql_query


def serve(config: Path | None) -> None:
    try:
        from fastmcp import FastMCP  # pyright: ignore[reportMissingImports]
    except ImportError:
        raise ProviderUnavailable('MCP needs the extra: uv tool install -e ".[mcp]"') from None
    settings, secrets = load_settings(config), load_secrets()
    index = Providers(settings, secrets).search()
    server: Any = FastMCP("mkb")

    @server.tool()  # pyright: ignore[reportUntypedFunctionDecorator]
    def search(text: str, kb: str | None = None, limit: int = 10) -> list[dict[str, Any]]:
        """Hybrid search over video notes and wiki pages. Returns paths, titles, snippets, scores."""
        return [h.model_dump() for h in index.search(SearchQuery(text=text, kb=kb, limit=limit))]

    @server.tool()  # pyright: ignore[reportUntypedFunctionDecorator]
    def get(ref: str) -> str:
        """Full text of one document (qmd://kb/path or #docid)."""
        return index.get(ref).text

    @server.tool()  # pyright: ignore[reportUntypedFunctionDecorator]
    def sql(query: str) -> str:
        """Read-only SQL: videos, hashtags, topics, tags, sources, and summary entities and claims."""
        cols, rows = sql_query({n: settings.kb_dir(n) for n in settings.kbs}, query)
        return json.dumps([dict(zip(cols, r, strict=True)) for r in rows], default=str)

    _ = (search, get, sql)
    server.run()
