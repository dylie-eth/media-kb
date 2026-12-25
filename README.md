# media-kb (`mkb`)

`mkb` turns TikTok collections, profiles, liked and saved lists, the official data export, and local files into a searchable markdown knowledgebase.

Each video becomes one note: a summary, key points, claims, quotes, and a timestamped timeline of speech, on-screen text, and visuals. A compiled wiki covers topics and creators. A local qmd index makes the bundle searchable. Every claim cites `@creator, date, m:ss`.

Downloaded videos stay under `<kbs_dir>/<kb>/media/` (gitignored) so a later run can transcribe or summarize without downloading again.

Speech-to-text and local vision default to Apple Silicon (MLX). On Linux, the `linux` extra selects faster-whisper (CPU int8). Set `llm.vision = "external"` so a runner captions kept frames. See [docs/runner.md](docs/runner.md).

## Pipeline

`mkb run <kb>` runs this end to end and resumes after a crash. A rerun with nothing new writes no diff.

```mermaid
flowchart LR
  collect[collect] --> process[process]
  process --> media[download or reuse media]
  media --> vad[speech gate]
  vad -->|speech| stt[transcript]
  vad -->|silence| skip[skip STT]
  media --> frames[frame scan]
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

## Install

You do not need to clone this repo. Install the `mkb` command from GitHub:

```bash
# Mac (MLX STT and local vision)
uv tool install "mkb[mac] @ git+https://github.com/dylie-eth/media-kb@main"
# Linux (faster-whisper)
uv tool install "mkb[linux] @ git+https://github.com/dylie-eth/media-kb@main"
```

From a checkout, `uv tool install -e ".[linux]"` (or `".[mac]"`). Do not run `mkb` with `uv run`.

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

Settings load from these layers, lowest priority first. The project file is `--config`, else `$MKB_CONFIG`, else the nearest `mkb.toml` in the current directory or a parent, so `mkb` works from any subdirectory of the project. Collections are configured in these files, not with CLI flags.

```mermaid
flowchart LR
  defaults[defaults] --> user[user file] --> project["mkb.toml"] --> local["mkb.local.toml (beside it)"] --> env["MKB_* env"]
```

| Layer | Location |
|---|---|
| Defaults | Built in (`src/mkb/core/config.py`) |
| User file | `$XDG_CONFIG_HOME/mkb/mkb.toml` (or `~/.config/mkb/mkb.toml`) |
| Project | `mkb.toml` in the project directory: `--config`, `$MKB_CONFIG` (file or directory), or the nearest directory at or above cwd with `mkb.toml` or `mkb.local.toml` |
| Machine | `mkb.local.toml` beside it (gitignored) |
| Environment | `MKB_<SECTION>__<KEY>`, for example `MKB_LLM__SUMMARY=local` |

A later layer overrides the same key. Nested tables deep-merge. Lists and scalars at the same key replace, so a higher `[kbs.alpha]` overlays that table's keys (the `sources` list is replaced) and keeps keys only set below.

Copy [mkb.example.toml](mkb.example.toml) to one of those locations, or run `mkb init`. Secrets belong only in `.env`.

Throughput knobs: `[lanes]` sets workers per stage (`cpu`, `net`) and the queue before each stage (`buffer`). `[ratelimit]` sets download pacing and `max_downloads_per_run`. `project.lock_timeout_s` is how long a write waits for `state/mkb.lock`. See [docs/architecture.md](docs/architecture.md).

Relative paths such as `project.kbs_dir` resolve against the directory of the file that set them. Paths from defaults or env vars resolve against the project directory (where `mkb.toml` is; the current directory when there is none). `.env` and `.qmd/` live there too. `~` is expanded. An unknown KB error lists the config files that were loaded.

```toml
[kbs.fitness]
title = "Fitness saves"

  [[kbs.fitness.sources]]
  id   = "collection"
  kind = "collection"
  url  = "https://www.tiktok.com/@you/collection/Fitness-7301111111111111111"
