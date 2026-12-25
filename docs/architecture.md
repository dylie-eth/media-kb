# Architecture (short)

This is a summary of the system as built. Module-level rules live in the scoped `AGENTS.md` files.

## Pipeline

`mkb run <kb>` is collect, then process, then finalize (renames, retags, manifest, indexes, wiki), then index. `pipeline/run.py` is the only module that knows that order.

Process is a streaming pipeline. Each video moves to its next stage as soon as that stage has a free worker. There is no barrier between stages: one video can be in summary while others are still downloading. Each video is committed (note, sidecar, state) as soon as it finishes.

```mermaid
flowchart LR
  queue[(pending items)] -->|admit| dl
  subgraph flow[process: one Flow, bounded hand-off between stages]
    dl[download<br/>1 worker, paced] --> tr[transcribe<br/>audio, VAD, frames, STT<br/>lanes.cpu]
    tr --> vis[visual<br/>observe or keep frames<br/>lanes.net]
    vis --> sum[summary<br/>lanes.net]
  end
  dl -.->|sidecar adopted| sum
  dl -.->|nothing to do| commit
  vis -.->|checkpoint| commit
  sum --> commit[commit: note, sidecar, state<br/>under state/mkb.lock]
  commit --> fin[finalize: wiki, manifest]
  fin --> index[qmd index]
```

- **Stages and workers.** `download` has one worker: one IO thread, spaced by the pacer, watched by the breaker. `transcribe` has `lanes.cpu` workers. `visual` and `summary` have `lanes.net` workers each. The stage limits sit on top of the executors in `runtime/lanes.py`.
- **Backpressure.** Each stage admits at most `workers + lanes.buffer` items. An item takes a slot in the next stage before it releases its slot in the current one. A full stage stalls the stages above it, so downloads cannot run ahead and scratch disk stays bounded. An item is claimed (`processing`) only when the download stage admits it.
- **Limits.** One run claims at most `ratelimit.max_downloads_per_run` items (or `--limit`). `--order newest` claims the latest posted pending items first; the default `oldest` follows discovery order, then key. The pacer gap, the breaker, and `llm.max_usd_per_run` still apply.
- **Source date bounds.** A source's `after` (inclusive) and `before` (exclusive) keep only items whose posted UTC date is in range. Collect applies them to every source kind before items enter state. The date comes from discovery metadata, else the TikTok id; an item with neither is skipped when a bound is set.
- **Error isolation.** An item error becomes that item's outcome (`retry`, `dead`, or `gone`). Other items keep flowing. Run-level errors (config, policy, provider down, breaker, budget) stop the whole flow.
- **Cancellation.** Ctrl-C or SIGTERM cancels every in-flight item. Lane threads drain, `tmp/mkb/` is wiped, and `processing` rows go back to `pending`. Committed notes stay, and every write is atomic.
- **Resume.** When the in-tool summary will run, the visual stage first writes the record with a summary gap (a checkpoint). A restart adopts that sidecar and runs only the summary. Without a checkpoint, a restart reuses the video kept under `media/`.
- **External fill.** With `llm.vision = "external"` or `llm.summarize = false`, the item is committed with a visual or summary gap. `mkb fill` fills it while the run keeps going.

A matching sidecar is adopted instead of re-extracted. If only the summary fingerprint changed, only the summary reruns. If the note is gone but the video is still under `media/`, processing reuses that file. The video stays on disk (gitignored). The item's `tmp/mkb/` workspace is removed as soon as the visual stage is done.

## Frames

`extract/frames.py` keeps one frame per piece of new content: a frame means new content, not new pixels. Nothing is capped or sampled at fixed intervals.

| Step | What happens |
| --- | --- |
| Scan | One ffmpeg decode at `frames.scan_fps` (default 10). Each sample becomes a 144x256 gray picture, compared in 16 px tiles |
| States | A sample is a new state when it differs from every earlier state in 2+ tiles: beyond 6 px of movement, or at all on tiles pixel-still for 0.3 s (overlays). A return to an earlier state (A, B, A) is not a new state |
| Hold | The picture must hold still for 0.3 s, so a hand mid-gesture is not a state. An overlay-only change counts at once, even over motion. Content that never holds still is taken after 1 s, at its biggest overlay change or else its stillest sample; at the end of the video a pending state is taken the same way. Each state is saved as JPEG (long side 1024) from the same decode (a 1 s ring buffer) |
| Content | Only candidate states are judged. A state is kept as a frame if it shows new on-screen text or new colours |
| Text | Local OCR (RapidOCR on `onnxruntime`; models ship in the package) reads each state. Lines under 0.8 confidence or under 3 characters (unless a number) are noise. A line is new unless it matches a line seen before, allowing OCR jitter and different numbers staying different, or every word of it was seen before. A seen line is new again when it appears at least twice as tall: a caption naming what a small bottle label already showed |
| Colours | New colours: 4% of a picture region in colours that region never had in any kept frame, like a new bottle or a new scene |
| Scenes | A sample where half the tiles moved starts a new scene |

A person gesturing or a handheld camera swaying makes states, not frames. Word-by-word captions are new text, so each new caption word keeps a frame.

At the default 10 fps, an on-screen state of 0.4 s or more always becomes a state, at any phase, over a still or panning shot (`tests/test_frames.py`). Benchmarked: 4 and 6 fps miss some 0.5 s states, and 15 fps and native fps miss some 0.4 s states and cost 1.5 to 4 times the CPU.

Vision gets every frame, in batches of `frames.batch` per call. The external visual payload carries the same number as `frames_per_call`. The timeline merges repeated descriptions and on-screen text, so more frames do not mean longer notes.

The frames fingerprint is `frames.VERSION` plus `scan_fps`. The observe fingerprint does not include it: on reprocess, an item whose new frame set is identical (same times and image hashes) keeps its observations and summary. Only items whose frames changed get a visual gap and a new summary.

## Locks

| Lock | Held by | When busy |
| --- | --- | --- |
| `state/mkb.run.lock` | `mkb run` (and `wiki`, `reprocess`), `requeue`, `state rebuild`, for the whole command | Fails at once with `RunActive` |
| `state/mkb.lock` | Each short write: one item's commit or checkpoint, recover, finalize, every `mkb fill put`, `render`, `refresh-stats` | Waits up to `project.lock_timeout_s` (default 300), then `LockTimeout` |

A put during a run waits only for the write in progress. Finalize is one critical section; it is long only when wiki synthesis calls an LLM. Reads that feed a write happen inside the lock, so a put never writes over a newer file.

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
- `llm.vision = "external"` keeps the selected frames (or slideshow images) for `mkb fill`.
- `llm.summarize` (default false) gates the in-process summary LLM. Otherwise the note keeps a summary gap, and `mkb fill put --stage summary` writes the same `VideoSummary` through the same renderer.
- `privacy.local_only = true` forbids hosted calls. Hosted requests always set `provider.zdr = true`.
- The OpenRouter model is `llm.openrouter_model` (default `anthropic/claude-haiku-5.5`). The key lives in `.env` as `MKB_OPENROUTER_API_KEY`.

## Idempotency

A rerun with nothing new must produce zero diff under the KB bundle. `KbWriter` writes only when bytes change and keeps `generated.at` when that timestamp is the only difference. Wiki merges update only `<!-- mkb:… -->` regions.
