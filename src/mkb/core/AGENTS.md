# core

- `models.py` is the schema. Do not add a parallel dict or ad-hoc JSON shape.
- `status.py` owns the six statuses and the allowed transitions.
- Bundle paths come from `paths.py` (notes by creator handle, sidecars beside notes). Do not hardcode `notes/` or a layout prefix elsewhere.
