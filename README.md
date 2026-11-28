# media-kb (`mkb`)

`mkb` turns TikTok collections, profiles, liked and saved lists, and the official data export into a searchable markdown knowledgebase. Each video becomes one markdown note: a summary, key points, claims, quotes, and a timestamped timeline of speech, on-screen text, and visuals. A compiled wiki covers topics and creators. A local qmd index makes the bundle searchable. Downloaded videos are kept under `<kbs_dir>/<kb>/media/` (gitignored) so a later run can transcribe or summarize without downloading again. Every claim cites `@creator, date, m:ss`.

Speech-to-text and local vision default to Apple Silicon (MLX). On Linux, `uv sync --extra linux` selects faster-whisper (CPU int8); set `llm.vision = "external"` so a runner captions kept frames. See [docs/runner.md](docs/runner.md).

## Pipeline

```mermaid
flowchart LR
  collect[collect] --> process[process]
  process --> media[download or reuse media]
  media --> vad[speech gate]
  vad -->|speech| stt[transcript]
  vad -->|silence| skip[skip STT]
  media --> frames[scenes and frames]
  frames --> vis[vision]
  stt --> tl[timeline]
  skip --> tl
  vis --> tl
  tl --> sum[summary]
  sum --> notes["notes/handle/id.md"]
  notes --> wiki[wiki]
  notes --> man[manifest.jsonl]
  wiki --> qmd[qmd index]
  man --> qmd
```

`mkb run <kb>` runs this end to end and resumes after a crash. A rerun with nothing new writes no diff.

## Install

```bash
# Mac (MLX STT and local vision)
uv tool install "mkb[mac] @ git+https://github.com/dylie-eth/media-kb@main"
# Linux (faster-whisper)
uv tool install "mkb[linux] @ git+https://github.com/dylie-eth/media-kb@main"
```

You also need `ffmpeg`, Node 22+ (`npm i -g @tobilu/qmd`), and `uv tool install gallery-dl`. Then, in a data directory:

```bash
mkb init my-kb                # writes ./mkb.toml; or copy mkb.example.toml
# edit [kbs.my-kb] sources
mkb doctor
mkb run my-kb --limit 10
mkb search "creatine dose" --kb my-kb
```

Run downloads from a home network only. Never from a VPS, a cloud box, or an office network.

## Config

Settings load from these layers, lowest priority first:

1. Built-in defaults (`src/mkb/config.py`)
2. User file: `$XDG_CONFIG_HOME/mkb/mkb.toml` (or `~/.config/mkb/mkb.toml`)
3. `mkb.toml` in the current working directory (a data repo root)
4. `mkb.local.toml` in the current working directory (gitignored machine overrides)
5. Environment variables `MKB_<SECTION>__<KEY>` (for example `MKB_LLM__SUMMARY=local`)

A later layer overrides the same key. Nested tables merge: `[kbs.alpha]` in the user file and `[kbs.beta]` in `./mkb.toml` both apply. Copy [mkb.example.toml](mkb.example.toml) to one of those locations, or run `mkb init`. Secrets belong only in `.env`.

Relative paths such as `project.kbs_dir` and `project.state_dir` resolve against the directory of the file that set them. Paths from defaults or env vars resolve against the current working directory. `~` is expanded.

```toml
[privacy]
local_only = false

[stt]
# backend = "auto"        # mlx on macOS, faster-whisper on Linux
# model   = "small"

[llm]
vision  = "local"         # "local" | "openrouter" | "external" (runner fill)
summary = "openrouter"    # Claude Haiku 5.5 (ZDR always on), or "local"
wiki    = "openrouter"
# summarize        = false  # true: summarize during process; else mkb fill put --stage summary
# openrouter_model = "anthropic/claude-haiku-5.5"

[ratelimit]
download_gap_s        = [5, 15]
max_downloads_per_run = 300
breaker_threshold     = 5
max_attempts          = 5

[network]
# cookies_file = "~/.config/mkb/cookies/tiktok.txt"  # required for liked/saved

[kbs.fitness]
title = "Fitness saves"

  [[kbs.fitness.sources]]
  id   = "collection"
  kind = "collection"
  url  = "https://www.tiktok.com/@you/collection/Fitness-7301111111111111111"
```

Source kinds: `collection`, `profile`, `urls`, `export`, `liked`, `saved`, `local-files`. `liked` and `saved` need cookies from the account that owns those lists. Use a dedicated collector account, never your main TikTok account.

