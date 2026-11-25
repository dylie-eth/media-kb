# kbs

Generated OKF bundles live here, one folder per knowledgebase. Notes live under `notes/<handle>/`. The tree and the reasons for it are in `docs/layout.md`.

- Do not hand-edit video notes, sidecars, or `manifest.jsonl`. Regenerate them with `mkb render` or `mkb run`.
- Human text belongs outside `<!-- mkb:… -->` regions on wiki pages, or in `wiki/syntheses/`.
- Media, `.env`, and cookies must never appear in this folder.
