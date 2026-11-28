---
name: media-kb-ingest
description: Create or refresh a media-kb knowledgebase from TikTok sources (collections, profiles, liked/saved lists, the official data export, URL lists). Use when the operator wants to collect videos into a new or existing KB, or a run failed and needs resuming.
---

# Build or refresh a KB

1. `mkb doctor`. Fix anything red first (ffmpeg, qmd, gallery-dl, MLX extras, OpenRouter key, cookies file).
2. New KB: add a `[kbs.<name>]` table with sources to `./mkb.toml` or `./mkb.local.toml` (see the README Config section; kinds: collection, profile, urls, export, liked, saved, local-files). `liked`/`saved` need `network.cookies_file` from the list owner's account (a dedicated collector account; never the main account).
3. `mkb run <kb>`. If the circuit breaker trips, stop, report the time in the local system timezone, and suggest waiting ≥ 30 min or refreshing cookies. Never lower pacing to push through.
4. `mkb status <kb>`: summarize done / gone / retry / dead and recent errors. `mkb retry <kb>` requeues retryable items; `--gaps` refills missing summaries or visuals.
5. `mkb validate <kb>`, then show `git diff --stat` in the bundle repo (`project.kbs_dir`, see `docs/layout.md`) and propose the commit `kb(<kb>): +N videos`. Don't push without the operator's approval.
6. Prefer a Mac or a home network for downloads. On a datacenter or office IP, prefer `local-files`, or only index, query, or render.
