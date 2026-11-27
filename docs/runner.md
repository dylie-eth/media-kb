# Running `mkb` on the Grok Bot VM

This box is Linux, shared, and typically CPU-only. Mac remains the default for MLX STT and local vision. Here, STT is faster-whisper (CTranslate2, CPU int8) via the `linux` extra, and vision goes through OpenRouter when a key is present.

## Setup

From `/workspace/media-kb`:

```bash
uv sync --extra linux --group dev
npm i -g @tobilu/qmd          # Node >= 22
uv tool install gallery-dl
cp .env.example .env          # add MKB_OPENROUTER_API_KEY for vision / wiki / optional summaries
```

In `mkb.toml` on this box:

```toml
[stt]
backend = "faster-whisper"    # or leave "auto"
model   = "small"             # drop to "base" or "tiny" if RAM is tight

[llm]
vision    = "openrouter"      # frames leave the box; ZDR is always on
summary   = "openrouter"
wiki      = "openrouter"
summarize = false             # the runner fills summaries via subagents
```

`uv run mkb doctor` must show the active STT backend, `summarize off`, and (if a hosted role is used) whether the OpenRouter key is set.

## Knowledgebases

KBs live at `/workspace/media-kb/kbs`. Media under `kbs/<kb>/media/` is gitignored. `/workspace` survives box replacement except for directories named `dist`, `build`, `out`, `coverage`, `target`, or a dot-cache such as `.cache` / `.next`. Faster-whisper weights go to `model-cache/` (gitignored, not a dot-cache) so they are not wiped. If that directory is missing after a replacement, the model is downloaded again.

## Run

```bash
uv run mkb init my-kb         # then edit [kbs.my-kb] sources in mkb.toml
uv run mkb run my-kb --limit 10
uv run mkb search "creatine dose" --kb my-kb
```

Local files (`kind = "local-files"`) work without TikTok. After a run with `llm.summarize = false`, notes have a marked empty Summary region and a `summary` gap; items stay `done`.

## Summaries loop (runner subagents)

```bash
uv run mkb summaries pending --kb my-kb --json > /tmp/pending.json
# For each item (batch 3–5 in parallel): follow skills/summarize/SKILL.md;
# write one VideoSummary JSON file, then:
uv run mkb summaries put --kb my-kb <video-id> /tmp/<id>.json
uv run mkb wiki my-kb && uv run mkb index my-kb
```

`pending` embeds the system prompt, the user prompt, and the `VideoSummary` schema from the same templates the API path uses. `put` validates against that model and renders the note through the same renderer. After a batch, recompile the wiki and the search index.

## TikTok from this IP

Downloads from a datacenter address may be blocked or rate-limited. Try at most one or two public items; do not loop. Use collector-account cookies only, never the main account. Prefer `local-files` or a run on a home network when collection matters.
