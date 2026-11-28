# src/mkb

`cli.py` (the `mkb` command) and `mcp.py` are the only top-level modules. Every other module lives in a package with one concern:

- `core/`: schema, config, paths, errors, types, protocols. Imports nothing else from `mkb`.
- `runtime/`: subprocess runner, executors, pacing, retry, log redaction.
- `state/`: the SQLite run queue. `store.py` is the only queue writer (WAL, one flock).
- `pipeline/`: stage order, provider registry, external fill.
- `acquire/`, `extract/`, `llm/`, `kb/`, `search/`: adapters for discovery and download, speech and frames, models, notes and wiki, and search.
- `testing/`: fakes used by tests.

Dependencies point down: `cli` and `mcp`, then `pipeline`, then the adapters and `state`, then `runtime`, then `core`. `tests/test_layers.py` enforces this. Heavy imports (`mlx*`, `onnxruntime`, `openai`, `yt_dlp`, `sqlite3`, `subprocess`) stay in their owning modules, which ruff `TID251` also enforces. `kb/write.py` is the only writer of the KB bundle.
