# acquire

Finds items and fetches their media. One module per tool (`ytdlp.py`, `gallerydl.py`, `export.py`, `local.py`). A module holds that tool's collector, downloader, or both.

- Collectors return metadata only (`Discovered`). They write no downloads and no files under `kbs/` or `tmp/`. Parse yt-dlp, gallery-dl, and export JSON here. Downstream code trusts `Discovered`.
- Downloaders ask `MediaStore` for a kept file at `media/<handle>/<id>.<ext>`, or fetch one and keep it there (gitignored). A local file source is copied into `media/`.
- `liked` and `saved` need `network.cookies_file` from the account that owns those lists. Use a dedicated collector account, never the main TikTok account.
- gallery-dl stays a subprocess (GPL). Do not import it. It also fetches photo posts and videos yt-dlp cannot extract.
- Honour `ratelimit` and never lower its defaults. Do not log cookies, signed CDN URLs, or comment text.
