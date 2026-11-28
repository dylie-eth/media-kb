# Run a media-kb collection

Playbook for collecting TikTok items into a KB and filling visuals, creator links, summaries, and wiki overviews. Payload schemas and templates live in `skills/fill/SKILL.md`. Do not invent media, transcripts, links, or claims.

Work in batches of 3 to 5. Prefer the user config file or gitignored `mkb.local.toml` for machine overrides (see the README Config section). Never commit `mkb.local.toml`, `kbs/**/media/`, `state/`, or cookies.

## Knowledgebases

One KB per topic or collection. A distinct collection, such as a fitness one, gets its own KB.

Each KB is a bundle under `project.kbs_dir` (default `kbs/<name>/` in this repo), with notes, wiki, media, and `manifest.jsonl`. Sources live under `[kbs.<name>]` in the user file, `./mkb.toml`, or `./mkb.local.toml`. The run queue is `state/mkb.db` under `project.state_dir`, keyed by KB name. qmd has one named collection per KB under `.qmd/` in the working directory. Path details, including how to point `kbs_dir` at a separate data repo, are in `docs/layout.md`.

Add a source to an existing KB when the items belong with that topic and should share wiki pages and search. Create a new KB when the topic is distinct.

Run and fill one KB at a time. `state/mkb.lock` allows only one `mkb` process. Pass the KB name on every command (`mkb run <kb>`, `mkb fill pending --kb <kb>`).

### New collection

If the source is a `tiktok.com/t/` short link, resolve it to the canonical `/@handle/collection/Name-id` URL first.

1. Add the table to `./mkb.toml` or `./mkb.local.toml` (never commit the local file). `mkb init <kb>` writes a starter `./mkb.toml` and creates `project.kbs_dir`, `state/`, and `tmp/`.

```toml
[kbs.fitness]
title       = "Fitness"
description = "Training, programming, and related TikToks."

  [[kbs.fitness.sources]]
  id   = "fitness-collection"
  kind = "collection"
  url  = "https://www.tiktok.com/@handle/collection/Name-id"
```

Tags (see "Tags" in the README):

- The vocabulary is not fixed. Before the first summary fill, draft a starter from the collection names plus a sample of captions and hashtags. A few groups, each with a solid set of broad, reusable tags. Prefer those over a narrow one-off.
- Seed each source with the tags that apply to every item in it (`tags = [...]` on the source). The summary step adds and corrects per video.
- While filling, watch for a video that needs a tag the vocabulary lacks. Do not invent one. Note the gap, then grow `[kbs.<kb>.tags]`, run `mkb wiki <kb>`, and re-fill summaries only if older videos should get the new tag.


2. `mkb doctor`
3. `mkb run <kb> --limit 10` (always cap the first run)
4. Follow the sections below for that KB, then repeat for the next one.

## Setup

Install as in the README, then from the data directory:

```bash
mkb doctor
```

From a git checkout on Linux, use `uv sync --extra linux` (and `--group dev` when developing), then `uv run --no-sync mkb …`. A plain `uv run mkb` re-syncs without the extra and uninstalls faster-whisper. `uv tool install "mkb[linux] @ …"` is not affected. On a Mac, use the `mac` extra the same way. `mkb doctor` must show `stt yes` with the backend actually importable.

Example machine overlay (user file or `./mkb.local.toml`):

```toml
[stt]
backend = "faster-whisper"
model   = "small"

[llm]
vision    = "external"
summarize = false
wiki      = "external"            # optional; fill overviews yourself
```

Doctor should show `stt yes` for the configured backend, `vision external`, `summarize off`, and wiki target. An OpenRouter key is needed only for hosted roles that are actually on.

Runner scratch (fill output, a put lock such as `tmp/<kb>-put.lock`) may live in `tmp/`. Keep it out of `tmp/mkb/`: mkb wipes that tree at the start and end of every run.

## Collect

```bash
mkb run <kb> --limit 10    # always cap the first run
mkb status <kb>
```

