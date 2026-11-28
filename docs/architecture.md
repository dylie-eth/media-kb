# Architecture (short)

This is a summary of the system as built. Module-level rules live in the scoped `AGENTS.md` files.

## Pipeline

`mkb run <kb>` is collect → process → wiki → index. Process, for each video, is: download (or reuse `media/<handle>/<id>.<ext>`) → speech gate → transcript (captions or STT) → scenes and frames → vision → timeline → summary → note and sidecar. `pipeline/run.py` is the only module that knows that order.

A matching sidecar is adopted instead of re-extracted. If only the summary fingerprint changed, only the summary reruns. If the note is gone but the video is still under `media/`, processing reuses that file. The video stays on disk (gitignored); the `tmp/` workspace is still removed after the note is written.

## States

Six statuses, with allowed transitions in `core/status.py`: `pending`, `processing`, `done`, `retry`, `dead`, `gone`. Run-level errors (config, policy, provider down, breaker, budget) abort the run. Item-level errors become `retry` or `dead`. In-flight items return to `pending` on a clean stop.

## Privacy and providers

Providers are chosen at the config and registry boundary (`stt.backend`, `llm.vision` / `summary` / `wiki`). `llm.vision = "external"` keeps scene frames (or slideshow images) for `mkb fill`. Defaults are MLX STT and vision on the Mac, faster-whisper (CPU int8) on Linux, and OpenRouter with zero data retention (or local) for summaries and wiki. `llm.summarize` (default false) gates the in-process summary LLM; otherwise the note keeps a summary gap and `mkb fill put --stage summary` writes the same `VideoSummary` through the same renderer. A new adapter is one module, one row in `pipeline/registry.py`, and a passing contract test.

`privacy.local_only = true` forbids hosted calls. Hosted requests always set `provider.zdr = true`. The OpenRouter model is `llm.openrouter_model` (default `anthropic/claude-haiku-5.5`). The OpenRouter key lives in `.env` as `MKB_OPENROUTER_API_KEY`.

## Idempotency

A rerun with nothing new must produce zero diff under the KB bundle. `KbWriter` writes only when bytes change and keeps `generated.at` when that timestamp is the only difference. Wiki merges update only `<!-- mkb:… -->` regions.
