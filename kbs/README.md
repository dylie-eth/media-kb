# kbs

Each subdirectory is one knowledgebase (an OKF v0.3 bundle) produced by `mkb`.

```
kbs/<kb>/
  index.md
  log.md
  manifest.jsonl
  notes/<handle>/<id>.{md,json}
  wiki/topics, wiki/creators, wiki/syntheses
```

Notes are grouped by creator handle. A handle change renames that folder; creators are keyed by TikTok author id. See [docs/layout.md](../docs/layout.md). Add a KB with `mkb init` and a `[kbs.<name>]` table in `mkb.toml`.
