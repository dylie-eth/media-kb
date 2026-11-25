# llm

One OpenAI-compatible client serves OpenRouter and the local `mlx_vlm.server`.

- Hosted calls set `provider.zdr = true`. `privacy.local_only` must fail the run before any hosted request is sent.
- The API key is a `SecretStr`. The log redaction filter must keep it out of every line.
- Parse model output into a Pydantic model at this boundary. Repair once, then raise `ValidationFailed`.
- Check `llm.max_usd_per_run` before every paid call, not only at dispatch.
