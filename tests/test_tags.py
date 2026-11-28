"""Tags: source tags union, vocabulary, per-group authority of summary tags, rendering, search, re-tag."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from mkb.cli import _filters  # pyright: ignore[reportPrivateUsage]
from mkb.core.config import KBCfg, Settings, load_secrets, load_settings
from mkb.core.fsutil import split_frontmatter
from mkb.core.models import CollectionSrc, LocalFilesSrc, ManifestRow, VideoRecord, VideoSummary
from mkb.kb.manifest import read_manifest, read_records
from mkb.kb.render import timeline_of
from mkb.kb.validate import validate_bundle
from mkb.pipeline.fill import pending, put
from mkb.pipeline.run import RunOptions, render_all, run_kb
from mkb.search.catalog import query
from mkb.testing.fakes import FAKE, FAKES, FakeLlm

VOCAB = {"kind": ("recipe", "hack", "tip"), "meal": ("breakfast", "snack", "dessert")}
URL = "https://www.tiktok.com/@me/collection/c-7300000000000000000"


def _cfg(tags: dict[str, tuple[str, ...]] = VOCAB) -> KBCfg:
    return KBCfg(
        title="T",
        sources=(
            CollectionSrc(id="sa", kind="collection", url=URL, tags=("recipe", "dessert")),
            CollectionSrc(id="sb", kind="collection", url=URL, tags=("tip",)),
            CollectionSrc(id="sc", kind="collection", url=URL),
        ),
        tags=tags,
    )


# ---------------------------------------------------------------- resolution (pure)


def test_source_tags_union_across_sources() -> None:
    assert _cfg().source_tags({"sa", "sb"}) == ("dessert", "recipe", "tip")
    assert _cfg().source_tags({"sc", "unknown"}) == ()


@pytest.mark.parametrize(
    ("sources", "summary", "expected"),
    [
        ({"sa"}, (), ("dessert", "recipe")),  # no summary tags: source tags are the fallback
        ({"sa"}, ("breakfast",), ("breakfast", "recipe")),  # meal: summary replaces; kind: falls back
        ({"sa"}, ("hack",), ("dessert", "hack")),  # kind: summary replaces; meal: falls back
        ({"sa", "sb"}, ("recipe",), ("dessert", "recipe")),  # replaces `tip` within kind
        ({"sc"}, ("snack", "recipe"), ("recipe", "snack")),  # untagged source: summary adds
    ],
)
def test_summary_tags_are_authoritative_per_group(
    sources: set[str], summary: tuple[str, ...], expected: tuple[str, ...]
) -> None:
    assert _cfg().tags_for(sources, summary) == expected


def test_without_a_vocabulary_final_tags_are_the_source_tags() -> None:
    assert _cfg({}).tags_for({"sa", "sb"}, ("ignored",)) == ("dessert", "recipe", "tip")


def test_config_rejects_bad_vocabulary() -> None:
    with pytest.raises(ValidationError, match="outside the vocabulary"):
        _cfg({"kind": ("recipe",)})
    with pytest.raises(ValidationError, match="one group only"):
        _cfg({"kind": ("recipe", "hack", "tip"), "meal": ("tip",)})
    with pytest.raises(ValidationError):
        CollectionSrc(id="sa", kind="collection", url=URL, tags=("Not A Slug",))


def test_config_loads_tags_from_toml(tmp_path: Path) -> None:
    (tmp_path / "mkb.toml").write_text(
        f"""
