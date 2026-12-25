# tests

Default tests are offline and must stay that way. `-m mac` and `-m live` are opt-in.

- `pytest` runs in parallel (`-n auto`, pytest-xdist). Use `-n0` to debug one test serially.
- RapidOCR is stubbed to read no text, so pipeline tests stay fast. Mark a test `@pytest.mark.ocr` only when real OCR is the behavior under test.

- Contract tests run every real adapter and its fake through the same `Protocol` checks. New adapters hook in here, not in the pipeline.
- End-to-end tests use real ffmpeg, Silero VAD, frame selection, rendering, wiki, validation, and qmd. STT and LLM are fakes (`mkb.testing.fakes`).
- Assert what a user can observe: files under the KB, status counts, byte-identical reruns. Do not assert internal call graphs unless the behavior is the skip/retry contract.
- Never put a real-looking key, cookie, or token in a fixture as a single literal. Build test strings by concatenation so gitleaks does not fire.
- Snapshot tests (`syrupy`) are the note-text contract. A change in note wording needs an intentional snapshot update.
