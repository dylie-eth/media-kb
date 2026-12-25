# Running `mkb` on a Linux CPU VM

This box is Linux, shared, and typically CPU-only. Mac remains the default for MLX STT and local vision.

Here, STT is faster-whisper (CTranslate2, CPU int8) via the `linux` extra. Vision is `external`: the pipeline keeps the selected frames (or every slideshow image) and the runner's subagents caption them. Summaries are filled the same way after visuals.

## Setup

Install with `uv tool install "mkb[linux] @ git+https://github.com/dylie-eth/media-kb@main"`. From a checkout, `uv tool install -e ".[linux]"`. Then from the data directory:

```bash
npm i -g @tobilu/qmd          # Node >= 22
uv tool install gallery-dl
# add MKB_OPENROUTER_API_KEY in .env only if a hosted role is used
```

Config locations and precedence are in the README Config section. Typical box overrides go in `~/.config/mkb/mkb.toml` or gitignored `./mkb.local.toml`:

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

`mkb doctor` must show `stt yes` with the backend actually importable, `vision external`, `summarize off`, and (if a hosted role is used) whether the OpenRouter key is set.

## Knowledgebases

Bundles live under `project.kbs_dir` (default `kbs/` in this repo). To use a separate data repo, set `project.kbs_dir` (README Config). Details are in `docs/layout.md`.

On an ephemeral VM, keep model weights in `model-cache/` (gitignored, not a dot-cache). Directories named `dist`, `build`, `out`, `coverage`, `target`, or a dot-cache such as `.cache` or `.next` may be wiped on a reset. If `model-cache/` is missing after a reset, the model is downloaded again.

## Run

```bash
mkb init my-kb         # starter ./mkb.toml; checklist in skills/run/SKILL.md
mkb run my-kb --limit 10
mkb run my-kb --limit 10 --order newest   # latest posted pending videos first
mkb search "creatine dose" --kb my-kb
```

A source can limit discovery to a posted-date range with `after` (inclusive) and `before` (exclusive), for example to split one collection into a 2026+ KB and a pre-2026 KB. Bounds do not remove items already discovered; see "Source date bounds" in the README for pruning them.

Local files (`kind = "local-files"`) work without TikTok: videos as `<id>.mp4`, photo posts as `<id>/` folders (images + optional audio).

After a run with `vision = "external"` and `summarize = false`, notes keep visual and summary gaps and stay `done`. Photo-post images stay under `media/<handle>/<id>/`. Extracted video frames live in `media/<handle>/<id>/frames/` until visual fill, then are deleted. The video file itself is kept.

## Fill loop (runner subagents)

Follow `skills/run/SKILL.md` (collection, visuals, creator enrichment, summaries, wiki, safety). Payload schemas are in `skills/fill/SKILL.md`. Visuals first, then enrich each creator once, then summaries, then wiki.

```bash
mkb render my-kb   # backfill description + profile URL from sidecars after a template change; also re-resolves tags
mkb fill pending --kb my-kb --stage visual --json
mkb fill pending --kb my-kb --stage summary --json
mkb wiki my-kb
mkb fill pending --kb my-kb --stage wiki --json
mkb index my-kb
```

## Reprocess after a frames change

A new `frames.VERSION` or `frames.scan_fps` makes every video's frames stale. Reprocess re-extracts frames from kept media (no download, transcripts reused). Items whose frame set changed get a visual gap; the rest keep their observations and summary.

```bash
mkb stale <kb>                      # frames stale on every item
mkb reprocess <kb> --no-index       # frames only; visual gap where the frame set changed
mkb fill pending --kb <kb> --stage visual --json    # then summary, as in the fill loop
mkb wiki <kb> && mkb index <kb>
```

Until those fills land, changed notes have no visuals or summary. Push the data repo after the fills. A video missing from `media/` is downloaded again, paced, with collector cookies.

## TikTok from this IP

Downloads from a datacenter address may be blocked or rate-limited. Try at most one or two public items; do not loop. Use collector-account cookies only, never the main account. Prefer `local-files` or a run on a home network when collection matters.
