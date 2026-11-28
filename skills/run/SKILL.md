# Run a media-kb collection

Playbook for collecting TikTok items into a KB and filling visuals, creator links, summaries, and wiki overviews. Payload schemas and templates live in `skills/fill/SKILL.md`. Do not invent media, transcripts, links, or claims.

Work in batches of 3–5. Prefer `mkb.local.toml` (gitignored) for box overrides; never commit it, `kbs/**/media/`, `state/`, or cookies.

## Knowledgebases

One KB per topic or collection. `reps` stays its own KB. A distinct collection, such as a fitness one, gets a new KB.

Each KB is a bundle under `project.kbs_dir` (default `kbs/<name>/` in this repo), with notes, wiki, media, and `manifest.jsonl`. Sources live under `[kbs.<name>]` in `mkb.toml` or gitignored `mkb.local.toml`. The run queue is `state/mkb.db` in this repo, keyed by KB name. qmd has one named collection per KB under this repo's `.qmd/`. Path details, including how to point `kbs_dir` at a separate data repo, are in `docs/layout.md`.

Add a source to an existing KB when the items belong with that topic and should share wiki pages and search. Create a new KB when the topic is distinct.

Run and fill one KB at a time. `state/mkb.lock` allows only one `mkb` process. Pass the KB name on every command (`mkb run <kb>`, `mkb fill pending --kb <kb>`).

### New collection

On this box, add the KB in `mkb.local.toml`. Do not edit committed `mkb.toml` for a machine-only collection, and do not commit the local file. If the source is a `tiktok.com/t/` short link, resolve it to the canonical `/@handle/collection/Name-id` URL first.

1. `uv run mkb init <kb>`. This creates `project.kbs_dir`, `state/`, and `tmp/` if needed. It leaves an existing `mkb.toml` unchanged.
2. Add the table to `mkb.local.toml`:

```toml
[kbs.fitness]
title       = "Fitness"
description = "Training, programming, and related TikToks."

  [[kbs.fitness.sources]]
  id   = "fitness-collection"
  kind = "collection"
  url  = "https://www.tiktok.com/@handle/collection/Name-id"
```

3. `uv run mkb doctor`
4. `uv run mkb run <kb> --limit 10` (always cap the first run)
5. Follow the Collect, fill, and Index sections below for that KB. Then repeat for the next KB.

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
uv run mkb init <kb>              # then add sources in mkb.local.toml (see New collection)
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

Fetch with `curl_cffi` (`impersonate="chrome131"`). It is already in the repo venv through `yt-dlp[default,curl-cffi]`. Sidecar metadata and oEmbed do not include bio fields, so do not rely on them.

1. Dedup handles in the current visual or summary batch.
2. GET `https://www.tiktok.com/@<handle>`. Parse the script `__UNIVERSAL_DATA_FOR_REHYDRATION__`, then `__DEFAULT_SCOPE__["webapp.user-detail"].userInfo.user`. Read `.signature` for the bio and `.bioLink.link` for the bio link.
3. If the bio link is a Beacons page, read JSON-LD and HTML hrefs for sheets, codes, and Discord. If a Linktree URL redirects to `linktr.ee/.../status/blocked`, skip it. The account was removed. Stay on public pages. Skip login walls, DMs, and gated files.
4. Capture only what is actually there: spreadsheets, discount codes, seller lists, store links. For each, record the URL and a one-line note. Never invent a sheet, a code, or a count.
5. Record the list on `wiki/creators/<slug>.md` in a region **outside** `<!-- mkb:auto -->` so `mkb wiki` keeps it:

```html
<!-- mkb:enrichment -->
- Beacons: <url>. Google Sheet of finds
- Store: <url>. Official shop
<!-- /mkb:enrichment -->
```

If the profile or bio link has nothing useful, write a short "no public links found" region so you do not repeat the work. Light read only. Do not scrape the whole site or follow every ad.

On a captcha or block, record it and move on. Do not use a proxy, a VPN, or account cookies. If `curl_cffi` itself stops working, Browser Use in a throwaway headed Chrome is a last resort, not the box's default Chrome.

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