`llm.max_usd_per_run` defaults to 5.0. Set `privacy.local_only = true` to forbid hosted calls.

## Commands

| Command | What it does |
|---|---|
| `mkb run <kb>` | collect, process, wiki, and index; resumable |
| `mkb collect` / `process` | discovery only, or processing only |
| `mkb status [kb]` | counts, last run, recent errors |
| `mkb retry <kb> [--dead] [--gaps]` | requeue failures, or fill missing summary or visuals |
| `mkb reprocess <kb> [--force]` | requeue done items; `--force` re-extracts from kept media |
| `mkb wiki` / `render` | recompile the wiki, or rewrite notes from sidecars |
| `mkb index` / `search` / `ask` / `get` | qmd index and retrieval |
| `mkb sql "SELECT …"` | read-only SQL over `manifest.jsonl` |
| `mkb validate` / `stale` / `refresh-stats` / `state rebuild` | checks and maintenance |
| `mkb doctor` / `config show` / `schema export` / `mcp` | tooling |

## Knowledgebase layout

Each KB is an OKF v0.3 bundle under `project.kbs_dir` (default `kbs/<kb>/`). See [docs/layout.md](docs/layout.md). Notes are grouped by creator handle (`notes/<handle>/<id>.md`). Sidecars sit next to their notes. A handle change renames that folder; creators are keyed by the stable TikTok author id, so links and human wiki text stay valid.

```
<kbs_dir>/<kb>/
  index.md                 # bundle root
  log.md                   # OKF update log
  manifest.jsonl           # one row per video; used by mkb sql
  notes/
    index.md               # all notes, grouped by creator, with counts
    <handle>/index.md
    <handle>/<id>.md       # the note
    <handle>/<id>.json     # sidecar (facts used to regenerate the note)
  media/                   # gitignored kept downloads
    <handle>/<id>.<ext>
  wiki/
    index.md
    topics/<slug>.md       # plus topics/index.md
    creators/<handle>.md   # plus creators/index.md; links to notes/<handle>/
    syntheses/             # saved answers you or the ask skill write
```

The path rules live in [docs/layout.md](docs/layout.md). `src/mkb/paths.py` is the code that enforces them. If there is no handle, the folder is the author id, or `_unknown`.

## Secrets and privacy

- Put `MKB_OPENROUTER_API_KEY` in `.env` only. It is a `SecretStr`, and logs redact it.
- Hosted calls go to OpenRouter with `provider.zdr = true`. The model is `llm.openrouter_model` (default `anthropic/claude-haiku-5.5`).
- Do not commit media, `.env`, cookies, `state/`, `tmp/`, or `.qmd/`. Videos are kept under `<kbs_dir>/<kb>/media/` and gitignored. pre-commit (gitleaks plus a media/cookie/`.env` filename check, config in `.pre-commit-config.yaml` and `.gitleaks.toml`) blocks them; `mkb validate` allows media only under `media/`.
- Do not use your main TikTok account's cookies.

## Agents and skills

Root [AGENTS.md](AGENTS.md) is the short rulebook (Cursor, Claude Code via [CLAUDE.md](CLAUDE.md), Codex). Folders under `src/mkb/`, `tests/`, `skills/`, `kbs/`, and `docs/` have their own `AGENTS.md` with local rules only.

Skills in `skills/`: `media-kb-ask` answers questions with citations, `media-kb-ingest` collects and resumes a run, and `media-kb-wiki` compiles or tidies the wiki.

pstack is declared for this repo in [`.claude/settings.json`](.claude/settings.json) and [`.cursor/settings.json`](.cursor/settings.json). Do not copy the plugin into the tree.

## Development

```bash
uv sync --group dev
uv run pre-commit install
uv run pre-commit run --all-files && uv run pyright && uv run pytest
uv run pytest -m mac      # on the Mac: real MLX models
```

Tests are offline. They use real ffmpeg, Silero VAD, scene detection, rendering, wiki, validation, and qmd, with fake STT and LLM providers. `MKB_FAKE_PROVIDERS=1 mkb run <kb>` runs the pipeline with those fakes.

## Docs

- [docs/layout.md](docs/layout.md): KB output paths
- [docs/architecture.md](docs/architecture.md): pipeline, states, and privacy, in short
- [docs/runner.md](docs/runner.md): Linux CPU VM, `llm.vision = "external"`, and `mkb fill`
- [skills/run/SKILL.md](skills/run/SKILL.md): collection, enrichment, and fill playbook
- [AGENTS.md](AGENTS.md): how to change the code
