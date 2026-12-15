# skills

These skills are the agent interface for ask, aggregate, ingest, and wiki work. Keep each `SKILL.md` short and command-accurate.

- Point at real commands and real paths (`kbs/<kb>/notes/`, `wiki/syntheses/`). Do not restate the root principles.
- Collect and fill follow `skills/run/SKILL.md`. Cap the first run, use collector-account cookies only, and stop on a rate limit or block.
- One KB per topic or collection. The run skill has the checklist for adding one.
- Aggregate: SQL over entities and claims, judgment by the agent, saved with `mkb fill put --stage synthesis`. No ranking logic in code.
- Ask: search, then read full notes, then SQL for counts. Cite `@creator, YYYY-MM-DD, m:ss`. Say what the KB does not cover.
- Do not push a `kb(<kb>):` commit without the operator's approval.

`skills/run` is the collection and fill playbook; `skills/fill` is the visual/summary/wiki payload contract.
