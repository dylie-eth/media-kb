# kb

Notes, wiki, manifest, indexes, and `validate`. `mkb.core.paths` is the source of truth for bundle paths.

- Notes live at `notes/<handle>/<id>.md` with the sidecar beside them. The folder is a slug-safe handle, or the TikTok author id, or `_unknown`.
- Note `tags` are the curated tags only (`VideoRecord.tags`, resolved by `pipeline/tags.py`). Frontmatter, the manifest, tag pages under `wiki/tags/` (fully generated) and counts all read `VideoRecord.tags`, never `summary.tags`.
- `manifest.jsonl` goes through `core.fsutil.jsonl_dumps` / `jsonl_lines`: split on `\n` only, U+2028/U+2029/U+0085 escaped on write. Never use `str.splitlines()` on JSONL.
- Creators are keyed by `platform_user_id` (manifest `creator_id`). A handle change on a run moves `notes/<old>/`, `media/<old>/`, and `wiki/creators/<old>.md` (`relocate_by_uid`); a second run is a no-op. Re-render so links stay valid.
- `MediaStore` owns `media/<handle>/<id>.<ext>` (gitignored). `KbWriter` writes notes, wiki, and the manifest, and still refuses a media suffix.
- `KbWriter` writes are atomic and skip a file whose bytes would not change (`generated.at` is kept when it is the only difference).
- Wiki code writes only inside `<!-- mkb:… -->` regions. Text outside those regions is the human's. Each creator page links to that creator's notes folder.
- `<!-- mkb:enrichment -->` on a creator page is written only by `mkb fill put --stage enrichment` (`set_region`). `mkb wiki` keeps it.
- A topic synthesis may cite only member videos. `CheckedSynthesis` and `validate_bundle` both enforce this.
- `wiki/syntheses/<slug>.md` pages are agent-written through `synthesis_page` (`mkb fill put --stage synthesis`), which owns their frontmatter. `mkb wiki` never rewrites them; it lists them in `wiki/index.md` and `wiki/syntheses/index.md`. Rankings and other analyses live there, never as code.
- Links are relative markdown, never `[[wikilinks]]`. `mkb validate` is the OKF, citation, and media-placement gate (media only under `media/`).
