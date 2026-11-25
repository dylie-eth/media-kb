# AGENTS.md: media-kb

This repo turns TikTok collections into private, queryable knowledgebases (KBs).
Code lives in `src/mkb/`; KBs live in `kbs/<kb>/` as Open Knowledge Format (OKF v0.3) bundles.
The design docs (ARCHITECTURE.md, INTERFACES.md) explain the why. This file is the how.

## What matters most
1. **Never store media.** Videos, audio, and frames exist only under `tmp/` and are deleted after a note is written. Nothing binary goes under `kbs/` (the writer refuses, the pre-commit hook blocks it).
2. **Attribution on everything.** Every claim in a KB traces to a video note: `@creator, YYYY-MM-DD, m:ss` + canonical URL.
3. **Pydantic models are the only schema** (`src/mkb/models.py`). Frontmatter, sidecars, manifest rows, qmd metadata, and `schemas/*.json` are generated from them. Change the model, not the output.
4. **One config file:** `mkb.toml`. Every key has a default in `config.py` and can be overridden by `MKB_*` env vars (`MKB_LLM__SUMMARY=local`). Secrets only in `.env` (`MKB_OPENROUTER_API_KEY`).
5. **Local or zero-data-retention only.** `privacy.local_only = true` blocks all hosted calls; OpenRouter requests enforce `provider.zdr = true`. Never add a provider that retains or trains on data.
6. **Be polite to TikTok.** Never lower pacing defaults, never run downloads from a datacenter or corporate network, and never use your main account's cookies. Liked/saved sources need the list owner's cookies: use a dedicated collector account.

## Engineering principles
We use the **pstack** plugin (see README "Agent setup"). Apply its principles by name; the ones that matter most here:
- **Model the domain / type-system discipline:** six statuses + a transition table (`states.py`); IDs and sources are typed; parse yt-dlp/gallery-dl JSON, model output, and config into models at the boundary.
- **Boundary discipline:** validate at CLI, config, network, and model-output edges; inside, trust the types.
- **Make operations idempotent:** every command converges when re-run or resumed after a crash. A no-op `mkb run` must produce zero diff under `kbs/`.
- **Laziness protocol / subtract before you add:** prefer a library or deleting code over a new layer.
- **Prove it works / test behavior, not implementation:** run the real command, read the real files; tests go through public interfaces.

## One default per stage (YAGNI)
- One default provider per stage in `registry.PROVIDERS` (Mac MLX for STT and vision; OpenRouter ZDR or local for summaries). No speculative backends or profiles.
- A new adapter = one module implementing the stage `Protocol` + one registry row + passing `tests/test_contracts.py`. No changes to `pipeline.py`.
- No config key without a current user; internal constants live in the module that uses them.

## Layout
- `src/mkb/models.py` domain models · `states.py` statuses + transitions · `state.py` SQLite store (WAL, one writer lock)
- `src/mkb/pipeline.py` the only place that orders stages · `registry.py` provider lookup + privacy policy · `lanes.py`/`pacing.py` concurrency and politeness
- `src/mkb/{collectors,download,extract,llm,kb,search}/` adapters and pure helpers · `testing/fakes.py` deterministic fakes
- `kbs/<kb>/` OKF bundle: `index.md`, `log.md`, `manifest.jsonl`, `videos/YYYY/<id>.{md,json}`, `wiki/`
- `skills/` agent skills · `schemas/` generated JSON Schemas · `tests/` (offline; `-m live`/`-m mac` opt-in)

## Commands
- Setup: `uv sync --extra mac --group dev` · `npm i -g @tobilu/qmd` · `uv tool install gallery-dl` · `mkb doctor`
- Build a KB: `mkb run <kb>` (= collect → process → wiki → index). Pieces: `mkb collect|process|wiki|index <kb>`
- Inspect: `mkb status [kb]` · `mkb stale <kb>` · `mkb validate <kb>` · `mkb retry <kb> [--dead] [--gaps]`
- Query: `mkb search "…" [--kb] [--creator] [--topic] [--after YYYY-MM]` · `mkb ask "…"` · `mkb sql "SELECT …"` · `mkb get qmd://<kb>/<path>`
- Before committing: `uv run ruff check && uv run ruff format --check && uv run pyright && uv run pytest`

## Conventions
- Notes: OKF frontmatter with `type` (Video, Creator, Topic, Synthesis); our keys are `x-mkb-*`; `qmd.metadata` is a flat projection that omits empty values.
- Links are relative markdown links, never `[[wikilinks]]`. Files are named by stable id (video_id, handle, slug), never by title.
- Times: `m:ss` in text, RFC 3339 UTC in frontmatter, America/Nassau when talking to Dylan.
- Wiki pages: code writes only inside `<!-- mkb:… -->` regions; human text outside them is sacred.
- Heavy imports (`mlx*`, `onnxruntime`, `openai`, `yt_dlp`, `sqlite3`, `subprocess`) only in their designated modules (ruff `TID251` + `tests/test_layers.py`).
- Commits: `kb(<kb>): …` for data, `feat|fix|refactor(mkb): …` for code. Never commit `state/`, `tmp/`, `.qmd/`, `.env`, cookies, or media.

## Do
- Change KBs with `mkb` commands; run `mkb render <kb>` after template changes.
- Answer questions with the `media-kb-ask` skill: search → read full notes → grep → SQL for counts → cite.
- Say when the KB doesn't cover something.

## Don't
- Don't hand-edit video notes, sidecars, or `manifest.jsonl` (regenerate them).
- Don't add DuckDB, a vector DB, a queue server, or a second config file.
- Don't add GPL/AGPL code as a Python dependency (gallery-dl stays a subprocess).
- Don't put cookies, API keys, signed CDN URLs, or comment text in logs or files.
- Don't invent citations; a synthesis may only cite member videos (the validator enforces this).
