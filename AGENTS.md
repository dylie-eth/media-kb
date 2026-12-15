# AGENTS.md: media-kb

This repo turns TikTok collections into private, queryable knowledgebases. Code lives in `src/mkb/`. KBs live under `project.kbs_dir` (default `kbs/<kb>/`) as OKF v0.3 bundles. Path rules are in `docs/layout.md`. The short design summary is in `docs/architecture.md`.

## What matters most

1. **Keep media, never commit it.** Videos live at `media/<handle>/<id>.<ext>` under the KB bundle (`MediaStore`, gitignored). A later run reuses the file even if the note is gone. Frames and extracted audio stay under `tmp/mkb/` and are deleted once the item's visual stage is done. Other files in `tmp/` are left alone. pre-commit blocks committed media, cookie jars, `.env` files, and secrets; `mkb validate` allows media only under `media/`.
2. **Attribution on everything.** Every claim traces to a video note: `@creator, YYYY-MM-DD, m:ss` and the canonical URL.
3. **Pydantic models are the only schema** (`src/mkb/core/models.py`). Frontmatter, sidecars, manifest rows, qmd metadata, and `schemas/*.json` are generated from them.
4. **Config is layered.** Defaults, then the user file, then `./mkb.toml`, then `./mkb.local.toml`, then `MKB_*` env. The example is `mkb.example.toml`. Details are in the README Config section. Secrets only in `.env`.
5. **Local or zero-data-retention only.** `privacy.local_only = true` blocks hosted calls. OpenRouter requests always set `provider.zdr = true`. The hosted model is `llm.openrouter_model` (default `anthropic/claude-haiku-5.5`).
6. **Be polite to TikTok.** Never lower pacing defaults. Never download from a datacenter or office network. Never use the main account's cookies.

Prefer deleting or narrowing a module over growing it without a reason.

## How to run

Follow the playbook in [`skills/run/SKILL.md`](skills/run/SKILL.md). It covers setup, collect, visual fill, summary fill, wiki fill, creator enrichment, and index.

One knowledgebase per topic or collection. Each bundle is under `project.kbs_dir` (default `kbs/<name>/`), with notes, wiki, media, and `manifest.jsonl`. Sources live under `[kbs.<name>]` in the user file, `./mkb.toml`, or gitignored `./mkb.local.toml`. The queue is `state/mkb.db`, keyed by KB name. qmd has one collection per KB in `.qmd/`. Add a source to an existing KB when the items belong with that topic. Create a new KB when the topic is distinct. Run one KB at a time. `state/mkb.run.lock` allows only one run. Every write (each item's commit, finalize, every `mkb fill put`) holds `state/mkb.lock` briefly and waits for it, so fill puts interleave with a run. The run skill has the checklist for adding a collection.

## Use pstack skills

Use the pstack skills (declared in `.claude/settings.json` and `.cursor/settings.json`) for docs, refactors, and verification.

## Map

`src/mkb/AGENTS.md` has the package map. Scoped `AGENTS.md` files (and a `CLAUDE.md` that points at them) live next to the code they cover. Read the one in the folder you are editing.

- `src/mkb/`: `cli.py`, `mcp.py`, and the packages `core`, `runtime`, `state`, `pipeline`, `acquire`, `extract`, `llm`, `kb`, `search`
- `tests/`, `skills/`, `kbs/`, `docs/`

## Keep the repo tidy

- When a change makes a doc stale (README, `docs/`, any `AGENTS.md`, `skills/`), fix it in the same commit. Check paths, commands, and config keys against the code.
- Docs are scannable: short sections, no large paragraphs, and a diagram, table, or list when that conveys the information better. Keep them concise.
- Keep one responsibility per module or package. When a concern outgrows its module, give it a folder. Do not leave re-export shims behind.
- Keep this file high-level. A folder gets its own short `AGENTS.md` (and a one-line `CLAUDE.md` containing `@AGENTS.md`) only for local conventions. Do not repeat the root rules there.

## Commands

- Setup: `uv tool install -e ".[mac]"` (or `".[linux]"` on this VM) · `uv sync --group dev` · `npm i -g @tobilu/qmd` · `uv tool install gallery-dl` · `mkb doctor`
- Inspect: `mkb status` · `validate` · `retry` · `search` · `ask` · `sql` · `render` · `fill pending` / `fill put` (`--stage visual|summary|wiki`)
- Before committing: `uv run pre-commit run --all-files && uv run pyright && uv run pytest`

## Do and don't

- Change KBs with `mkb` commands. After a template change, run `mkb render <kb>`.
- Answer questions with the `media-kb-ask` skill. Say when the KB does not cover something. Rankings and comparisons use `media-kb-aggregate` and are saved as syntheses, not code.
- Commits: `kb(<kb>): …` for data, `feat|fix|refactor|docs(mkb): …` for code. Never commit `state/`, `tmp/`, `.qmd/`, `.env`, cookies, media, or `model-cache/`.
- Don't hand-edit video notes, sidecars, or `manifest.jsonl`.
- Don't add DuckDB, a vector DB, a queue server, or a GPL Python dependency (gallery-dl stays a subprocess). Do not commit `mkb.local.toml`.
- Don't put cookies, API keys, or signed CDN URLs in logs or files.
- Don't invent citations. A synthesis may only cite member videos.
