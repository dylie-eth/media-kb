# Running `mkb` on the Grok Bot VM

This box is Linux, shared, and typically CPU-only. Mac remains the default for MLX STT and local vision. Here, STT is faster-whisper (CTranslate2, CPU int8) via the `linux` extra. Vision is `external`: the pipeline keeps scene frames (or every slideshow image) and the runner's subagents caption them. Summaries are filled the same way after visuals.

## Setup

From `/workspace/media-kb`:

```bash
uv sync --extra linux --group dev
npm i -g @tobilu/qmd          # Node >= 22
uv tool install gallery-dl
cp .env.example .env          # add MKB_OPENROUTER_API_KEY only if wiki (or a hosted role) uses openrouter
```

In `mkb.toml` on this box:

```toml
[stt]
backend = "faster-whisper"    # or leave "auto"
model   = "small"             # drop to "base" or "tiny" if RAM is tight

[llm]
vision    = "external"        # runner subagents caption kept frames
summary   = "openrouter"
wiki      = "openrouter"
summarize = false             # runner fills summaries after visuals
```

`uv run mkb doctor` must show the active STT backend, `vision external`, `summarize off`, and (if a hosted role is used) whether the OpenRouter key is set.

## Knowledgebases

KBs live at `/workspace/media-kb/kbs`. Media under `kbs/<kb>/media/` is gitignored. `/workspace` survives box replacement except for directories named `dist`, `build`, `out`, `coverage`, `target`, or a dot-cache such as `.cache` / `.next`. Faster-whisper weights go to `model-cache/` (gitignored, not a dot-cache) so they are not wiped. If that directory is missing after a replacement, the model is downloaded again.

## Run

```bash
uv run mkb init my-kb         # then edit [kbs.my-kb] sources in mkb.toml
uv run mkb run my-kb --limit 10
uv run mkb search "creatine dose" --kb my-kb
```

Local files (`kind = "local-files"`) work without TikTok: videos as `<id>.mp4`, photo posts as `<id>/` folders (images + optional audio). After a run with `vision = "external"` and `summarize = false`, notes keep visual and summary gaps and stay `done`. Photo-post images stay under `media/<handle>/<id>/`; extracted video frames live in `media/<handle>/<id>/frames/` until visual fill, then are deleted. The video file itself is kept.

## Fill loop (runner subagents)

Visuals first, then summaries. `pending --stage summary` skips items that still have a visual gap.

```bash
uv run mkb fill pending --kb my-kb --stage visual --json > /tmp/visuals.json
# For each item (batch 3–5 in parallel): follow skills/fill/SKILL.md;
# view each frame path with your image tool; write FrameObservations JSON, then:
uv run mkb fill put --kb my-kb --stage visual <video-id> /tmp/<id>-visual.json

uv run mkb fill pending --kb my-kb --stage summary --json > /tmp/summaries.json
# Same batching: write VideoSummary JSON, then:
uv run mkb fill put --kb my-kb --stage summary <video-id> /tmp/<id>-summary.json
uv run mkb wiki my-kb && uv run mkb index my-kb
```

`pending` embeds the system prompt, user prompt, and schema from the same Jinja templates the LLM path uses. Visual pending also lists frame paths and timestamps. `put` validates against the same model and re-renders the note. After a batch, recompile the wiki and the search index.

## TikTok from this IP

Downloads from a datacenter address may be blocked or rate-limited. Try at most one or two public items; do not loop. Use collector-account cookies only, never the main account. Prefer `local-files` or a run on a home network when collection matters.
