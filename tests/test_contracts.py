"""Protocol contract suites: every implementation of a protocol (real and fake) passes the same checks."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from pydantic import BaseModel, SecretStr

from mkb.acquire.export import ExportCollector
from mkb.acquire.local import LocalFileDownloader, LocalFilesCollector, UrlListCollector
from mkb.core.config import KBCfg, Secrets, Settings, load_secrets
from mkb.core.errors import RateLimited, ValidationFailed
from mkb.core.fsutil import Workspace, split_frontmatter
from mkb.core.models import (
    DiscoveryPage,
    ExportSrc,
    KbSnapshot,
    LlmRequest,
    LocalFilesSrc,
    MetaFilter,
    SearchQuery,
    SpeechGate,
    UrlsSrc,
)
from mkb.core.protocols import Collector, Downloader, Llm, SearchIndex, Transcriber, WikiCompiler
from mkb.core.types import DataPolicy
from mkb.kb.render import render_note, render_sidecar
from mkb.kb.wiki import CheckedSynthesis, MkbCompiler
from mkb.kb.write import KbWriter
from mkb.llm.client import OpenAICompatLlm
from mkb.pipeline.fill import pending, put_wiki
from mkb.search.qmd import QmdIndex
from mkb.testing.fakes import FAKE, FakeCollector, FakeDownloader, FakeLlm, FakeTranscriber
from tests.fake_openai import Script, serve
from tests.records import T0, record, summary

S = Settings.model_validate({})  # defaults only
SEC = load_secrets()


# ---------------------------------------------------------------- Collector


def _sources(tmp: Path, clips: Path) -> list[tuple[Collector, object]]:
    urls = tmp / "urls.txt"
    urls.write_text(
        "# saved\nhttps://www.tiktok.com/@coach/video/7300000000000000011\n\n"
        "https://www.tiktok.com/@coach/video/7300000000000000011\nhttps://vm.tiktok.com/notavideo\n"
    )
    export = tmp / "user_data.json"
    export.write_text(
        json.dumps(
            {
                "Activity": {
                    "Favorite Videos": {
                        "FavoriteVideoList": [
                            {
                                "Date": "2024-01-01 00:00:00",
                                "Link": "https://www.tiktokv.com/share/video/7300000000000000012/",
                            }
                        ]
                    }
                }
            }
        )
    )
    return [
        (UrlListCollector(S, SEC), UrlsSrc(id="urls", kind="urls", path=urls)),
        (ExportCollector(S, SEC), ExportSrc(id="export", kind="export", path=export)),
        (LocalFilesCollector(S, SEC), LocalFilesSrc(id="clips", kind="local-files", path=clips)),
    ]


def test_collectors_honor_the_contract(tmp_path: Path, clips: Path) -> None:
    for collector, source in _sources(tmp_path, clips):
        assert isinstance(collector, Collector)
        page = collector.discover("kb", source, None)  # type: ignore[arg-type]
        assert isinstance(page, DiscoveryPage) and page.items, collector.name
        keys = [d.key for d in page.items]
        assert len(keys) == len(set(keys)), "duplicates within a page"
        assert all(d.ref.source_id == source.id and d.ref.kb == "kb" for d in page.items)  # type: ignore[attr-defined]
        assert all(d.key == f"tiktok:{d.video_id}" for d in page.items)
        again = collector.discover("kb", source, None)  # type: ignore[arg-type]
        assert [d.key for d in again.items] == keys, "discovery is deterministic"


def test_fake_collector_is_a_collector() -> None:
    assert isinstance(FakeCollector(S, SEC), Collector)


# ---------------------------------------------------------------- Downloader


@pytest.mark.parametrize("cls", [LocalFileDownloader, FakeDownloader])
def test_downloaders_write_only_inside_the_workspace(cls: type, tmp_path: Path, clips: Path) -> None:
    dl = cls(S, SEC)
    assert isinstance(dl, Downloader)
    (item,) = [
        d
        for d in LocalFilesCollector(S, SEC)
        .discover("kb", LocalFilesSrc(id="clips", kind="local-files", path=clips), None)
        .items
        if d.video_id.endswith("1")
    ]
    assert dl.can_fetch(item)
    before = sorted(clips.iterdir())
    with Workspace.create(tmp_path / "tmp", "run", item.key) as ws:
        media = dl.fetch(item, ws)
        assert media.video is not None and media.video.is_relative_to(ws.path) and media.video.stat().st_size
        assert media.info.creator.handle == "@fitcoach"
    assert sorted(clips.iterdir()) == before
    assert not any((tmp_path / "tmp").rglob("*.mp4")), "workspace removed on exit"


# ---------------------------------------------------------------- Transcriber


def test_transcriber_segments_stay_inside_speech_windows(tmp_path: Path) -> None:
    tr = FakeTranscriber(S, SEC)
    assert isinstance(tr, Transcriber)
    gate = SpeechGate(speech_s=4.0, windows=((1.0, 3.0), (5.0, 7.0)), has_speech=True)
    t = tr.transcribe(tmp_path / "a.wav", gate, "en")
    assert t.source == "stt" and t.segments
    assert all(any(a - 0.5 <= s.start_s and s.end_s <= b + 0.5 for a, b in gate.windows) for s in t.segments)


# ---------------------------------------------------------------- Llm


class Answer(BaseModel):
    answer: str
    n: int


REQ = LlmRequest(system="sys", user="question", purpose="summary")


def _real(base_url: str) -> OpenAICompatLlm:
    llm = OpenAICompatLlm(S, SEC, target="local", base_url=base_url)
    llm._client = llm._client.with_options(max_retries=0)  # pyright: ignore[reportPrivateUsage]
    return llm


def test_openai_compat_llm_valid_reply_and_schema_in_request() -> None:
    script = Script([(200, '```json\n{"answer": "yes", "n": 2}\n```')])
    with serve(script) as url:
        llm = _real(url)
        assert isinstance(llm, Llm)
        done = llm.complete(REQ, Answer)
    assert done.value == Answer(answer="yes", n=2) and not done.repaired
    sent = script.requests[0]
    assert (
        sent["response_format"]["type"] == "json_schema" and "JSON Schema" in sent["messages"][0]["content"]
    )


def test_openai_compat_llm_repairs_once_then_fails() -> None:
    script = Script([(200, '{"answer": "yes"}'), (200, '{"answer": "yes", "n": 3}')])
    with serve(script) as url:
        done = _real(url).complete(REQ, Answer)
    assert done.repaired and done.value.n == 3
    assert "failed validation" in script.requests[1]["messages"][-1]["content"]
    with serve(Script([(200, "{}"), (200, "{}")])) as url, pytest.raises(ValidationFailed):
        _real(url).complete(REQ, Answer)


def test_openai_compat_llm_maps_429_to_rate_limited() -> None:
    with serve(Script([(429, "slow down")])) as url, pytest.raises(RateLimited):
        _real(url).complete(REQ, Answer)


def _hosted(settings: Settings, base_url: str) -> OpenAICompatLlm:
    sec = Secrets(openrouter_api_key=SecretStr("test-" + "key"))
    llm = OpenAICompatLlm(settings, sec, target="openrouter", base_url=base_url)
    llm._client = llm._client.with_options(max_retries=0)  # pyright: ignore[reportPrivateUsage]
    return llm


def test_openrouter_always_sends_zdr() -> None:
    script = Script([(200, '{"answer": "yes", "n": 1}')])
    with serve(script) as url:
        llm = _hosted(S, url)
        assert llm.data_policy is DataPolicy.ZDR
        llm.complete(REQ, Answer)
    assert script.requests[0]["provider"] == {"zdr": True, "data_collection": "deny"}


def test_fake_llm_is_an_llm() -> None:
    assert isinstance(FakeLlm(S, SEC), Llm)


# ---------------------------------------------------------------- WikiCompiler


def _kb(tmp: Path) -> tuple[Path, KbSnapshot]:
    recs = (
        record("7430000000000000001", "@fitcoach"),
        record("7430000000000000002", "@liftlab"),
        record("7430000000000000003", "@liftlab", summary=summary(("sleep",))),
    )
    KbWriter(tmp, T0).apply([c for r in recs for c in (render_note(r, "kb"), render_sidecar(r))])
    return tmp, KbSnapshot(
        name="kb", title="KB", description="d", source_ids=("favorites",), records=recs, statuses={}
    )


def test_wiki_compile_is_idempotent_and_keeps_human_notes(tmp_path: Path) -> None:
    kb_dir, snap = _kb(tmp_path)
    comp = MkbCompiler(S, SEC)
    assert isinstance(comp, WikiCompiler)
    w = KbWriter(kb_dir, T0)
    w.apply(comp.compile(snap, kb_dir, FakeLlm(S, SEC)))
    page = kb_dir / "wiki/topics/creatine.md"
    assert page.exists() and not (kb_dir / "wiki/topics/sleep.md").exists()  # 1 video: no page
    page.write_text(page.read_text().replace("## My notes\n", "## My notes\n\nMy own thoughts.\n"))
    FAKE.calls.clear()
    second = w.apply(comp.compile(snap, kb_dir, FakeLlm(S, SEC)))
    assert second.written == ()
    assert "My own thoughts." in page.read_text()
    assert "llm:wiki" not in FAKE.calls, "unchanged inputs: no new synthesis"


def test_wiki_synthesis_rejects_citations_outside_the_page() -> None:
    bad = {
        "overview": "o",
        "claims": [{"text": "c", "video_ids": ["7999999999999999999"], "at": 1}],
        "disagreements": [],
        "open_questions": [],
    }
    with pytest.raises(ValueError, match="not members"):
        CheckedSynthesis.model_validate(bad, context={"members": {"7430000000000000001"}})


def test_wiki_fill_put_survives_later_compile(tmp_path: Path) -> None:
    kb_dir, snap = _kb(tmp_path / "kbs" / "kb")
    settings = S.model_copy(
        update={
            "project": S.project.model_copy(update={"kbs_dir": tmp_path / "kbs"}),
            "kbs": {
                "kb": KBCfg(
                    title="kb", sources=(LocalFilesSrc(id="local", kind="local-files", path=tmp_path),)
                )
            },
        }
    )
    w = KbWriter(kb_dir, T0)
    w.apply(MkbCompiler(S, SEC).compile(snap, kb_dir, None))
    payload = pending("kb", settings, "wiki")
    item = next(i for i in payload["items"] if i["slug"] == "creatine")
    assert item["user"] and item["member_ids"]
    raw = json.dumps(FakeLlm(S, SEC)._wiki(None, {"members": item["member_ids"]}))  # type: ignore[arg-type]
    rel = put_wiki("kb", settings, SEC, "creatine", raw)
    page = tmp_path / "kbs" / "kb" / rel
    assert "videos discuss this topic" in page.read_text()
    w.apply(MkbCompiler(S, SEC).compile(snap, kb_dir, None))
    text = page.read_text()
    assert "videos discuss this topic" in text and "Not synthesized yet" not in text
    fm, _ = split_frontmatter(text)
    assert fm["x-mkb-wiki"]["synthesized_by"] == "fill-put"
    slugs = [i["slug"] for i in pending("kb", settings, "wiki")["items"]]
    assert "creatine" not in slugs


# ---------------------------------------------------------------- SearchIndex (real qmd)


@pytest.mark.qmd
@pytest.mark.skipif(shutil.which("qmd") is None, reason="qmd not installed")
def test_qmd_index_sync_search_filter_get(tmp_path: Path) -> None:
    kb_dir, snap = _kb(tmp_path / "kbs" / "kb")
    KbWriter(kb_dir, T0).apply(MkbCompiler(S, SEC).compile(snap, kb_dir, None))
    idx = QmdIndex(S, SEC, root=tmp_path)
    assert isinstance(idx, SearchIndex)
    rep = idx.sync("kb", kb_dir, "test kb", embed=False)
    assert rep.files >= 3
    hits = idx.search(SearchQuery(text="creatine", kb="kb", mode="bm25", limit=10))
    assert any(h.key == "tiktok:7430000000000000001" for h in hits)
    only = idx.search(
        SearchQuery(
            text="creatine",
            kb="kb",
            mode="bm25",
            limit=10,
            filters=(MetaFilter(field="creator", operator="eq", value="@liftlab"),),
        )
    )
    assert only and all(h.key in {"tiktok:7430000000000000002", "tiktok:7430000000000000003"} for h in only)
    assert "Creatine" in idx.get(f"qmd://kb/{hits[0].path}").text
    idx.sync("kb", kb_dir, "test kb", embed=False)  # idempotent: collection exists
