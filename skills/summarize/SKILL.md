# Summarize one media-kb note

Use this when filling a summary gap for a video that already has a transcript and (optionally) visuals.

## Input

Run `mkb summaries pending --kb <kb> --json`. The payload is the single source of truth:

- `system` and each item's `user` are rendered from `src/mkb/extract/prompts/summary_system.md.j2` and `summary_user.md.j2` — the same templates the in-process LLM path uses. Follow them; do not invent a second prompt.
- `schema` is `VideoSummary.model_json_schema()`.
- Each item has `key`, `video_id`, `note_path`, `sidecar_path`, and `user`. The sidecar is the transcript and timeline source.

## Output

Return only a JSON object that validates as `VideoSummary` (no markdown fences, no commentary). Then the runner writes it with:

```bash
mkb summaries put --kb <kb> <video-id> <file.json>
```

`put` validates against the same model (including timeline timestamps and verbatim quotes) and renders the note through the same renderer as the LLM path. If validation fails, fix the JSON and call `put` again; do not hand-edit the note.

After a batch, the runner should run `mkb wiki <kb>` and `mkb index <kb>`.
