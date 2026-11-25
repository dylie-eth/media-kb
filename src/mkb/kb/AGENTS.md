# kb

Notes, wiki, manifest, indexes, and `validate`. `mkb.paths` is the source of truth for bundle paths.

- Notes live at `notes/YYYY/<id>.md` with the sidecar beside them. Year comes from `posted_at`. Do not group files by handle.
- `KbWriter` is the only writer of `kbs/`. Writes are atomic and skip a file whose bytes would not change (`generated.at` is kept when it is the only difference).
- Wiki code writes only inside `<!-- mkb:… -->` regions. Text outside those regions is the human's.
- A synthesis may cite only member videos. `CheckedSynthesis` and `validate_bundle` both enforce this.
- Links are relative markdown, never `[[wikilinks]]`. `mkb validate` is the OKF, citation, and no-media gate.
- A leftover `videos/` directory is renamed to `notes/` by `migrate_videos_dir`. After that, re-run `mkb index` if an old qmd collection still uses the previous mask.
