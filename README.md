# media-kb (`mkb`)

Turn TikTok collections, profiles, liked/saved lists, and the official data export into private,
searchable knowledgebases: one markdown note per video (summary, key points, claims, quotes, and a
timestamped timeline of speech + on-screen text + visuals), a compiled wiki of topics and creators,
and a local hybrid search index. Media is never stored; every claim cites `@creator, date, m:ss`.

Runs on an Apple-Silicon Mac (MLX speech-to-text and vision). Everything except those two stages
also runs on Linux, which is how CI tests it.

## Quickstart (Mac)

```bash
brew install ffmpeg uv node gh            # node >= 22 for qmd
git clone git@github.com:<you>/media-kb.git && cd media-kb
uv sync --extra mac --group dev
npm i -g @tobilu/qmd                      # local hybrid search (BM25 + vectors + rerank)
uv tool install gallery-dl                # photo posts + liked/saved lists
cp .env.example .env                      # add MKB_OPENROUTER_API_KEY if a role uses "openrouter"
uv run mkb init my-kb                     # writes mkb.toml if missing; edit the [kbs.my-kb] sources
uv run mkb doctor
uv run mkb run my-kb --limit 10           # first small batch; rerun any time, it resumes
uv run mkb search "creatine dose" --kb my-kb
```

`mkb run <kb>` = collect → process (download → speech gate → transcript → frames → vision → timeline
→ summary → note) → wiki → manifest/indexes → qmd index. A rerun with nothing new produces zero diff.

## Configuration

One file, `mkb.toml`; every key has a default (`src/mkb/config.py`) and an env override
(`MKB_<SECTION>__<KEY>`, for example `MKB_LLM__SUMMARY=local`). Secrets only in `.env`.

| Key | Default | Meaning |
|---|---|---|
| `privacy.local_only` | `false` | `true` forbids every hosted call |
| `llm.vision` / `llm.summary` / `llm.wiki` | `local` / `openrouter` / `openrouter` | where each LLM role runs; `local` = Qwen3-VL-4B via `mlx_vlm.server` |
| `llm.local_model`, `llm.openrouter_model` | Qwen3-VL-4B 4-bit, Claude Haiku | model ids |
| `llm.max_usd_per_run` | `5.0` | hosted spend cap; the run stops cleanly when reached |
| `ratelimit.download_gap_s` | `[5, 15]` | jittered pause between downloads |
| `ratelimit.max_downloads_per_run` | `300` | per-run cap |
| `ratelimit.breaker_threshold` | `5` | consecutive 429/403s before the run stops |
| `ratelimit.max_attempts` | `5` | retries before an item is `dead` |
| `network.cookies_file` | none | Netscape cookies.txt; required by `liked`/`saved` sources |
| `network.proxy`, `network.impersonate` | none | residential proxy; curl_cffi impersonation (`chrome`) |
| `project.kbs_dir` / `state_dir` / `tmp_dir` | `kbs` / `state` / `tmp` | where things live |

Source kinds per KB: `collection`, `profile`, `urls` (text file), `export` (TikTok data export JSON/ZIP),
`liked`, `saved` (gallery-dl with the list owner's cookies), `local-files` (a folder of `<id>.mp4`).

## Commands

| Command | What it does |
|---|---|
| `mkb run <kb>` | everything, resumable |
| `mkb collect <kb>` / `process <kb>` | discovery only / processing only |
| `mkb status [kb]` | counts per status, last run, recent errors |
| `mkb retry <kb> [--dead] [--gaps]` | requeue failed items, or done items with a missing summary/visuals |
| `mkb wiki <kb> [--no-llm]` · `mkb render <kb>` | recompile wiki · re-render notes from sidecars |
| `mkb index <kb>` · `mkb search "…"` · `mkb ask "…"` · `mkb get <ref>` | qmd index and retrieval |
| `mkb sql "SELECT …"` | read-only SQL over `manifest.jsonl` (tables `videos`, `hashtags`, `topics`, `sources`) |
| `mkb validate <kb>` | OKF frontmatter, links, citations, qmd metadata, sidecars, manifest |
| `mkb stale <kb>` · `mkb refresh-stats <kb>` · `mkb state rebuild <kb>` | maintenance |
| `mkb schema export` · `mkb config show` · `mkb doctor` · `mkb mcp` | tooling |

## Setup checklist

| Item | Needed for | How |
|---|---|---|
| Apple-Silicon Mac, macOS 14+, ~30 GB free | STT + local vision | `sw_vers`, `df -h ~` |
| `ffmpeg`, `uv`, `node` ≥ 22, `gh` | everything | `brew install ffmpeg uv node gh` |
| qmd | search | `npm i -g @tobilu/qmd` (first query downloads its models) |
| gallery-dl | photo posts, liked/saved | `uv tool install gallery-dl` |
| A first collection URL (public) | Phase 0 | TikTok → Favorites → collection → Share → Copy link |
| TikTok data export (JSON) | favorites/likes history | TikTok → Settings → Account → Download your data → JSON (takes days) |
| Dedicated collector account + `cookies.txt` | `liked`/`saved` sources | liked/saved lists are visible only to their owner, so like/save into a separate account, export its cookies (mode 600) to `~/.config/mkb/cookies/`. Never the main account |
| OpenRouter key, account set to "ZDR only" | `openrouter` roles | put `MKB_OPENROUTER_API_KEY=` in `.env`; or set all roles to `local` |
| pstack plugin | agent work | see below |

Downloads run from a home connection only: never from a VPS, cloud box, or corporate network.

## Agent setup

`AGENTS.md` is the rulebook (Cursor, Claude Code via `CLAUDE.md`, Codex). Skills live in `skills/`.
The engineering principles come from the **pstack** plugin:

- Cursor: `/add-plugin pstack`
- Claude Code: trust the folder (the committed `.claude/settings.json` enables it), then
  `claude plugin install pstack@cursor-plugins --scope project`

## Development

```bash
uv sync --group dev
uv run ruff check && uv run ruff format --check && uv run pyright && uv run pytest
uv run pytest -m mac      # on the Mac: real MLX models
pre-commit install        # media / cookie / key guard + mkb validate
```

Tests are offline: real ffmpeg, Silero VAD, scene detection, rendering, wiki, validation and qmd;
fake STT and LLM providers (`mkb.testing.fakes`). `MKB_FAKE_PROVIDERS=1 mkb run <kb>` runs the whole
pipeline with fakes, which is handy for trying a config without models.
