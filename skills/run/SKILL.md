# Run a media-kb collection

Playbook for collecting TikTok items into a KB and filling visuals, creator links, summaries, and wiki overviews. Payload schemas and templates live in `skills/fill/SKILL.md`. Do not invent media, transcripts, links, or claims.

Prefer the user config file or gitignored `mkb.local.toml` for machine overrides (see the README Config section). `mkb` finds the project `mkb.toml` from any subdirectory. A worker that runs elsewhere (another dir, a script) sets `MKB_CONFIG=/path/to/mkb.toml` or passes `--config`. If a command says `unknown KB` or `no wiki topic`, read the `config loaded:` list in the error first. Never commit `mkb.local.toml`, `kbs/**/media/`, `state/`, or cookies.

## Knowledgebases

One KB per topic or collection. A distinct collection, such as a fitness one, gets its own KB.

Each KB is a bundle under `project.kbs_dir` (default `kbs/<name>/` in this repo), with notes, wiki, media, and `manifest.jsonl`. Sources live under `[kbs.<name>]` in the user file, `./mkb.toml`, or `./mkb.local.toml`. The run queue is `state/mkb.db` under `project.state_dir`, keyed by KB name. qmd has one named collection per KB under `.qmd/` in the project directory. Path details, including how to point `kbs_dir` at a separate data repo, are in `docs/layout.md`.

Add a source to an existing KB when the items belong with that topic and should share wiki pages and search. Create a new KB when the topic is distinct.

Run one KB at a time. Only one `mkb run` (or `mkb wiki`, `reprocess`) runs at once; a second fails with `RunActive`. Every `mkb fill put` waits for the run's current short write, then goes in, so you can fill while a run is going. Pass the KB name on every command. Fill an item as soon as it is ready, even while the run is still downloading others; see Overlap collect and fill.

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

Tags (see "Tags" in the README): set up the vocabulary before the first summary fill. Draft a starter from the collection names plus a sample of captions and hashtags. A few groups, each with a solid set of broad, reusable tags. Prefer those over a narrow one-off. Seed each source with the tags that apply to every item in it (`tags = [...]` on the source). The summary step adds and corrects per video.

2. `mkb doctor`
3. `mkb run <kb> --limit 10` (always cap the first run)
4. Follow the sections below for that KB, then repeat for the next one.

## Setup

Install as in the README, then from the data directory:

```bash
mkb doctor
```

From a git checkout, install with `uv tool install -e ".[linux]"` (or `".[mac]"`). Do not run `mkb` with `uv run`; a plain `uv run` drops extras. `mkb doctor` must show `stt yes` with the backend actually importable.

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

Runner scratch (fill output) may live in `tmp/`. Keep it out of `tmp/mkb/`: mkb wipes that tree at the start and end of every run.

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

## Overlap collect and fill

Do not wait for the whole run to finish. `mkb run` commits each video as soon as it is through its stages, so it shows up in `mkb fill pending` while others are still downloading. Fill visual, then summary, for that item.

On a large KB (hundreds of videos):

- Shard pending items across N workers with `int(video_id) % N`.
- Each worker writes to a private output dir under `tmp/` (not under `tmp/mkb/`).
- Puts need no extra lock: `mkb fill put` holds `state/mkb.lock` and waits for it (up to `project.lock_timeout_s`).
- When `ratelimit.max_downloads_per_run` ends a run, one worker restarts `mkb run`. A second start fails with `RunActive`; that is fine.

Validate each put against the payload schema (and verbatim quotes for summaries) before you put it. After the batch, run `mkb fill pending` again and confirm it is 0.

## Visual fill

```bash
mkb fill pending --kb <kb> --stage visual --json
# For each item: view every frame path; write FrameObservations; then
mkb fill put --kb <kb> --stage visual <video-id> <file.json>
```

Details: `skills/fill/SKILL.md`. Photo posts use each image as a frame (`t` is the slide index). After put, `frames/` is deleted; keep the video and photo-post images.

A long or fast-cut video can have hundreds of frames: one per piece of new content (a new overlay, text or object), never capped. View them in groups of the payload's `frames_per_call` and describe every one. After a frames change (new `frames.VERSION` or `frames.scan_fps`), follow "Reprocess after a frames change" in `docs/runner.md`.

## Creator enrichment

Do this once per creator, before that creator's summaries. Skip a creator whose summary payload already has `creator_enrichment`. Put the result right away; summary payloads for that creator then include it.

