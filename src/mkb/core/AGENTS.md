# core

- `models.py` is the schema. Do not add a parallel dict or ad-hoc JSON shape.
- `status.py` owns the six statuses and the allowed transitions.
- `fsutil.jsonl_dumps` / `jsonl_lines` are the only JSONL writer and reader.
- `config.py` finds the project file (`--config`, `MKB_CONFIG`, nearest `mkb.toml` upward) and anchors relative defaults to its directory (`Settings.root`). Do not resolve paths against cwd elsewhere.
- Bundle paths come from `paths.py` (notes by creator handle, sidecars beside notes). Do not hardcode `notes/` or a layout prefix elsewhere.
