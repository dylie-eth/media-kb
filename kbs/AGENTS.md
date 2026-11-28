# kbs

The default location for OKF bundles, one folder per knowledgebase. If `project.kbs_dir` is set, the bundles live there instead. The tree and the path rules are in `docs/layout.md`.

- Do not hand-edit video notes, sidecars, or `manifest.jsonl`. Regenerate them with `mkb render` or `mkb run`.
- Human text belongs outside `<!-- mkb:… -->` regions on wiki pages, or in `wiki/syntheses/`.
- Media, `.env`, and cookies must never be committed. This repo gitignores `kbs/**/media/`.
