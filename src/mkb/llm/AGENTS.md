# llm

One OpenAI-compatible client serves OpenRouter and the local `mlx_vlm.server`.

- Hosted calls use `llm.openrouter_model` (default `anthropic/claude-haiku-5.5`) and always set `provider.zdr = true` and `data_collection=deny`. `privacy.local_only` must fail the run before any hosted request is sent.
- The API key is a `SecretStr`. The log redaction filter (`runtime/progress.py`) must keep it out of every line.
- Parse model output into a Pydantic model at this boundary. Repair once, then raise `ValidationFailed`.
- Check `llm.max_usd_per_run` before every paid call, not only at dispatch.
