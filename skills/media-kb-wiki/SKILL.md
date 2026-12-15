---
name: media-kb-wiki
description: Compile or improve the wiki layer (topics, creators, syntheses) of a media-kb knowledgebase. Use after new videos are added, when the user asks for a topic overview, or when topic pages look duplicated or thin.
---

# Maintain the compiled wiki

1. `mkb wiki <kb>` regenerates deterministic regions and re-synthesizes topic pages whose member videos changed. `--no-llm` refreshes for free.
2. Hand improvements go outside `<!-- mkb:… -->` regions (for example under "## My notes"); code never touches that text.
3. Analyses and saved answers go through `mkb fill put --stage synthesis` (see `skills/media-kb-aggregate`); `mkb wiki` keeps them and lists them in `wiki/index.md`.
4. Merge duplicate topics by deprecating the weaker page (`status: deprecated`, `superseded_by: <path>`), never by deleting it.
5. Syntheses cite only member videos, with footnote labels equal to `sources[].id` (`v<video_id>`).
6. `mkb validate <kb>` must pass (citations, links, OKF rules).
