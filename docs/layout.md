# Knowledgebase layout

Each KB is an OKF v0.3 bundle at `<kbs_dir>/<kb>/`. `src/mkb/core/paths.py` names paths inside a bundle. `MediaStore` owns `media/`.

## Where bundles live

The default `project.kbs_dir` is `kbs` in this repo, so a bundle is `kbs/<kb>/`. This repo gitignores `kbs/**/media/` and media suffixes. Notes, wiki pages, and `manifest.jsonl` may be committed here.

To keep KB data in a separate private repo, set `project.kbs_dir` in the user file, `./mkb.toml`, or `./mkb.local.toml`. Relative paths resolve against the directory of the file that set them. `~` is expanded. See the README Config section.

Other paths stay in the project directory (where `mkb.toml` is) unless you override them:

- Run queue: `state/mkb.db` (`project.state_dir`). `state/mkb.run.lock` allows one run at a time; `state/mkb.lock` serializes each short write (see [architecture.md](architecture.md#locks))
- Temporary work: `tmp/` (mkb run scratch is `tmp/mkb/`, wiped at the start and end of a run; other files in `tmp/` stay)
- qmd index: `.qmd/`, one collection per KB that points at the bundle
- Downloads: `<kbs_dir>/<kb>/media/`

In the data repo, use a strict `.gitignore` that tracks notes, wiki pages, and manifests, and excludes media, frames, `state/`, and cookies.

## Tree

```
<kbs_dir>/<kb>/
  index.md                 # bundle root; declares okf_version
  log.md                   # OKF update log, newest date first
  manifest.jsonl           # one ManifestRow per video, sorted by video_id
  notes/
    index.md               # every note, grouped by creator, with counts
    <handle>/
      index.md             # that creator's notes
      <video_id>.md        # the note (type: Video)
      <video_id>.json      # sidecar: the VideoRecord used to regenerate the note
  media/                     # gitignored kept downloads
    <handle>/
      <video_id>.<ext>     # the video (photo posts: <video_id>/…)
  wiki/
    index.md
    rankings.md            # type: Index; most-mentioned entities across creators (kb/rankings.py)
    topics/
      index.md
      <slug>.md            # type: Topic; compiled when 2 or more videos share the topic
    creators/
      index.md
      <handle>.md          # type: Creator; one page per creator, links to notes/<handle>/
    tags/
      index.md
      <tag>.md             # type: Index; notes with the tag (also vocabulary tags with none)
    syntheses/
      index.md
      <YYYY-MM-DD>-<slug>.md   # type: Synthesis; written by you or the ask skill
```

Note frontmatter `tags` holds the curated tags only (see Tags in the README). `VideoRecord.tags` is the one tag list. One function (`KBCfg.tags_for`) computes it: the summary's tags when the KB has a vocabulary and the summary returned any, otherwise the source seeds. Seeds never mix into a tagged summary. The manifest, the `tags` SQL table, search, and `wiki/tags/` pages use the same list. Raw hashtags stay in `x-mkb-media.hashtags`. Tag pages are fully generated, with no human regions.

`wiki/rankings.md` ranks the entities in the summaries, with no LLM. Every `mkb wiki <kb>` refreshes it, `--no-llm` included. Name variants merge, and clones and dupes rank inside their original's row. Each tag page with rankable entities lists its top 10 under "Most mentioned". The rule, the score, and the `[kbs.<kb>.rankings]` knobs are in the README (Rankings).

The notes folder name is a slug-safe handle (lowercase, leading `@` stripped, anything outside `[a-z0-9._-]` dropped). If there is no handle, the folder is the TikTok author id. If there is neither, it is `_unknown`.

Videos live at `media/<handle>/<id>.<ext>` (gitignored) and are reused on a later run, even if the note is gone. Frames and extracted audio stay under `tmp/mkb/` and are deleted once the item's visual stage is done, or when a run recovers. Runner files elsewhere in `tmp/` are left alone. pre-commit blocks staged media files.

## Grouping

Notes are filed under `notes/<handle>/<id>.md` so a creator's videos sit together. qmd can still filter by date through `qmd.metadata.posted_ym`. `notes/index.md` groups by creator and shows a count for each.

A handle can change. Creators are keyed by the stable TikTok author id (`platform_user_id` on the sidecar, `creator_id` on the manifest).

On a run (or `mkb refresh-stats`), if a collected item has a new handle for that id, `relocate_by_uid` moves `notes/<old>/` to `notes/<new>/`, moves `media/<old>/` with it, and moves `wiki/creators/<old>.md` so human text survives. It also patches the sidecar handle. Notes are then re-rendered so wiki links stay valid. A second run with the same handle is a no-op.

## qmd and validation

The collection mask is `index.md,notes/**/*.md,wiki/**/*.md`. `log.md` and `manifest.jsonl` are not search documents.

`mkb validate` checks OKF frontmatter, relative links, citations, qmd metadata, sidecar round-trips, and that media files live only under `media/`.
