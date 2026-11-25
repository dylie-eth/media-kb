# collectors

Discovery only: metadata in, `Discovered` out. No downloads, no files under `kbs/` or `tmp/`.

- Parse yt-dlp, gallery-dl, and export JSON at this boundary. Downstream code trusts `Discovered`.
- `liked` and `saved` need `network.cookies_file` from the account that owns those lists. That must be a dedicated collector account, never the main TikTok account.
- gallery-dl stays a subprocess (GPL). Do not import it as a Python dependency.
- Be polite: collectors honour `ratelimit` and must not lower the defaults.
