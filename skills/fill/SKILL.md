# Fill a visual or summary gap

Use this when `llm.vision = "external"` and/or `llm.summarize = false`. Visuals first, then summaries. `mkb fill pending --stage summary` omits items that still have a visual gap.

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

Follow `system` / `user` / `schema` (`VideoSummary`) from the payload; they are the same templates as the in-process summary LLM. Return only schema-valid JSON. The user prompt includes the timeline, so per-slide visuals are already in context.

After a batch, the runner should run `mkb wiki <kb>` and `mkb index <kb>`.
