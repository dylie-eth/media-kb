# Fill a visual, summary, or wiki gap

The collection playbook (setup, enrichment, wiki, safety) is `skills/run/SKILL.md`. This skill is the payload contract. Keep fill output and put locks in `tmp/`, but not under `tmp/mkb/` (mkb wipes that tree on every run). Visuals first, then summaries, then wiki. `mkb fill pending --stage summary` omits items that still have a visual gap.

## Visuals

```bash
mkb fill pending --kb <kb> --stage visual --json
```

The payload is the single source of truth: `system` and each item's `user` come from `observe_system.md.j2` / `observe_user.md.j2` (the same templates as the in-process VLM). `schema` is `FrameObservations`. Each item lists `frames` with `t`, `scene`, and a `path` on disk.

For each frame, view the image at `path` with your image-reading tool. Return only a JSON object `{ "frames": [ ... ] }` with one entry per input frame, in order: `t` and `scene` copied from the list, `description` (one factual sentence), `on_screen_text` (verbatim overlay blocks, or empty). No markdown fences.

```bash
mkb fill put --kb <kb> --stage visual <video-id> <file.json>
```

`put` aligns times to the stored frames, renders the note, and deletes extracted `frames/` (photo-post images and the video file stay).

A photo post is the same path: each slide is a frame, `t` is the slide index.

## Summaries

After visuals are in:

```bash
mkb fill pending --kb <kb> --stage summary --json
mkb fill put --kb <kb> --stage summary <video-id> <file.json>
```

Follow `system` / `user` / `schema` (`VideoSummary`) from the payload; they are the same templates as the in-process summary LLM. Return only schema-valid JSON. If the KB has a tag vocabulary, the prompt lists it with the tags the item's collections seeded, and `schema` limits `tags` to it. Return `tags` for each group that applies. Add a tag the collections missed, correct a wrong one, and keep the seed when it fits. Do not invent a tag that is not in the vocabulary; note the gap so the vocabulary can grow (see `skills/run/SKILL.md`). `put` rejects tags outside the vocabulary. The user prompt includes the timeline, caption, creator profile URL, and any cached creator enrichment. Put relevant found links in `resources` (`url`, `note`) and in the prose. Quotes must be verbatim speech.

## Wiki

```bash
mkb fill pending --kb <kb> --stage wiki --json
mkb fill put --kb <kb> --stage wiki <topic-slug> <file.json>
```

`schema` is `Synthesis`. After a batch, run `mkb wiki <kb>` and `mkb index <kb>` (see `skills/run/SKILL.md`).