```

Source kinds: `collection`, `profile`, `urls`, `export`, `liked`, `saved`, `local-files`. `liked` and `saved` need cookies from the account that owns those lists. Use a dedicated collector account, never your main TikTok account.

### Source date bounds

Any source can keep only items posted in a date range. Dates are `YYYY-MM-DD`, quoted or not, and compared with the item's posted date in UTC.

```toml
  [[kbs.coding-productivity.sources]]
  id    = "coding-productivity-collection"
  kind  = "collection"
  url   = "https://www.tiktok.com/@you/collection/Coding-Work-Productivity-7111078187066608430"
  after = 2026-01-01    # posted on or after this date (inclusive)

  [[kbs.coding-productivity-pre2026.sources]]
  id     = "coding-productivity-collection"
  kind   = "collection"
  url    = "https://www.tiktok.com/@you/collection/Coding-Work-Productivity-7111078187066608430"
  before = "2026-01-01" # posted before this date (exclusive)
```

- `after` is inclusive, `before` is exclusive, so the two KBs above split one collection with no overlap and no gap. Set both for a window; `after` must be earlier than `before`.
- The posted date is the discovery metadata, or the date in the TikTok id when discovery has none (export and urls sources). An item with neither is skipped once a bound is set.
- `limit` caps what the source lists before the bounds apply, so a limited source can keep fewer items than `limit`.
- Bounds filter discovery only. Items already in `state/mkb.db` stay there.

To drop items already discovered outside the bounds (no command prunes state):

1. Set the bounds, and make sure no `mkb run` is active.
2. Delete each out-of-range row from `videos`, `video_sources`, and `stages` in `state/mkb.db` (match `kb` and `key`).
3. For each deleted item that has a note, delete its `notes/<creator>/<id>.md` and `.json`. If that leaves a creator with no notes, also delete `notes/<creator>/` and `wiki/creators/<creator>.md`; `mkb wiki` does not remove them.
4. Run `mkb wiki <kb>` to rebuild the manifest, indexes, and wiki, then `mkb index <kb>`. `mkb validate <kb>` should report 0 problems.

`llm.max_usd_per_run` defaults to 5.0. Set `privacy.local_only = true` to forbid hosted calls.

## Tags

Tags are the OKF `tags` field of each note. Hashtags and topics are not tags. The vocabulary is not fixed.

When you set up a KB, draft a starter vocabulary from the collection names plus a sample of captions and hashtags. Use a few groups, each with a solid set of broad, reusable tags. Prefer those over a narrow one-off.

```toml
[kbs.food.tags]                  # group = allowed tags
kind = ["recipe", "hack", "tip"]
meal = ["breakfast", "meal", "snack", "dessert", "sauce", "creami", "drink"]
diet = ["high-protein", "low-calorie"]   # add groups the collection actually needs

  [[kbs.food.sources]]
  id   = "breakfast-recipes"
  kind = "collection"
  url  = "https://www.tiktok.com/@you/collection/Breakfast-Recipes-7498786323076844319"
  tags = ["recipe", "breakfast"]   # seeds every item from this source
