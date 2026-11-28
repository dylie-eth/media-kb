# Architecture (short)

This is a summary of the system as built. Module-level rules live in the scoped `AGENTS.md` files.

## Pipeline

`mkb run <kb>` is collect, then process, then wiki, then index. `pipeline/run.py` is the only module that knows that order.

```mermaid
flowchart LR
  collect[collect] --> process[process]
  process --> media[download or reuse]
  media --> vad[speech gate]
  vad -->|speech| stt[transcript]
  vad -->|silence| skip[skip STT]
  media --> frames[scenes and frames]
  frames --> vis[vision]
  stt --> tl[timeline]
  skip --> tl
  vis --> tl
  tl --> sum[summary]
  sum --> note[note and sidecar]
  note --> wiki[wiki]
  note --> index[qmd index]
```

A matching sidecar is adopted instead of re-extracted. If only the summary fingerprint changed, only the summary reruns. If the note is gone but the video is still under `media/`, processing reuses that file. The video stays on disk (gitignored). The `tmp/mkb/` workspace is still removed after the note is written.

## States

Six statuses, with allowed transitions in `core/status.py`. Run-level errors (config, policy, provider down, breaker, budget) abort the run. Item-level errors become `retry` or `dead`. In-flight items return to `pending` on a clean stop.

```mermaid
stateDiagram-v2
  [*] --> pending
  pending --> processing
  processing --> done
  processing --> retry
  processing --> dead
  processing --> gone
  processing --> pending: interrupted
  retry --> pending
  retry --> dead
  done --> pending
  dead --> pending
```

## Privacy and providers

Providers are chosen at the config and registry boundary (`stt.backend`, `llm.vision` / `summary` / `wiki`). A new adapter is one module, one row in `pipeline/registry.py`, and a passing contract test.

- Defaults: MLX STT and vision on the Mac, faster-whisper (CPU int8) on Linux, OpenRouter with zero data retention (or local) for summaries and wiki.
- `llm.vision = "external"` keeps scene frames (or slideshow images) for `mkb fill`.
- `llm.summarize` (default false) gates the in-process summary LLM. Otherwise the note keeps a summary gap, and `mkb fill put --stage summary` writes the same `VideoSummary` through the same renderer.
- `privacy.local_only = true` forbids hosted calls. Hosted requests always set `provider.zdr = true`.
- The OpenRouter model is `llm.openrouter_model` (default `anthropic/claude-haiku-5.5`). The key lives in `.env` as `MKB_OPENROUTER_API_KEY`.

## Idempotency

A rerun with nothing new must produce zero diff under the KB bundle. `KbWriter` writes only when bytes change and keeps `generated.at` when that timestamp is the only difference. Wiki merges update only `<!-- mkb:… -->` regions.
