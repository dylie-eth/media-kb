# pipeline

- `run.py` is the only module that orders stages. `Run.process` streams items through `download`, `transcribe`, `visual`, `summary` (a `lanes.Flow`). Each item is committed as soon as it finishes; do not add a barrier or a second scheduler. A new adapter must not add a branch here. Register it in `registry.py` as one `Protocol` implementation and pass `tests/test_contracts.py`.
- Fingerprints used to skip work come from configured provider identities, not from a model that happens to be loaded.
- `tags.py` resolves a record's tags with `KBCfg.tags_for`: the summary's tags when the KB has a vocabulary and the summary has any, else the source seeds. Call `retag` wherever a record is written; never hand-set `VideoRecord.tags`, and never read `summary.tags` for display or counts.
- `fill.py` writes external visuals, summaries, wiki text, and creator enrichment through the same renderers as the in-process path.
- Every write to the bundle or state holds `StateStore.write_lock` for a short section (one commit, one put, finalize). Do the reads that feed the write inside it. `run_lock` is only for whole-run exclusion. Never write `wiki/` or notes around these locks.