```

How a tag is assigned:

- **Seed:** an item gets the union of the `tags` of every source it was seen in.
- **Summary:** the summary step returns `tags` from the vocabulary. The prompt shows the vocabulary and the seeds, so the model can add or correct a tag. Both in-process summaries and `mkb fill put` reject tags outside the vocabulary. Do not invent a tag that is not in the vocabulary; note the gap and grow the vocabulary first.
- **Final:** the summary's tags replace the seeds. A seed stays only if the summary repeats it. Items without summary tags (no summary yet, or a summary from before the vocabulary) keep their seeds. With no vocabulary, tags are the seeds.

`VideoRecord.tags` is the one tag list. One function (`KBCfg.tags_for`) computes it: the summary's tags when the KB has a vocabulary and the summary returned any, otherwise the source seeds. Seeds never mix into a tagged summary. Note frontmatter `tags`, `manifest.jsonl`, the `tags` SQL table and its counts, `mkb search --tag <tag>`, and pages `wiki/tags/<tag>.md` all read it. After changing the rule or the config, `mkb render <kb>` and `mkb wiki <kb>` re-resolve every note.

To grow the vocabulary later:

1. Edit `[kbs.<kb>.tags]` (add a tag or a group).
2. Run `mkb wiki <kb>` (or `mkb render <kb>` for notes only). No recollect, download, or model call.
3. Re-fill summaries only if older videos should get the new tag.

## TikTok data export

In the TikTok app or site, open Settings and choose Download your data, in JSON form. Add an `export` source and run `mkb run <kb>`:

```toml
[[kbs.my-kb.sources]]
id    = "export-favorites"
kind  = "export"
path  = "~/Downloads/user_data_tiktok.json"
lists = ["favorites"]   # or ["liked"], or both
```

`path` may be the JSON file or a ZIP from TikTok. `mkb collect <kb>` discovers only; `mkb run <kb>` also processes.

## Commands

| Command | What it does |
|---|---|
| `mkb run <kb> [--limit N] [--order oldest\|newest]` | collect, process, wiki, and index; resumable. `--order newest` takes the latest posted pending videos first (default `oldest`: discovery order, then key). Process streams each video through download, transcribe, visual, and summary |
| `mkb collect` / `process` | discovery only, or processing only |
| `mkb status [kb]` | counts, last run, recent errors |
| `mkb retry <kb> [--dead] [--gaps]` | requeue failures, or fill missing summary or visuals |
| `mkb reprocess <kb> [--force]` | requeue done items; stale stages re-run from kept media (after a frames change, visual and summary re-run only where the frames changed); `--force` re-extracts everything |
| `mkb wiki` / `render` | recompile the wiki, or rewrite notes from sidecars; both re-resolve tags |
| `mkb index` / `search` / `ask` / `get` | qmd index and retrieval |
| `mkb sql "SELECT …"` | read-only SQL over `manifest.jsonl` (tables `videos`, `hashtags`, `topics`, `tags`, `sources`) and summary `entities` and `claims` |
| `mkb fill pending` / `fill put` | external fill: visuals, summaries, wiki, creator enrichment, syntheses (saved answers and analyses); safe during a run |
| `mkb validate` / `stale` / `refresh-stats` / `state rebuild` | checks and maintenance |
| `mkb doctor` / `config show` / `schema export` / `mcp` | tooling |

## Knowledgebase layout

Each KB is an OKF v0.3 bundle under `project.kbs_dir` (default `kbs/<kb>/`) with `notes/<handle>/<id>.md`, a sidecar `.json` beside each note, `wiki/`, `manifest.jsonl`, and gitignored `media/`. The full tree and the rules are in [docs/layout.md](docs/layout.md). `src/mkb/core/paths.py` enforces them.

Bundles usually live in a separate, private data repo (`project.kbs_dir`). This repo does not list them; `mkb status` shows the KBs your config defines.

## Secrets and privacy

- Put `MKB_OPENROUTER_API_KEY` in `.env` only. It is a `SecretStr`, and logs redact it.
- Hosted calls go to OpenRouter with `provider.zdr = true`. The model is `llm.openrouter_model` (default `anthropic/claude-haiku-5.5`).
- Do not commit media, `.env`, cookies, `state/`, `tmp/`, or `.qmd/`. Videos stay under `<kbs_dir>/<kb>/media/` and are gitignored. pre-commit (gitleaks and a media, cookie, and `.env` filename check) blocks them. `mkb validate` allows media only under `media/`.
- Do not use your main TikTok account's cookies.

## Development

```bash
uv tool install -e ".[linux]"   # or ".[mac]"; this is how you run mkb from a checkout
uv sync --group dev             # pytest, ruff, pyright, pre-commit
uv run pre-commit install
uv run pre-commit run --all-files && uv run pyright && uv run pytest
uv run pytest -m mac            # on the Mac: real MLX models
```

`mkb doctor` import-checks the STT backend. If `stt` is no, reinstall the tool with the matching extra. Do not run `mkb` with `uv run`; a plain `uv run` drops extras.
Tests are offline. They use real ffmpeg, Silero VAD, frame selection, rendering, wiki, validation, and qmd, with fake STT and LLM providers. `MKB_FAKE_PROVIDERS=1 mkb run <kb>` runs the pipeline with those fakes.

## Docs

[docs/](docs/README.md) has the layout, architecture, and runner pages. [skills/run/SKILL.md](skills/run/SKILL.md) is the collection and fill playbook. Contributor rules are in [AGENTS.md](AGENTS.md).
