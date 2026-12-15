# Fill a visual, summary, wiki, or creator enrichment gap

The collection playbook is `skills/run/SKILL.md`. This skill is the payload contract.

- Keep fill output in `tmp/`, but not under `tmp/mkb/` (mkb wipes that tree on every run).
- Fill visual, then summary, on each item as soon as it is ready; collection may still be running.
- `mkb fill pending --stage summary` omits items that still have a visual gap. Wiki comes after a batch.
- Validate each put against this payload's `schema` before writing.
- `mkb fill put` holds `state/mkb.lock` and waits for it, so puts are safe in parallel and during a run. Do not add your own lock.
- After a batch, confirm `mkb fill pending` is 0.

## Visuals

```bash
mkb fill pending --kb <kb> --stage visual --json
```

The payload is the single source of truth: `system` and each item's `user` come from `observe_system.md.j2` / `observe_user.md.j2` (the same templates as the in-process VLM). `schema` is `FrameObservations`. Each item lists `frames` with `t`, `scene`, and a `path` on disk.

View the frames in groups of the payload's `frames_per_call`, in order. There is one frame per distinct visual state, so a long video can have hundreds. Describe every one, and keep near-identical frames short (the timeline merges repeats).

For each frame, view the image at `path` with your image-reading tool. Return only a JSON object `{ "frames": [ ... ] }` with one entry per input frame, in order: `t` and `scene` copied from the list, `description` (one factual sentence), `on_screen_text` (verbatim overlay blocks, or empty). No markdown fences.

```bash
mkb fill put --kb <kb> --stage visual <video-id> <file.json>
```

`put` aligns times to the stored frames, renders the note, and deletes extracted `frames/` (photo-post images and the video file stay).

A photo post is the same path: each slide is a frame, `t` is the slide index.

## Summaries

After visuals for that item:

```bash
mkb fill pending --kb <kb> --stage summary --json
mkb fill put --kb <kb> --stage summary <video-id> <file.json>
```

Follow `system` / `user` / `schema` (`VideoSummary`) from the payload; they are the same templates as the in-process summary LLM. Return only schema-valid JSON, and check verbatim quotes against the timeline before put. If the KB has a tag vocabulary, the prompt lists it with the tags the item's collections seeded, and `schema` limits `tags` to it. Return every tag that genuinely applies, and none outside the vocabulary. Your tags replace the seeds: repeat a seed that fits, add a tag the collections missed, leave out a wrong one. Do not invent a tag. Log a missing tag as `video_id` plus the suggestion so the vocabulary can grow (see `skills/run/SKILL.md`). `put` rejects tags outside the vocabulary. The user prompt includes the timeline, caption, creator profile URL, and any creator enrichment (`creator_enrichment`). Put relevant found links from it in `resources` (`url`, `note`) and in the prose.

Entities feed the `entities` table of `mkb sql` and the analyses in `skills/media-kb-aggregate`. For each entity, set `sentiment` (`positive`, `mixed`, `negative`) only when the creator gives a verdict on it, else null. When the video presents an entity as a clone, dupe, or alternative of another, set `inspired_by` to that entity's name and list that entity too. Use the full name once per video ("Louis Vuitton Pacific Chill", not "Pacific Chill").

## Creator enrichment

```bash
mkb fill put --kb <kb> --stage enrichment <creator-slug> <file.md>
```

The file is a short markdown list of links found on the creator's public profile (see `skills/run/SKILL.md`). It must not contain HTML comments. mkb sets the `<!-- mkb:enrichment -->` region of `wiki/creators/<slug>.md`, creating the page if the run has not compiled it yet. Summary payloads for that creator include it as `creator_enrichment`. Never edit `wiki/` by hand.

## Wiki

```bash
mkb fill pending --kb <kb> --stage wiki --json
mkb fill put --kb <kb> --stage wiki <topic-slug> <file.json>
```

`schema` is `Synthesis`. After a batch, run `mkb wiki <kb>` and `mkb index <kb>` (see `skills/run/SKILL.md`).

## Synthesis (saved answers and analyses)

```bash
mkb fill put --kb <kb> --stage synthesis <slug> <file.md>
```

Markdown, not JSON. Frontmatter may set only `title`, `description`, and `tags` (vocabulary tags); the title may instead be the first `# ` line. Cite videos as `[^v<video_id>]`, at least one, all in the KB. mkb writes `wiki/syntheses/<slug>.md` with `type: Synthesis`, one `sources` entry per cited video, `updated`, and any missing footnote definitions. The same slug replaces the page. `mkb wiki` never rewrites it and lists it in `wiki/index.md`. `skills/media-kb-aggregate` shows how to build one from `mkb sql`.
