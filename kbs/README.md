# kbs

The default location for knowledgebases produced by `mkb`. Each subdirectory is one OKF v0.3 bundle. To store bundles in a separate private repo, set `project.kbs_dir`. See [docs/layout.md](../docs/layout.md).

```
<kbs_dir>/<kb>/
  index.md
  log.md
  manifest.jsonl
  notes/<handle>/<id>.{md,json}
  wiki/topics, wiki/creators, wiki/syntheses
```

Notes are grouped by creator handle. A handle change renames that folder; creators are keyed by TikTok author id. Add a KB with `mkb init` and a `[kbs.<name>]` table in the user file, `./mkb.toml`, or `./mkb.local.toml`.