Fetch with `curl_cffi` (`impersonate="chrome131"`). It is already in the repo venv through `yt-dlp[default,curl-cffi]`. Sidecar metadata and oEmbed do not include bio fields, so do not rely on them.

Steps:

1. Dedup handles in the current visual or summary batch.
2. GET `https://www.tiktok.com/@<handle>`. Parse the script `__UNIVERSAL_DATA_FOR_REHYDRATION__`, then `__DEFAULT_SCOPE__["webapp.user-detail"].userInfo.user`. Read `.signature` for the bio and `.bioLink.link` for the bio link.
3. If the bio link is a Beacons page, read JSON-LD and HTML hrefs for sheets, codes, and Discord. If a Linktree URL redirects to `linktr.ee/.../status/blocked`, skip it: the account was removed. Stay on public pages. Skip login walls, DMs, and gated files.
4. Capture only what is actually there: spreadsheets, discount codes, seller lists, store links. For each, write the URL and a one-line note. Never invent a sheet, a code, or a count.
5. Write the list to a markdown file and put it. This works during a run:

```bash
mkb fill put --kb <kb> --stage enrichment <creator-slug> <file.md>
```

```markdown
- Beacons: <url>. Google Sheet of finds
- Store: <url>. Official shop
```

mkb writes it to the `<!-- mkb:enrichment -->` region of `wiki/creators/<slug>.md` (creating the page if needed), and `mkb wiki` keeps it. Do not edit `wiki/` by hand. `<creator-slug>` is the notes folder name (`notes/<slug>/`).

If the profile or bio link has nothing useful, put that as one line so you do not repeat the work. Light read only. Do not scrape the whole site or follow every ad.

On a captcha or block, record it and move on. Do not use a proxy, a VPN, or account cookies. If `curl_cffi` itself stops working, Browser Use in a throwaway headed Chrome is a last resort, not the box's default Chrome.

## Summary fill

After visuals for that item (and after that creator's enrichment is put). Do not wait for the rest of the run.

```bash
mkb fill pending --kb <kb> --stage summary --json
mkb fill put --kb <kb> --stage summary <video-id> <file.json>
```

The payload includes the caption, the profile URL, and the creator's enrichment text (`creator_enrichment`). Follow `system` / `user` / `schema` (`VideoSummary`). Validate the JSON against the schema before put. Quotes must be verbatim speech.

Tags, when the KB has a vocabulary:

- The prompt lists the vocabulary and the source seeds; `schema` limits `tags` to it.
- Return every tag that genuinely applies, and none outside the vocabulary. Your tags become the note's tags: repeat a seed that fits (a seed you leave out is dropped), add what the seeds missed. Do not invent a tag.
- Log a missing tag as `video_id` plus the suggested tag, then grow `[kbs.<kb>.tags]`, run `mkb wiki <kb>`, and re-fill only videos that should get the new tag.
- After tags are first added to an already-collected KB, run `mkb wiki <kb>` and `mkb index <kb>`. No recollect.

Fold relevant creator resources from `creator_enrichment` into the summary (for example, "Creator's Beacons links a Google Sheet of finds: <url>") and into the optional `resources` field (`url`, `note`). Music-only items have no transcript. Summarize from visuals and on-screen text. Do not add links you did not find.

## Wiki fill

```bash
mkb wiki <kb>              # deterministic pages; skips the LLM when wiki=external or no key
mkb fill pending --kb <kb> --stage wiki --json
mkb fill put --kb <kb> --stage wiki <topic-slug> <file.json>
```

`schema` is `Synthesis`. Put validates citations against member videos. Later `mkb wiki` keeps a filled overview while member summaries are unchanged (fingerprint in `x-mkb-wiki`).

## Analyses

Cross-KB answers (most recommended, rankings, comparisons, per-tag top lists) are on demand: follow `skills/media-kb-aggregate/SKILL.md` and save with `mkb fill put --stage synthesis`. After a batch of new summaries, rerun any analysis the operator keeps (same slug).

## Index and report

```bash
mkb index <kb>
mkb status <kb>
mkb fill pending --kb <kb> --stage visual --json
mkb fill pending --kb <kb> --stage summary --json
```

Re-check that pending is 0 for visual and summary. Report how many items are done, any remaining gaps, logged tag suggestions, and enrichments you recorded. Stop on a block or a missing cookie; do not retry in a loop.
