# pipeline

- `run.py` is the only module that orders stages. A new adapter must not add a branch here. Register it in `registry.py` as one `Protocol` implementation and pass `tests/test_contracts.py`.
- Fingerprints used to skip work come from configured provider identities, not from a model that happens to be loaded.
- `tags.py` resolves a record's tags (config seeds + summary tags). Call `retag` wherever a record is written; never hand-set `VideoRecord.tags`.
- `fill.py` writes external visuals, summaries, and wiki text through the same renderers as the in-process path.
