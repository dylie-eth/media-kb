# Knowledgebase layout

Each KB is an OKF v0.3 bundle at `<kbs_dir>/<kb>/`. `src/mkb/paths.py` names paths inside a bundle. `MediaStore` owns `media/`.

## Where bundles live

The default `project.kbs_dir` is `kbs` in this repo, so a bundle is `kbs/<kb>/`. This repo gitignores `kbs/**/media/` and media suffixes. Notes, wiki pages, and `manifest.jsonl` may be committed here.

To keep KB data in a separate private repo, set `project.kbs_dir` in `mkb.toml` or gitignored `mkb.local.toml` to that checkout. A relative path is resolved from the working directory you run `mkb` in (the tool repo root). An absolute path also works. `mkb` does not expand `~` in `kbs_dir`.

The run queue stays at `state/mkb.db` in this repo (`project.state_dir`). Temporary work stays under `tmp/`. The qmd index stays in this repo's `.qmd/`, with one collection per KB that points at the bundle. Downloads stay at `<kbs_dir>/<kb>/media/`.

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
    topics/
      index.md
      <slug>.md            # type: Topic; compiled when 2 or more videos share the topic
    creators/
      index.md
      <handle>.md          # type: Creator; one page per creator, links to notes/<handle>/
    syntheses/
      index.md
      <YYYY-MM-DD>-<slug>.md   # type: Synthesis; written by you or the ask skill
```

The notes folder name is a slug-safe handle (lowercase, leading `@` stripped, anything outside `[a-z0-9._-]` dropped). If there is no handle, the folder is the TikTok author id. If there is neither, it is `_unknown`.

Videos live at `media/<handle>/<id>.<ext>` (gitignored) and are reused on a later run, even if the note is gone. Frames and extracted audio stay under `tmp/` and are deleted after the note is written. `scripts/guard.py` blocks a media file that is tracked or staged.

## Grouping

Notes are filed under `notes/<handle>/<id>.md` so a creator's videos sit together. qmd can still filter by date through `qmd.metadata.posted_ym`. `notes/index.md` groups by creator and shows a count for each.

A handle can change. Creators are keyed by the stable TikTok author id (`platform_user_id` on the sidecar, `creator_id` on the manifest). On a run (or `mkb refresh-stats`), if a collected item has a new handle for that id, `relocate_by_uid` moves `notes/<old>/` to `notes/<new>/`, moves `media/<old>/` with it, moves `wiki/creators/<old>.md` so human text survives, and patches the sidecar handle. Notes are then re-rendered so wiki links stay valid. A second run with the same handle is a no-op.

## qmd and validation

The collection mask is `index.md,notes/**/*.md,wiki/**/*.md`. `log.md` and `manifest.jsonl` are not search documents.

`mkb validate` checks OKF frontmatter, relative links, citations, qmd metadata, sidecar round-trips, and that media files live only under `media/`.
