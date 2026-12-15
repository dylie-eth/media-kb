---
name: media-kb-aggregate
description: Build a cited analysis page across a whole media-kb KB (most recommended, rankings, comparisons, per-tag top lists) from `mkb sql` over summary entities and claims, and save it to the wiki with `mkb fill put --stage synthesis`. Use when the user asks what is most recommended, best, most mentioned, or how products or places compare across creators.
---

# Aggregate a KB into an analysis page

mkb has no ranking code. You query, judge, and write; mkb validates and stores the page.

## 1. Query

`mkb sql --kb <kb> "…"` (add `--json` to parse). Tables, all with `kb` and `key` (the video):

- `videos`: `creator`, `posted_at`, `title`, `note_path`, `video_id`, `url`, stats
- `entities`: `name`, `entity_kind` (person, organization, product, place, work, concept), `sentiment` (positive, mixed, negative, or null), `inspired_by` (the original, for a clone, dupe, or alternative)
- `claims`: `text`, `claim_kind` (fact, advice, opinion, prediction), `hedged`, `at_s`
- `tags`, `topics`, `hashtags`, `sources`: one row per value

Older summaries have null `sentiment` and `inspired_by`. Read the claims and the notes for those.

Name variants and clones. List candidates, then decide which names are one thing:

```sql
-- a short name that ends a longer one ("Pacific Chill" / "Louis Vuitton Pacific Chill")
SELECT DISTINCT a.name AS short, b.name AS long FROM entities a JOIN entities b
  ON a.kb = b.kb AND a.entity_kind = b.entity_kind AND lower(b.name) LIKE '% ' || lower(a.name)
WHERE a.kb = '<kb>';
-- clones the summaries recorded
SELECT name, inspired_by, count(*) AS n FROM entities WHERE kb = '<kb>' AND inspired_by IS NOT NULL GROUP BY 1, 2;
```

Ranking. Put your merges in `alias` (lowercase name, group name). Clones you group with their original go there too. The score sums, per distinct creator, 0.5^(days since their latest mention / 365), so recent creators count more:

```sql
WITH alias(name, grp) AS (VALUES ('pacific chill', 'louis vuitton pacific chill'),
                                 ('rayhaan pacific', 'louis vuitton pacific chill')),
m AS (
  SELECT coalesce(a.grp, lower(e.name)) AS grp, e.name, e.sentiment, v.creator, v.video_id,
         date(v.posted_at) AS day
  FROM entities e JOIN videos v USING (kb, key) LEFT JOIN alias a ON a.name = lower(e.name)
  WHERE e.kb = '<kb>' AND e.entity_kind = 'product'
),
per_creator AS (
  SELECT grp, creator, max(day) AS last_day,
         sum(sentiment IS 'positive') AS pos, sum(sentiment IS 'negative') AS neg
  FROM m GROUP BY grp, creator
)
SELECT grp, count(*) AS creators, max(last_day) AS latest, sum(pos > neg) AS praised, sum(neg > pos) AS panned,
       round(sum(power(0.5, (julianday((SELECT max(day) FROM m)) - julianday(last_day)) / 365.0)), 2) AS score
FROM per_creator GROUP BY grp ORDER BY score DESC, creators DESC LIMIT 30;
```

Then pull the evidence for each row you keep:

```sql
SELECT v.video_id, v.creator, date(v.posted_at), v.title FROM entities e JOIN videos v USING (kb, key)
WHERE e.kb = '<kb>' AND lower(e.name) IN ('louis vuitton pacific chill', 'rayhaan pacific') ORDER BY v.posted_at DESC;
SELECT v.creator, date(v.posted_at), c.text FROM claims c JOIN videos v USING (kb, key)
WHERE c.kb = '<kb>' AND c.text LIKE '%Pacific Chill%';
```

Variations: add `JOIN tags t USING (kb, key) WHERE t.tag = '<tag>'` for a per-tag list. Use `entity_kind = 'organization'` or `'place'` for brands or restaurants. Filter `day >= '<date>'` for "recently". For a comparison, select two groups side by side.

## 2. Judge

- The SQL is a starting order, not the answer. Read the claims and the top notes (`notes/<handle>/<id>.md`) before you call a row praised or panned. Example: "so close that the original may not be worth buying" praises the clone.
- Merge variants and clones only when the summaries or notes support it. Say in the page which clones you grouped.
- Drop rows that only appear in link lists or as a comparison reference, or label them as such.

## 3. Write

Markdown with optional frontmatter `title`, `description`, `tags` (from the KB vocabulary). Or put the title on the first `# ` line. Cite every row with `[^v<video_id>]`. mkb adds `sources`, `type: Synthesis`, `updated`, and footnote definitions you leave out.

```markdown
---
title: Most recommended fragrances
description: Ranked by distinct creators, recent mentions first, with verdicts from the notes.
---
Method: <one paragraph: kinds, merges, score, date range>.

| # | Fragrance (clones grouped) | Creators | Latest | Verdict | Evidence |
|---:|---|---:|---|---|---|
| 1 | Louis Vuitton Pacific Chill (+ Rayhaan Pacific) | 11 | 2025-11-19 | praised | best clone pick[^v7…] |
```

## 4. Save

```bash
mkb fill put --kb <kb> --stage synthesis <slug> <file.md>   # writes wiki/syntheses/<slug>.md
mkb validate <kb>
```

Use a stable slug (`most-recommended`, `top-<tag>`) so a rerun replaces the page. `mkb wiki` keeps it and lists it in `wiki/index.md` and `wiki/syntheses/index.md`. Keep the draft in `tmp/`, not `tmp/mkb/`.

Refresh after new summaries are filled: rerun the queries, update the page, and put it again.
