"""Most-mentioned entities across a KB, deterministic (no LLM). Feeds wiki/rankings.md and tag pages.

Names merge by `name_key` (case, accents, punctuation, `&`), then by spacing ("PB Fit" and "PBfit").
Then a key of 2+ words that is the ending of longer keys joins the most-mentioned of them ("Pacific
Chill" -> "Louis Vuitton Pacific Chill"). A clone (`Entity.inspired_by`, or `RankingCfg.clones`) ranks
inside its original's group.

Score: for each distinct creator in a group, 0.5 ** (age / half_life_days) * (1 + 0.5 * verdict), summed.
age is days from the creator's latest mention to the KB's newest video. verdict is the sign of the
creator's summed per-video verdicts: `Entity.sentiment` when set, else a small word list over the claims
and key points that name this entity and no other. Ties break on creators, videos, latest mention, then name.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from mkb.core.models import Creator, Entity, RankingCfg, VideoRecord

_POSITIVE = re.compile(
    r"\b(best|favou?rites?|recommend\w*|loves?|loved|must[- ]have|underrated|amazing|excellent|great|"
    r"perfect|worth it|top pick|go-to|staple)\b"
)
_NEGATIVE = re.compile(
    r"\b(avoid\w*|overrated|overpriced|worst|weak|bad|disappoint\w*|skip|waste|poor|"
    r"not (?:\w+ )?(?:good|great|worth\w*|recommend\w*|amazing)|(?:don't|do not) buy)\b"
)
_VERDICT = {"positive": 1, "mixed": 0, "negative": -1}


def name_key(name: str) -> str:
    """Comparable form of an entity name: ASCII, lowercase, `&` as `and`, punctuation as spaces."""
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    text = re.sub(r"['`]", "", text.replace("&", " and "))
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text).split())


def claim_verdict(text: str) -> int:
    """+1, 0, or -1 from the word lists. Negative phrases are removed before positives are counted."""
    low = text.lower().replace("\u2019", "'")
    neg = len(_NEGATIVE.findall(low))
    pos = len(_POSITIVE.findall(_NEGATIVE.sub(" ", low)))
    return (pos > neg) - (neg > pos)


def _sign(n: int) -> int:
    return (n > 0) - (n < 0)


def _endings(key: str) -> list[str]:
    """The key and its endings of 2+ words: how a claim may name the entity."""
    words = key.split()
    return [" ".join(words[i:]) for i in range(len(words) - 1)] or [key]


@dataclass(frozen=True)
class Mention:
    key: str  # merged name key (variants resolved)
    group: str  # key of the original when this is a clone, else key
    name: str  # as written in the summary
    record: VideoRecord
    verdict: int  # -1, 0, +1


@dataclass(frozen=True)
class Mentions:
    """Every rankable mention in a KB, names and clones resolved over all of its records."""

    items: tuple[Mention, ...]
    spelled: Mapping[str, Counter[str]]  # key -> spellings seen
    newest: date  # recency is measured back from the KB's newest video
    half_life_days: float


@dataclass(frozen=True)
class Variant:
    name: str
    creators: int
    videos: int


@dataclass(frozen=True)
class Ranked:
    name: str
    score: float
    also_named: tuple[str, ...]
    clones: tuple[Variant, ...]
    mentions: tuple[Mention, ...]  # one per (video, name), newest first
    creators: tuple[Creator, ...]  # newest mention first
    first: date
    latest: date
    positive: int  # creators whose net verdict is positive
    negative: int
    tags: tuple[tuple[str, int], ...]  # most frequent first

    @property
    def videos(self) -> int:
        return len({m.record.key for m in self.mentions})


def _text_verdicts(rec: VideoRecord, keys: Collection[str]) -> dict[str, int]:
    """key -> summed word-list verdict of the claims and key points that name that entity and no other."""
    s = rec.summary
    texts = [*(c.text for c in s.claims), *(p.text for p in s.key_points)] if s else []
    out: dict[str, int] = defaultdict(int)
    for t in texts:
        padded = f" {name_key(t)} "
        named = [k for k in keys if any(f" {n} " in padded for n in _endings(k))]
        if len(named) == 1:
            out[named[0]] += claim_verdict(t)
    return out


def _merge_spacing(keys: Iterable[str], counts: Mapping[str, int]) -> dict[str, str]:
    """key -> the most-mentioned key that differs from it only in spaces ("pb fit" -> "pbfit")."""
    by_compact: dict[str, list[str]] = defaultdict(list)
    for k in sorted(set(keys)):
        by_compact[k.replace(" ", "")].append(k)
    return {k: min(ks, key=lambda o: (-counts.get(o, 0), o)) for ks in by_compact.values() for k in ks}


def _merge_endings(keys: Iterable[str], counts: Mapping[str, int]) -> dict[str, str]:
    """key -> merged key: a key of 2+ words that ends longer keys joins the most-mentioned of them."""
    pool = sorted(set(keys))
    ends: dict[str, list[str]] = defaultdict(list)
    for o in pool:
        for e in _endings(o)[1:]:
            ends[e].append(o)
    to = {k: min(ends[k], key=lambda o: (-counts.get(o, 0), -len(o), o)) if ends.get(k) else k for k in pool}
    for k in pool:  # follow chains to the longest name
        while to[to[k]] != to[k]:
            to[k] = to[to[k]]
    return to


def _roots(votes: Mapping[str, Counter[str]], fixed: Mapping[str, str]) -> dict[str, str]:
    """clone key -> original key: config wins, else the most-voted original; chains end at the root."""
    parent = {k: c.most_common(1)[0][0] for k, c in sorted(votes.items())} | dict(fixed)
    parent = {k: v for k, v in parent.items() if k != v}

    def root(k: str) -> str:
        seen = {k}
        while k in parent and parent[k] not in seen:
            k = parent[k]
            seen.add(k)
        return k

    return {k: root(k) for k in parent}


def mentions(records: Sequence[VideoRecord], cfg: RankingCfg) -> Mentions:
    aliases = {name_key(a): name_key(b) for a, b in cfg.aliases.items()}
    raw: list[tuple[str, str, VideoRecord, int]] = []
    inspired: list[tuple[str, str, str]] = []  # (clone key, original key, original name)
    for r in records:
        found: dict[str, Entity] = {}
        for e in r.summary.entities if r.summary else ():
            key = name_key(e.name)
            if e.kind in cfg.kinds and key:
                found.setdefault(aliases.get(key, key), e)
        from_text = _text_verdicts(r, found)
        for key, e in found.items():
            verdict = _VERDICT[e.sentiment] if e.sentiment else _sign(from_text.get(key, 0))
            raw.append((key, e.name, r, verdict))
            if e.inspired_by and (orig := name_key(e.inspired_by)):
                inspired.append((key, aliases.get(orig, orig), e.inspired_by))
    counts = Counter(k for k, *_ in raw)
    fixed = {name_key(a): name_key(b) for a, b in cfg.clones.items()}
    pool = [*counts, *(o for _, o, _ in inspired), *fixed, *fixed.values()]
    spaced = _merge_spacing(pool, counts)
    spaced_counts = Counter({spaced[k]: 0 for k in pool})
    for k, n in counts.items():
        spaced_counts[spaced[k]] += n
    ends = _merge_endings(spaced.values(), spaced_counts)
    merged = {k: ends[spaced[k]] for k in pool}
    votes: dict[str, Counter[str]] = defaultdict(Counter)
    for c, o, _ in inspired:
        if merged[c] != merged[o]:
            votes[merged[c]][merged[o]] += 1
    roots = _roots(votes, {merged[a]: merged[b] for a, b in fixed.items() if merged[a] != merged[b]})
    spelled: dict[str, Counter[str]] = defaultdict(Counter)
    items: list[Mention] = []
    for k, name, r, v in raw:
        spelled[merged[k]][name] += 1
        items.append(Mention(merged[k], roots.get(merged[k], merged[k]), name, r, v))
    unmentioned = [(o, name) for _, o, name in inspired] + [
        (name_key(n), n) for n in (*cfg.clones, *cfg.clones.values())
    ]
    for key, name in unmentioned:  # an original never mentioned by itself still gets a name
        spelled[merged[key]][name] += 0
    newest = max((r.attribution.posted_at.date() for r in records), default=date.min)
    return Mentions(tuple(items), spelled, newest, cfg.half_life_days)


def rank(m: Mentions, within: Collection[str] | None = None) -> list[Ranked]:
    """Ranked groups, best first. `within` limits mentions to those video keys (tag pages)."""
    groups: dict[str, list[Mention]] = defaultdict(list)
    for x in m.items:
        if within is None or x.record.key in within:
            groups[x.group].append(x)
    out = [_group(head, ms, m) for head, ms in groups.items()]
    return sorted(out, key=lambda g: (-g.score, -len(g.creators), -g.videos, -g.latest.toordinal(), g.name))


def _display(key: str, spelled: Counter[str]) -> str:
    """Most-used spelling of the full name, else of any merged variant."""
    return min(spelled, key=lambda n: (name_key(n) != key, -spelled[n], n))


def _group(head: str, ms: list[Mention], m: Mentions) -> Ranked:
    ms = sorted(ms, key=lambda x: (x.record.attribution.posted_at, x.record.key, x.key), reverse=True)
    by_creator: dict[str, list[Mention]] = defaultdict(list)
    for x in ms:
        by_creator[x.record.attribution.creator.slug].append(x)
    score = 0.0
    net: dict[str, int] = {}
    for slug, cm in by_creator.items():
        age = (m.newest - cm[0].record.attribution.posted_at.date()).days
        net[slug] = _sign(sum(x.verdict for x in cm))
        score += 0.5 ** (age / m.half_life_days) * (1 + 0.5 * net[slug])
    clones: list[Variant] = []
    for key in sorted({x.key for x in ms} - {head}):
        cm = [x for x in ms if x.key == key]
        creators = {x.record.attribution.creator.slug for x in cm}
        clones.append(Variant(_display(key, m.spelled[key]), len(creators), len({x.record.key for x in cm})))
    clones.sort(key=lambda v: (-v.creators, -v.videos, v.name))
    name = _display(head, m.spelled[head])
    records = {x.record.key: x.record for x in ms}.values()
    tags = Counter(t for r in records for t in r.tags)
    dates = [x.record.attribution.posted_at.date() for x in ms]
    return Ranked(
        name=name,
        score=round(score, 2),
        also_named=tuple(sorted(n for n, c in m.spelled[head].items() if c and n != name)),
        clones=tuple(clones),
        mentions=tuple(ms),
        creators=tuple(cm[0].record.attribution.creator for cm in by_creator.values()),
        first=min(dates),
        latest=max(dates),
        positive=sum(1 for v in net.values() if v > 0),
        negative=sum(1 for v in net.values() if v < 0),
        tags=tuple(sorted(tags.items(), key=lambda kv: (-kv[1], kv[0]))),
    )


def _cell(text: str) -> str:
    return text.replace("|", "\\|")


def _verdicts(g: Ranked) -> str:
    return f"+{g.positive} / -{g.negative}"


def rankings_md(m: Mentions, ranked: Sequence[Ranked], cfg: RankingCfg) -> str:
    """Body of wiki/rankings.md (inside the mkb:auto region). Links are relative to wiki/."""
    if not ranked:
        return f"*Nothing to rank yet: no {', '.join(cfg.kinds)} entities in the summaries.*"
    top = ranked[: cfg.top]
    lines = [
        f"Most-mentioned {', '.join(cfg.kinds)} entities as of {m.newest.isoformat()}: top {len(top)} of "
        f"{len(ranked)}. Score adds, per distinct creator, 0.5 ^ (days since their latest mention / "
        f"{cfg.half_life_days:g}) x (1 + 0.5 x verdict), where verdict is +1, 0, or -1 from the summaries. "
        "Clones and dupes rank inside their original's row. Verdicts count creators: positive / negative.",
        "",
        "| # | Name | Score | Creators | Videos | Latest | Verdicts | Tags |",
        "|---:|---|---:|---:|---:|---|---|---|",
    ]
    for i, g in enumerate(top, 1):
        name = g.name + (f" (+ {', '.join(c.name for c in g.clones)})" if g.clones else "")
        tags = ", ".join(t for t, _ in g.tags[:3])
        lines.append(
            f"| {i} | {_cell(name)} | {g.score:.2f} | {len(g.creators)} | {g.videos} "
            f"| {g.latest.isoformat()} | {_verdicts(g)} | {tags} |"
        )
    for i, g in enumerate(top, 1):
        lines += ["", f"## {i}. {g.name}", ""]
        lines.append(
            f"{len(g.creators)} creators, {g.videos} videos, first {g.first.isoformat()}, latest "
            f"{g.latest.isoformat()}. Verdicts {_verdicts(g)}."
        )
        if g.also_named:
            lines.append(f"Also named: {', '.join(g.also_named)}.")
        if g.clones:
            parts = [f"{c.name} ({c.creators} creators, {c.videos} videos)" for c in g.clones]
            lines.append(f"Clones and dupes: {', '.join(parts)}.")
        if g.tags:
            lines.append(f"Tags: {', '.join(f'{t} ({n})' for t, n in g.tags)}.")
        handles = [f"[{c.handle}](creators/{c.slug}.md)" for c in g.creators]
        lines += [f"Creators: {', '.join(handles)}.", ""]
        for x in g.mentions:
            a = x.record.attribution
            title = x.record.summary.title if x.record.summary else a.video_id
            note = f"- {a.posted_at.date().isoformat()} [{a.creator.handle}](creators/{a.creator.slug}.md) "
            note += f"[{title}](../{x.record.note_relpath()})"
            if x.key != x.group:
                note += f" (as {x.name})"
            lines.append(note + {1: " (+)", -1: " (-)", 0: ""}[x.verdict])
    return "\n".join(lines)


def tag_rankings_md(ranked: Sequence[Ranked], limit: int = 10) -> str:
    """The "Most mentioned" section of a tag page. Links are relative to wiki/tags/."""
    rows = [
        f"{i}. {g.name}{f' (+ {len(g.clones)} clones)' if g.clones else ''} - {len(g.creators)} creators, "
        f"{g.videos} videos, latest {g.latest.isoformat()}"
        for i, g in enumerate(ranked[:limit], 1)
    ]
    return "## Most mentioned\n\nSee [all rankings](../rankings.md).\n\n" + "\n".join(rows)