Collector-account cookies only; never the main TikTok account. If TikTok rate-limits or blocks, stop. Do not loop, switch accounts, or add a proxy/VPN. Prefer a home network or `local-files` when collection is the point.

`mkb run` writes the video description/caption and a deterministic creator profile URL (`https://www.tiktok.com/@<handle>`) into the sidecar and note. After a template change, or to backfill those into existing notes from sidecars (no download, no models):

```bash
mkb render <kb>
```

If a note still has no Description, the sidecar caption is missing. Re-list metadata only (`mkb refresh-stats <kb>` downloads no media) or, for one URL, `yt-dlp --skip-download -j <url>` and re-process that item. Do not re-download items whose captions are already in the sidecars.

## Visual fill

```bash
mkb fill pending --kb <kb> --stage visual --json
# For each item: view every frame path; write FrameObservations; then
mkb fill put --kb <kb> --stage visual <video-id> <file.json>
```

Details: `skills/fill/SKILL.md`. Photo posts use each image as a frame (`t` is the slide index). After put, `frames/` is deleted; keep the video and photo-post images.

## Creator enrichment

Do this once per creator in the batch, then reuse it. Skip a creator who already has a filled `<!-- mkb:enrichment -->` region on `wiki/creators/<slug>.md`.

Fetch with `curl_cffi` (`impersonate="chrome131"`). It is already in the repo venv through `yt-dlp[default,curl-cffi]`. Sidecar metadata and oEmbed do not include bio fields, so do not rely on them.

Steps:

1. Dedup handles in the current visual or summary batch.
2. GET `https://www.tiktok.com/@<handle>`. Parse the script `__UNIVERSAL_DATA_FOR_REHYDRATION__`, then `__DEFAULT_SCOPE__["webapp.user-detail"].userInfo.user`. Read `.signature` for the bio and `.bioLink.link` for the bio link.
3. If the bio link is a Beacons page, read JSON-LD and HTML hrefs for sheets, codes, and Discord. If a Linktree URL redirects to `linktr.ee/.../status/blocked`, skip it: the account was removed. Stay on public pages. Skip login walls, DMs, and gated files.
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
mkb fill pending --kb <kb> --stage summary --json
mkb fill put --kb <kb> --stage summary <video-id> <file.json>
```

The payload includes the caption, the profile URL, and any cached `<!-- mkb:enrichment -->` text. Follow `system` / `user` / `schema` (`VideoSummary`).

Tags: when the KB has a vocabulary, the prompt lists it and the tags the item's collections seeded, and `schema` limits `tags` to it. Always return `tags` from that vocabulary: keep the seeds that fit, add what they missed, drop what is wrong. A video saved under Recipes can still be breakfast. Do not invent a tag that is not in the vocabulary; note the gap and grow the vocabulary first (edit `[kbs.<kb>.tags]`, `mkb wiki <kb>`, re-fill only videos that should get the new tag). After tags are first added to an already-collected KB, run `mkb wiki <kb>` and `mkb index <kb>`. No recollect.

Fold relevant creator resources into the summary (for example, "Creator's Beacons links a Google Sheet of finds: <url>") and into the optional `resources` field (`url`, `note`). Quotes must be verbatim speech. Music-only items have no transcript. Summarize from visuals and on-screen text. Do not add links you did not find.

## Wiki fill

```bash
mkb wiki <kb>              # deterministic pages; skips the LLM when wiki=external or no key
mkb fill pending --kb <kb> --stage wiki --json
mkb fill put --kb <kb> --stage wiki <topic-slug> <file.json>
```

`schema` is `Synthesis`. Put validates citations against member videos. Later `mkb wiki` keeps a filled overview while member summaries are unchanged (fingerprint in `x-mkb-wiki`).

## Index and report

```bash
mkb index <kb>
mkb status <kb>
```

Report how many items are done, which stages are still pending, and any enrichments you recorded. Stop on a block or a missing cookie; do not retry in a loop.
