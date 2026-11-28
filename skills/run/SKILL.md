# Run a media-kb collection

Playbook for collecting TikTok items into a KB and filling visuals, creator links, summaries, and wiki overviews. Payload schemas and templates live in `skills/fill/SKILL.md`. Do not invent media, transcripts, links, or claims.

Work in batches of 3–5. Prefer `mkb.local.toml` (gitignored) for box overrides; never commit it, `kbs/**/media/`, `state/`, or cookies.

## Setup

From the repo root:

```bash
uv sync --extra linux --group dev   # `--extra mac` on a Mac
uv run mkb doctor
```

Box `mkb.local.toml` (not committed `mkb.toml`):

```toml
[stt]
backend = "faster-whisper"
model   = "small"

[llm]
vision    = "external"
summarize = false
wiki      = "external"            # optional; fill overviews yourself
```

Doctor should show the STT backend, `vision external`, `summarize off`, and wiki target. An OpenRouter key is needed only for hosted roles that are actually on.

## Collect

```bash
uv run mkb init <kb>              # then add sources in mkb.toml or mkb.local.toml
uv run mkb run <kb> --limit 10    # always cap the first run
uv run mkb status <kb>
```

Collector-account cookies only; never the main TikTok account. If TikTok rate-limits or blocks, stop. Do not loop, switch accounts, or add a proxy/VPN. Prefer a home network or `local-files` when collection is the point.

`mkb run` writes the video description/caption and a deterministic creator profile URL (`https://www.tiktok.com/@<handle>`) into the sidecar and note. After a template change, or to backfill those into existing notes from sidecars (no download, no models):

```bash
uv run mkb render <kb>
```

If a note still has no Description, the sidecar caption is missing. Re-list metadata only (`uv run mkb refresh-stats <kb>` — no media download) or, for one URL, `yt-dlp --skip-download -j <url>` and re-process that item. Do not re-download the 74 Reps items to pick up captions that are already in the sidecars.

## Visual fill

```bash
uv run mkb fill pending --kb <kb> --stage visual --json
# For each item: view every frame path; write FrameObservations; then
uv run mkb fill put --kb <kb> --stage visual <video-id> <file.json>
```

Details: `skills/fill/SKILL.md`. Photo posts use each image as a frame (`t` is the slide index). After put, `frames/` is deleted; keep the video and photo-post images.

## Creator enrichment

Do this once per creator in the batch, then reuse it. Skip a creator who already has a filled `<!-- mkb:enrichment -->` region on `wiki/creators/<slug>.md`.

1. Dedup handles in the current visual/summary batch.
2. Open the profile URL from the fill payload (`https://www.tiktok.com/@<handle>`). Use web fetch or the browser. If the page shows a link-in-bio (Beacons, Linktree, Stan, etc.), open that too. Stay on public pages; skip login walls, DMs, and gated files.
3. Capture only what is actually there: spreadsheets (Google Sheets, Notion finds lists), discount codes, seller lists, store links. For each: the URL and a one-line note on what it is. Never invent a sheet, a code, or a count.
4. Record the list on `wiki/creators/<slug>.md` in a region **outside** `<!-- mkb:auto -->` so `mkb wiki` keeps it:

```html
<!-- mkb:enrichment -->
- Beacons: <url> — Google Sheet of finds
- Store: <url> — official shop
<!-- /mkb:enrichment -->
```

If the profile or bio link has nothing useful, write a short "no public links found" region so you do not repeat the work. Light read only; do not scrape the whole site or follow every ad.

## Summary fill

After visuals (and after enrichment for that creator):

```bash
uv run mkb fill pending --kb <kb> --stage summary --json
uv run mkb fill put --kb <kb> --stage summary <video-id> <file.json>
```

The payload includes the caption/description, the profile URL, and any cached `<!-- mkb:enrichment -->` text. Follow `system` / `user` / `schema` (`VideoSummary`). Fold relevant creator resources into the summary (for example: "Creator's Beacons links a Google Sheet of finds: <url>") and into the optional `resources` field (`url`, `note`). Quotes must be verbatim speech. Music-only items have no transcript — summarize from visuals and on-screen text. Do not add links you did not find.

## Wiki fill

```bash
uv run mkb wiki <kb>              # deterministic pages; skips the LLM when wiki=external or no key
uv run mkb fill pending --kb <kb> --stage wiki --json
uv run mkb fill put --kb <kb> --stage wiki <topic-slug> <file.json>
```

`schema` is `Synthesis`. Put validates citations against member videos. Later `mkb wiki` keeps a filled overview while member summaries are unchanged (fingerprint in `x-mkb-wiki`).

## Index and report

```bash
uv run mkb index <kb>
uv run mkb status <kb>
```

Report how many items are done, which stages are still pending, and any enrichments you recorded. Stop on a block or a missing cookie; do not retry in a loop.
