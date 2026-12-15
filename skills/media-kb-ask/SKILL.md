---
name: media-kb-ask
description: Answer questions from a media-kb knowledgebase (TikTok collections turned into OKF markdown). Use when the user asks what saved or collected videos say about something, wants counts or rankings across a KB, or wants a cited summary.
---

# Ask a media KB

1. Pick the KB: `mkb status` lists them. Read `index.md`, then `wiki/index.md`, in the bundle under `project.kbs_dir` (see `docs/layout.md`).
2. Search: `mkb search "<question>" --kb <kb> --json` (hybrid). Narrow with `--creator`, `--topic`, `--hashtag`, `--after YYYY-MM`.
   For structured qmd queries: `qmd query -c <kb> --format json -n 10 $'intent: …\nlex: <exact terms>\nvec: <paraphrase>'`.
3. Read the top wiki page and video notes in full (`mkb get qmd://<kb>/<path>` or open the file). Snippets are leads, not evidence. `mkb ask "<question>"` prints the top documents in full.
4. `rg -n "<exact phrase>"` in the bundle for quotes, product names, numbers, handles.
5. Follow links (topic → creator → videos) and footnotes (→ `sources` → video notes).
6. Counts, rankings, trends: SQL only. `mkb sql "SELECT creator, count(*) FROM videos WHERE kb='<kb>' GROUP BY 1"` (tables: videos, hashtags, topics, tags, sources, entities, claims; filter search with `--tag`). Never estimate counts from search results. For rankings and comparisons across the KB, use `skills/media-kb-aggregate`.
7. Answer: conclusion first; cite every claim as `@creator, YYYY-MM-DD, m:ss — <TikTok URL>`; say what the KB does not cover; flag notes with gaps (`x-mkb-provenance.gaps`).
8. To keep an answer: write it as markdown citing `[^v<video_id>]`, then `mkb fill put --kb <kb> --stage synthesis <YYYY-MM-DD>-<slug> <file.md>` and `mkb validate <kb>` (contract in `skills/fill/SKILL.md`).
