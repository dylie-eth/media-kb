# extract

Speech, scenes, frames, captions, and the summary/observe prompts.

- The VAD gate decides whether STT runs. Set `transcript.speech_s` from the gate, not from a later guess.
- Frames live in the workspace and are deleted with it. What persists is `observations` in the sidecar, so a later summary can rerun without a download.
- Prompt files in `prompts/` are part of the stage fingerprint. A prompt change must rerun only that stage.
- `onnxruntime`, `mlx*`, and scene-detection imports stay in this package.
