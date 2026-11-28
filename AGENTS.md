# AGENTS.md: media-kb

This repo turns TikTok collections into private, queryable knowledgebases. Code lives in `src/mkb/`. KBs live in `kbs/<kb>/` as OKF v0.3 bundles. Path rules are in `docs/layout.md`. The short design summary is in `docs/architecture.md`.

## What matters most

1. **Keep media, never commit it.** Videos live at `kbs/<kb>/media/<handle>/<id>.<ext>` (`MediaStore`, gitignored). A later run reuses the file even if the note is gone. Frames and extracted audio stay under `tmp/` and are deleted after the note is written. `scripts/guard.py` blocks committed media; `mkb validate` allows media only under `media/`.
2. **Attribution on everything.** Every claim traces to a video note: `@creator, YYYY-MM-DD, m:ss` and the canonical URL.
3. **Pydantic models are the only schema** (`src/mkb/models.py`). Frontmatter, sidecars, manifest rows, qmd metadata, and `schemas/*.json` are generated from them.
4. **One committed config file:** `mkb.toml`. Defaults live in `config.py`. Env overrides use `MKB_<SECTION>__<KEY>`. Machine overrides go in gitignored `mkb.local.toml`. Secrets only in `.env`.
5. **Local or zero-data-retention only.** `privacy.local_only = true` blocks hosted calls. OpenRouter requests always set `provider.zdr = true`. The hosted model is `llm.openrouter_model` (default `anthropic/claude-haiku-5.5`).
6. **Be polite to TikTok.** Never lower pacing defaults. Never download from a datacenter or office network. Never use the main account's cookies.

The tree is about 5,000 lines of Python. That size is accepted. Prefer deleting or narrowing a module over growing it without a reason.

## How to run

Follow the playbook in [`skills/run/SKILL.md`](skills/run/SKILL.md). It covers setup, collect, visual fill, summary fill, wiki fill, creator enrichment, and index.

One knowledgebase per topic or collection. Each bundle is `kbs/<name>/`, with notes, wiki, media, and `manifest.jsonl`. Sources live under `[kbs.<name>]` in `mkb.toml` or, on this box, gitignored `mkb.local.toml`. The queue is `state/mkb.db`, keyed by KB name. qmd has one collection per KB in `.qmd/`. Add a source to an existing KB when the items belong with that topic. Create a new KB when the topic is distinct. Run one KB at a time. `state/mkb.lock` allows only one `mkb` process. The run skill has the checklist for adding a collection.

## Use pstack skills

Load these from the pstack plugin when the work matches. The README has the install command.

- `technical-writing`: when you edit docs, skills, or AGENTS.md. Use short sentences, real command names, and one mode per page.
- `unslop`: after you write prose in this repo, cut AI filler and hedge words.
- `principle-laziness-protocol`: prefer a library or a deletion over a new layer.
- `principle-subtract-before-you-add`: remove dead code and stub references before you add anything.
- `principle-prove-it-works`: after a change, run the real command and read the real files.
- `principle-boundary-discipline`: validate at CLI, config, network, and model-output edges. Inside, trust the types.
- `tdd`: only when the task asks for a failing test first.
- `how`: before you change a subsystem, walk through how it works.
- `why`: when you need the design rationale or the cause of a regression.

## Map

Scoped `AGENTS.md` files (and a `CLAUDE.md` that points at them) live next to the code they cover. Read the one in the folder you are editing. Do not copy rules from this file into those files.

- `src/mkb/`: pipeline, registry, models, state
- `src/mkb/collectors/`, `download/`: discovery and media fetch
- `src/mkb/extract/`, `llm/`: speech, frames, vision, summaries
- `src/mkb/kb/`: notes, wiki, validate; `src/mkb/paths.py` owns bundle paths
- `src/mkb/search/`: qmd and the SQL catalog
- `tests/`, `skills/`, `kbs/`, `docs/`

## Commands

- Setup: `uv sync --extra mac --group dev` (or `--extra linux` on this VM) · `npm i -g @tobilu/qmd` · `uv tool install gallery-dl` · `mkb doctor`
- Inspect: `mkb status` · `validate` · `retry` · `search` · `ask` · `sql` · `render` · `fill pending` / `fill put` (`--stage visual|summary|wiki`)
- Before committing: `uv run ruff check && uv run ruff format --check && uv run pyright && uv run pytest`

## Do and don't

- Change KBs with `mkb` commands. After a template change, run `mkb render <kb>`.
- Answer questions with the `media-kb-ask` skill. Say when the KB does not cover something.
- Commits: `kb(<kb>): …` for data, `feat|fix|refactor|docs(mkb): …` for code. Never commit `state/`, `tmp/`, `.qmd/`, `.env`, cookies, media, or `model-cache/`.
- Don't hand-edit video notes, sidecars, or `manifest.jsonl`.
- Don't add DuckDB, a vector DB, a queue server, or a GPL Python dependency (gallery-dl stays a subprocess). Do not commit `mkb.local.toml`.
- Don't put cookies, API keys, or signed CDN URLs in logs or files.
- Don't invent citations. A synthesis may only cite member videos.