[kbs.food]
title = "Food"
sources = [{{ id = "recipes", kind = "collection", url = "{URL}", tags = ["recipe"] }}]
[kbs.food.tags]
kind = ["recipe", "tip"]
"""
    )
    kb = load_settings(tmp_path / "mkb.toml").kb("food")
    assert kb.tags == {"kind": ("recipe", "tip")} and kb.sources[0].tags == ("recipe",)


# ---------------------------------------------------------------- schema and old files


def _summary_json(**extra: object) -> dict[str, object]:
    return {
        "title": "t",
        "tldr": "t",
        "summary": "s",
        "key_points": [],
        "claims": [],
        "quotes": [],
        "entities": [],
        "topics": [],
        "content_type": "other",
        "language": "en",
    } | extra


def test_summary_tags_are_checked_against_the_vocabulary_context() -> None:
    ok = VideoSummary.model_validate(_summary_json(tags=["recipe"]), context={"vocabulary": VOCAB})
    assert ok.tags == ("recipe",)
    with pytest.raises(ValidationError, match="not in the vocabulary"):
        VideoSummary.model_validate(_summary_json(tags=["dinner"]), context={"vocabulary": VOCAB})
    with pytest.raises(ValidationError, match="leave tags empty"):
        VideoSummary.model_validate(_summary_json(tags=["recipe"]), context={"vocabulary": {}})
    assert VideoSummary.model_validate(_summary_json(tags=["any"])).tags == ("any",)  # sidecar read-back


def test_files_written_before_tags_still_parse(project: Path) -> None:
    run_kb(
        "demo", load_settings(project / "mkb.toml"), load_secrets(), RunOptions(index=False), overrides=FAKES
    )
    kb = project / "kbs" / "demo"
    row = json.loads((kb / "manifest.jsonl").read_text().splitlines()[0])
    assert row.pop("tags") == []
    assert ManifestRow.model_validate(row).tags == ()
    side = json.loads(next(kb.rglob("*.json")).read_text())
    side.pop("tags")
    assert VideoRecord.model_validate(side).tags == ()


# ---------------------------------------------------------------- end to end


def _settings(source_tags: dict[str, tuple[str, ...]], vocab: dict[str, tuple[str, ...]] = VOCAB) -> Settings:
    s = load_settings(Path("mkb.toml"))
    demo = s.kb("demo")
    sources = tuple(src.model_copy(update={"tags": source_tags.get(src.id, ())}) for src in demo.sources)
    return s.model_copy(
        update={"kbs": {**s.kbs, "demo": demo.model_copy(update={"sources": sources, "tags": vocab})}}
    )


def _clips_twice(s: Settings, tags_b: tuple[str, ...]) -> Settings:
    demo = s.kb("demo")
    first = demo.sources[0]
    assert isinstance(first, LocalFilesSrc)
    second = first.model_copy(update={"id": "clips-too", "tags": tags_b})
    return s.model_copy(
        update={"kbs": {**s.kbs, "demo": demo.model_copy(update={"sources": (first, second)})}}
    )


def _run(s: Settings):
    return run_kb("demo", s, load_secrets(), RunOptions(index=False), overrides=FAKES)


def test_tags_flow_to_sidecar_note_manifest_pages_and_sql(project: Path) -> None:
    FAKE.summary_tags = ("breakfast",)  # the model corrects the `meal` group; `kind` stays from the source
    _run(_settings({"clips": ("recipe", "dessert")}))
    kb = project / "kbs" / "demo"
    assert validate_bundle(kb) == []
    recs = {r.attribution.video_id: r for r in read_records(kb)}
    speech = recs["7300000000000000001"]
    assert speech.summary is not None and speech.summary.tags == ("breakfast",)
    assert speech.tags == ("breakfast", "recipe")
    summarized = [r for r in recs.values() if r.summary is not None]
    assert all(r.tags == ("breakfast", "recipe") for r in summarized)
    assert all(r.tags == ("dessert", "recipe") for r in recs.values() if r.summary is None)
    fm, body = split_frontmatter((kb / speech.note_relpath()).read_text())
    assert fm["tags"] == ["breakfast", "recipe"] and fm["qmd"]["metadata"]["tags"] == [
        "breakfast",
        "recipe",
    ]
    assert "Tags: [breakfast](../../wiki/tags/breakfast.md), [recipe](../../wiki/tags/recipe.md)" in body
    assert {r.key: r.tags for r in read_manifest(kb)}[speech.key] == ("breakfast", "recipe")
    page = (kb / "wiki/tags/recipe.md").read_text()
    assert "type: Index" in page and page.count("](../../notes/") == 3
    index = (kb / "wiki/tags/index.md").read_text()
    assert "## kind" in index and "## meal" in index and "[recipe](recipe.md) - 3 notes" in index
    assert "No notes yet" in (kb / "wiki/tags/tip.md").read_text()  # vocabulary tags always have a page
    assert "tags/index.md" in (kb / "wiki/index.md").read_text()
    _, rows = query({"demo": kb}, "SELECT tag, count(*) FROM tags GROUP BY tag ORDER BY tag")
    n = len(summarized)
    assert rows == [("breakfast", n), *([("dessert", 3 - n)] if n < 3 else []), ("recipe", 3)]


def test_rerun_is_byte_identical_and_config_change_retags_without_work(project: Path) -> None:
    s = _settings({"clips": ("recipe",)})
    _run(s)
    kb = project / "kbs" / "demo"
    before = {p: p.read_bytes() for p in kb.rglob("*.md")}
    assert _run(s).changed_files == 0
    FAKE.calls.clear()
    again = _run(_settings({"clips": ("recipe", "snack")}))
    assert again.changed_files > 0
    assert not [c for c in FAKE.calls if c.startswith(("fetch", "transcribe", "llm"))]
    assert all(r.tags == ("recipe", "snack") for r in read_records(kb))
    assert before != {p: p.read_bytes() for p in kb.rglob("*.md")}


def test_item_seen_in_two_sources_gets_the_union_and_a_lost_store_changes_nothing(project: Path) -> None:
    s = _clips_twice(_settings({"clips": ("recipe",)}), ("tip",))
    _run(s)
    kb = project / "kbs" / "demo"
    assert {r.tags for r in read_records(kb)} == {("recipe", "tip")}
    before = {p: p.read_bytes() for p in kb.rglob("*.md")}
    for p in (project / "state").iterdir():
        p.unlink()
    assert _run(s).changed_files == 0
    assert before == {p: p.read_bytes() for p in kb.rglob("*.md")}


def test_render_re_resolves_tags_from_config(project: Path) -> None:
    _run(_settings({"clips": ("recipe",)}))
    assert render_all("demo", _settings({"clips": ("recipe", "hack")})) > 0
    assert {r.tags for r in read_records(project / "kbs" / "demo")} == {("hack", "recipe")}


def test_fill_prompt_carries_the_vocabulary_and_put_enforces_it(project: Path) -> None:
    s = _settings({"clips": ("recipe",)})
    s = s.model_copy(update={"llm": s.llm.model_copy(update={"summarize": False})})
    run_kb("demo", s, load_secrets(), RunOptions(index=False), overrides=FAKES)
    payload = pending("demo", s, "summary")
    assert payload["schema"]["properties"]["tags"]["items"]["enum"] == sorted(
        {t for g in VOCAB.values() for t in g}
    )
    assert pending("demo", _settings({}, {}), "summary")["schema"]["properties"]["tags"]["maxItems"] == 0
    item = next(i for i in payload["items"] if i["video_id"] == "7300000000000000001")
    assert "kind: recipe, hack, tip" in item["user"] and "meal: breakfast, snack, dessert" in item["user"]
    assert "tagged it: recipe." in item["user"]
    assert "do not invent" in item["user"].lower()
    rec = next(
        r for r in read_records(project / "kbs" / "demo") if r.attribution.video_id == "7300000000000000001"
    )
    raw = FakeLlm(s, load_secrets())._summary(None, {"timeline": timeline_of(rec)})  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="not in the vocabulary"):
        put(
            "demo",
            s,
            load_secrets(),
            "summary",
            rec.attribution.video_id,
            json.dumps(raw | {"tags": ["dinner"]}),
        )
    done = put(
        "demo", s, load_secrets(), "summary", rec.attribution.video_id, json.dumps(raw | {"tags": ["snack"]})
    )
    assert done.tags == ("recipe", "snack")
    # no vocabulary: no tags block in the prompt
    plain = pending("demo", _settings({}, {}), "summary")
    assert all("<tags>" not in i["user"] for i in plain["items"])


def test_search_filters_by_tag() -> None:
    f = _filters(None, None, None, ["recipe", "snack"], None)
    assert [(x.field, x.operator, x.value) for x in f] == [("tags", "in", "recipe"), ("tags", "in", "snack")]
