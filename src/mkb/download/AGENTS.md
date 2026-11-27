# download

Downloaded videos are kept at `kbs/<kb>/media/<handle>/<id>.<ext>` (gitignored). Frames and extracted audio stay under `tmp/` and are deleted after the note is written. Before a download, the pipeline reuses a kept file if one exists.

- Do not log cookies, signed CDN URLs, or comment text.
- gallery-dl is a subprocess for photo posts and for videos yt-dlp cannot extract. Still GPL, still not a Python import.
- A local file source is copied into `media/` so a later run can reuse it even if the source path is gone. `KbWriter` still refuses a media suffix in note or wiki writes.
