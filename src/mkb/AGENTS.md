# src/mkb

Pipeline, models, state, and the provider registry live here. Adapter folders have their own `AGENTS.md`.

- `pipeline.py` is the only module that orders stages. A new adapter must not add a branch here. Register it in `registry.py` as one `Protocol` implementation and pass `tests/test_contracts.py`.
- `models.py` is the schema. Do not add a parallel dict or ad-hoc JSON shape. `states.py` owns the six statuses and the allowed transitions.
- `state.py` is the only SQLite writer (WAL, one flock). `kb/write.py` is the only writer of `kbs/`.
- Bundle paths come from `paths.py` (notes by posted year, sidecars beside notes). Do not hardcode `notes/` or the old `videos/` prefix elsewhere.
- Heavy imports (`mlx*`, `onnxruntime`, `openai`, `yt_dlp`, `sqlite3`, `subprocess`) stay in their designated modules. `tests/test_layers.py` and ruff `TID251` enforce this.
- Fingerprints used to skip work come from configured provider identities, not from a model that happens to be loaded.
