# search

qmd is the search index. The SQLite catalog is a read-only projection of `manifest.jsonl` for `mkb sql`.

- The collection mask is `QMD_MASK` in `mkb.paths` (`index.md`, `notes/**/*.md`, `wiki/**/*.md`). `log.md` and the manifest are not search documents.
- Empty or nested values in `qmd.metadata` drop a note from filtered search. Keep the projection flat and omit empties.
- Multiple metadata filters must be wrapped in `{"operator":"and","operands":[…]}` (`filter_json`).
- `.qmd/` is git-ignored. After a layout change, delete `.qmd/` and run `mkb index` so the collection mask is recreated.
- `PRAGMA query_only` stays on for the catalog. Do not give SQL a write path.
