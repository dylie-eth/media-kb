# kbs

Each subdirectory is one knowledgebase (an OKF v0.3 bundle) produced by `mkb`.

```
kbs/<kb>/
  index.md
  log.md
  manifest.jsonl
  notes/YYYY/<id>.{md,json}
  wiki/topics, wiki/creators, wiki/syntheses
```

Notes are grouped by posted year. See [docs/layout.md](../docs/layout.md). Add a KB with `mkb init` and a `[kbs.<name>]` table in `mkb.toml`.
