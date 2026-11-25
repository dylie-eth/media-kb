# Knowledgebase layout

Each KB is an OKF v0.3 bundle at `kbs/<kb>/`. `src/mkb/paths.py` is the code that names these paths.

## Tree

```
kbs/<kb>/
  index.md                 # bundle root; declares okf_version
  log.md                   # OKF update log, newest date first
  manifest.jsonl           # one ManifestRow per video, sorted by video_id
  notes/
    index.md               # every note, grouped by month
    YYYY/
      <video_id>.md        # the note (type: Video)
      <video_id>.json      # sidecar: the VideoRecord used to regenerate the note
  wiki/
    index.md
    topics/
      index.md
      <slug>.md            # type: Topic; compiled when 2 or more videos share the topic
    creators/
      index.md
      <slug>.md            # type: Creator; one page for every creator
    syntheses/
      index.md
      <YYYY-MM-DD>-<slug>.md   # type: Synthesis; written by you or the ask skill
```

Year folders do not have their own `index.md`. `notes/index.md` already groups by month.

## Why year, not creator

Notes are filed under `notes/YYYY/<id>.md`, not `notes/<handle>/`. A creator handle can change. The posted year cannot: it comes from `posted_at`, and if metadata lacks that, from the TikTok id (`id >> 32`). Files are named by the stable video id. qmd already filters by creator through `qmd.metadata.creator`, and `wiki/creators/` groups the same videos for browsing.

Sidecars sit next to their notes so a note and its facts stay a pair. A separate `meta/` folder would split that pair without helping search (qmd indexes only `*.md`).

`wiki/entities/` is not created yet. `Entity` is an allowed OKF type when a future compiler needs it.

## qmd and validation

The collection mask is `index.md,notes/**/*.md,wiki/**/*.md`. `log.md` and `manifest.jsonl` are not search documents.

`mkb validate` checks OKF frontmatter, relative links, citations, qmd metadata, sidecar round-trips, and the absence of media.

## Migration

Bundles that still have a `videos/` folder are renamed to `notes/` on the next command that reads or writes the bundle (`migrate_videos_dir`). If a qmd collection was added under the old mask, delete `.qmd/` and run `mkb index`.
