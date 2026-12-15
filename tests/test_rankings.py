"""wiki/rankings.md: name variants merge, clones join their original, creators and recency order rows."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from mkb.core.config import Secrets, Settings
from mkb.core.models import Claim, Entity, KbSnapshot, RankingCfg, VideoRecord
from mkb.core.types import EntityKind, Sentiment
from mkb.kb.rankings import mentions, name_key, rank
from mkb.kb.render import render_note, render_sidecar
from mkb.kb.validate import validate_bundle
from mkb.kb.wiki import MkbCompiler
from mkb.kb.write import KbWriter
from tests.records import T0, record, summary

CFG = RankingCfg()
_ids = iter(range(10**6))


def ent(
    name: str,
    kind: EntityKind = "product",
    sentiment: Sentiment | None = None,
    inspired_by: str | None = None,
) -> Entity:
    return Entity(name=name, kind=kind, sentiment=sentiment, inspired_by=inspired_by)


def rec(
    handle: str, day: str, *entities: Entity, claims: tuple[str, ...] = (), tags: tuple[str, ...] = ()
) -> VideoRecord:
    s = summary().model_copy(
        update={
            "entities": entities,
            "claims": tuple(Claim(text=t, at=0.0, kind="opinion", hedged=False) for t in claims),
        }
    )
    r = record(f"74300000000{next(_ids):08d}", handle, summary=s)
    posted = datetime.fromisoformat(day).replace(tzinfo=UTC)
    return r.model_copy(
        update={"attribution": r.attribution.model_copy(update={"posted_at": posted}), "tags": tags}
    )


def ranked(records: list[VideoRecord], cfg: RankingCfg = CFG) -> list[tuple[str, int, int]]:
    return [(g.name, len(g.creators), g.videos) for g in rank(mentions(records, cfg))]


def test_name_variants_merge() -> None:
    assert name_key("Penhaligon’s  Halfeti!") == name_key("penhaligons halfeti") == "penhaligons halfeti"
    assert name_key("D&G Light Blue") == "d and g light blue"
    recs = [
        rec("@aa", "2026-01-01", ent("Louis Vuitton Pacific Chill")),
        rec("@bb", "2026-01-02", ent("louis vuitton pacific-chill")),
        rec("@cc", "2026-01-03", ent("Pacific Chill")),  # an ending of the full name joins it
        rec("@dd", "2026-01-04", ent("Chill")),  # one word is too vague to merge
        rec("@ee", "2026-01-05", ent("LouisVuitton Pacific Chill")),
    ]
    [top, chill] = rank(mentions(recs, CFG))
    assert (top.name, len(top.creators), top.videos) == ("Louis Vuitton Pacific Chill", 4, 4)
    assert top.also_named == ("LouisVuitton Pacific Chill", "Pacific Chill", "louis vuitton pacific-chill")
    assert chill.name == "Chill"
    lv = RankingCfg(aliases={"LV Pacific Chill": "Louis Vuitton Pacific Chill"})
    assert ranked([*recs[:1], rec("@ee", "2026-01-05", ent("LV Pacific Chill"))], lv)[0][1:] == (2, 2)


def test_clones_rank_inside_their_original() -> None:
    recs = [
        rec("@aa", "2026-01-01", ent("Louis Vuitton Pacific Chill")),
        rec("@bb", "2026-01-02", ent("Rayhaan Pacific", inspired_by="Pacific Chill"), ent("Pacific Chill")),
        rec("@cc", "2026-01-03", ent("Rayhaan Pacific")),
        rec("@dd", "2026-01-04", ent("Maison Asrar Vision")),
    ]
    [group, vision] = rank(mentions(recs, CFG))
    assert (group.name, len(group.creators), group.videos) == ("Louis Vuitton Pacific Chill", 3, 3)
    assert [(c.name, c.creators, c.videos) for c in group.clones] == [("Rayhaan Pacific", 2, 2)]
    assert vision.name == "Maison Asrar Vision"
    cfg = RankingCfg(clones={"Maison Asrar Vision": "Pacific Chill"})
    assert ranked(recs, cfg) == [("Louis Vuitton Pacific Chill", 4, 4)]


def test_an_original_named_only_as_inspiration_heads_its_group() -> None:
    recs = [rec("@aa", "2026-01-01", ent("Rayhaan Elixir", inspired_by="JPG Le Male Elixir"))]
    [g] = rank(mentions(recs, CFG))
    assert (g.name, [c.name for c in g.clones]) == ("JPG Le Male Elixir", ["Rayhaan Elixir"])


def test_more_creators_and_recent_mentions_rank_higher() -> None:
    recs = [
        rec("@aa", "2024-01-01", ent("Old Two")),
        rec("@bb", "2024-01-01", ent("Old Two")),
        rec("@aa", "2026-01-01", ent("New Two")),
        rec("@bb", "2026-01-01", ent("New Two")),
        rec("@cc", "2026-01-01", ent("New One")),
        rec("@cc", "2026-01-01", ent("New One")),  # a second video by the same creator adds nothing
    ]
    # New Two: 2 x 1.0; New One: 1 x 1.0; Old Two: 2 x 0.5 ** (731 / 365), about 0.5
    assert ranked(recs) == [("New Two", 2, 2), ("New One", 1, 2), ("Old Two", 2, 2)]
    slow = RankingCfg(half_life_days=10_000)
    assert ranked(recs, slow)[1] == ("Old Two", 2, 2)


def test_verdicts_move_a_row() -> None:
    recs = [
        rec("@aa", "2026-01-01", ent("Neutral Pick")),
        rec("@aa", "2026-01-01", ent("Loved Pick", sentiment="positive")),
        rec("@aa", "2026-01-01", ent("Panned Pick"), claims=("Panned Pick is overrated and not worth it.",)),
        rec("@aa", "2026-01-01", ent("Praised Pick"), claims=("Praised Pick is the best one he owns.",)),
    ]
    order = [n for n, *_ in ranked(recs)]
    assert order == ["Loved Pick", "Praised Pick", "Neutral Pick", "Panned Pick"]
    [g] = rank(mentions(recs[2:3], CFG))
    assert (g.positive, g.negative) == (0, 1)


def test_a_claim_naming_two_entities_gives_no_verdict() -> None:
    recs = [
        rec(
            "@aa",
            "2026-01-01",
            ent("Alpha One"),
            ent("Beta Two"),
            claims=("Alpha One is better than Beta Two, the best.",),
        )
    ]
    assert {(g.name, g.positive) for g in rank(mentions(recs, CFG))} == {("Alpha One", 0), ("Beta Two", 0)}


def test_kinds_come_from_config() -> None:
    recs = [rec("@aa", "2026-01-01", ent("Joe's Pizza", kind="organization"), ent("Margherita"))]
    assert ranked(recs) == [("Margherita", 1, 1)]
    both = RankingCfg(kinds=("product", "organization"))
    assert {n for n, *_ in ranked(recs, both)} == {"Joe's Pizza", "Margherita"}


def _bundle(tmp: Path, recs: list[VideoRecord]) -> tuple[KbWriter, KbSnapshot]:
    w = KbWriter(tmp, T0)
    w.apply([c for r in recs for c in (render_note(r, "kb"), render_sidecar(r))])
    snap = KbSnapshot(name="kb", title="KB", description="d", source_ids=("favorites",), records=tuple(recs))
    return w, snap


def test_rankings_page_index_link_and_tag_section(tmp_path: Path) -> None:
    recs = [
        rec("@aa", "2026-01-01", ent("Louis Vuitton Pacific Chill"), tags=("fresh",)),
        rec(
            "@bb",
            "2026-02-01",
            ent("Rayhaan Pacific", inspired_by="Louis Vuitton Pacific Chill"),
            tags=("fresh",),
        ),
        rec("@cc", "2026-03-01", ent("Lattafa Khamrah"), tags=("sweet",)),
    ]
    w, snap = _bundle(tmp_path, recs)
    comp = MkbCompiler(Settings.model_validate({}), Secrets())
    w.apply(comp.compile(snap, tmp_path, None))
    page = (tmp_path / "wiki/rankings.md").read_text()
    assert page.startswith("---\ntype: Index\ntitle: Rankings\n")
    assert "<!-- mkb:auto -->" in page and "<!-- /mkb:auto -->" in page
    assert "| 1 | Louis Vuitton Pacific Chill (+ Rayhaan Pacific) | " in page
    assert "Clones and dupes: Rayhaan Pacific (1 creators, 1 videos)." in page
    assert "(as Rayhaan Pacific)" in page
    assert "[rankings](rankings.md)" in (tmp_path / "wiki/index.md").read_text()
    tag = (tmp_path / "wiki/tags/fresh.md").read_text()
    assert "## Most mentioned" in tag and "1. Louis Vuitton Pacific Chill (+ 1 clones)" in tag
    assert "Khamrah" not in tag
    pages = {tmp_path / "wiki/rankings.md", tmp_path / "wiki/tags/fresh.md"}
    assert [x for x in validate_bundle(tmp_path, only=pages) if x.path != "index.md"] == []
    page_path = tmp_path / "wiki/rankings.md"
    page_path.write_text(page + "\nMy own notes.\n")
    again = w.apply(comp.compile(snap, tmp_path, None))
    assert again.written == ()  # human text outside the region is kept
    assert page_path.read_text().endswith("My own notes.\n")


def test_rankings_are_deterministic(tmp_path: Path) -> None:
    recs = [
        rec(f"@cc{i % 3}", f"2026-01-0{i % 9 + 1}", ent(f"Product {i % 4} Name"), ent("Shared Thing"))
        for i in range(12)
    ]
    first = rank(mentions(recs, CFG))
    assert first == rank(mentions(list(reversed(recs)), CFG))
    w, snap = _bundle(tmp_path, recs)
    comp = MkbCompiler(Settings.model_validate({}), Secrets())
    w.apply(comp.compile(snap, tmp_path, None))
    assert w.apply(comp.compile(snap, tmp_path, None)).written == ()


def test_new_entity_fields_leave_old_summaries_byte_identical() -> None:
    old = summary().model_dump_json()
    assert '"sentiment"' not in old and '"inspired_by"' not in old
    assert summary().model_validate_json(old).model_dump_json() == old
