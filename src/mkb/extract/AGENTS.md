# extract

Speech, scenes, frames, captions, and the summary/observe prompts.

- The VAD gate decides whether STT runs. Set `transcript.speech_s` from the gate, not from a later guess.
- Frames live in the workspace and are deleted with it. With `llm.vision = "external"` they are kept under `media/` until `mkb fill` writes the visuals. What persists is `observations` in the sidecar, so a later summary can rerun without a download.
- Prompt files in `prompts/` are part of the stage fingerprint. A prompt change must rerun only that stage.
- Exception: `summary_entities.md.j2` and `summary_tags.md.j2` are appended blocks outside `prompt_sha`. They guide optional fields, which must not mark existing summaries stale.
- `onnxruntime`, `mlx*`, and scene-detection imports stay in this package.
