"""The streaming in-tool pipeline and the write lock: stage overlap, backpressure, cancellation, error
isolation, resume at the next stage, and puts that interleave with a run."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from mkb.core.config import LanesCfg, Settings, load_secrets
from mkb.core.errors import LockTimeout, Unavailable
from mkb.core.models import VideoRecord
from mkb.core.status import Status
from mkb.core.types import Gap, utcnow
from mkb.kb.manifest import read_manifest, read_records
from mkb.kb.render import timeline_of
from mkb.kb.validate import validate_bundle
from mkb.pipeline.fill import creator_enrichment, pending, put, put_enrichment
from mkb.pipeline.run import Providers, Run, run_kb
from mkb.runtime.lanes import Lanes
from mkb.state.store import StateStore
from mkb.testing.fakes import FAKE, FAKES, FakeLlm
from tests.test_e2e import OPTS, _remote, _run, _settings


def _with(s: Settings, **lanes: int) -> Settings:
    return s.model_copy(update={"lanes": LanesCfg(**lanes)})


def _process(
    s: Settings, n: int, stop_when: Callable[[Run], bool] | None = None
) -> tuple[Run, dict[str, int]]:
    """Collect and process the remote KB. When `stop_when(run)` turns true, send this process SIGTERM."""
    store = StateStore(s.project.state_dir / "mkb.db")
    run = Run("remote", s, Providers(s, load_secrets(), FAKES), store, "test-run", utcnow(), Lanes(s.lanes))
    run.collect()

    async def main() -> None:
        task = asyncio.create_task(run.process(limit=n))
        while stop_when is not None and not task.done():
            if stop_when(run):
                os.kill(os.getpid(), signal.SIGTERM)
                break
            await asyncio.sleep(0.01)
        await task

    try:
        asyncio.run(main())
    finally:
        run.lanes.shutdown(wait=True)
        store.recover(s.project.tmp_dir)
    counts = store.counts("remote")
    store.close()
    return run, counts


def _fetch_and_summary_order() -> list[str]:
    return [
        c.split(":")[0] if c.startswith("fetch:") else c
        for c in FAKE.calls
        if c.startswith(("fetch:", "llm:summary"))
    ]


def test_an_item_reaches_summary_while_others_still_download(project: Path, clips: Path) -> None:
    FAKE.discovered = _remote(6, clips)
    FAKE.latency_s = 0.4  # downloads are the slow stage
    _, counts = _process(_settings(), 6)
    order = _fetch_and_summary_order()
    assert order.count("fetch") == 6 and order.count("llm:summary") == 6
    first_summary = order.index("llm:summary")
    assert "fetch" in order[first_summary:]  # no barrier: summaries start before the last download
    assert counts == {"done": 6}


def test_backpressure_bounds_items_in_flight(project: Path, clips: Path) -> None:
    FAKE.discovered = _remote(8, clips)
    FAKE.llm_latency_s = {"summary": 0.2}  # summary is the bottleneck; downloads must not run ahead
    s = _with(_settings(), cpu=1, net=1, buffer=0)
    run, counts = _process(s, 8)
    assert run.flow is not None
    bound = run.flow.bound
    assert bound == 4
    fetches = 0
    started = 0
    for c in _fetch_and_summary_order():
        if c == "fetch":
            fetches += 1
            assert started >= fetches - bound, (fetches, started)
        else:
            started += 1
    assert all(st.peak <= st.workers + st.buffer for st in run.flow.stages)
    assert counts == {"done": 8}


def test_one_failing_item_does_not_stop_the_others(project: Path, clips: Path) -> None:
    FAKE.discovered = _remote(5, clips)
    a, b = FAKE.discovered[1].video_id, FAKE.discovered[3].video_id
    FAKE.fail = {a: Unavailable("Video not available"), b: RuntimeError("adapter bug")}
    _, counts = _process(_settings(), 5)
    assert counts["done"] == 3 and counts["gone"] == 1 and sum(counts.values()) == 5


def test_sigterm_drains_cleanly_and_a_rerun_finishes(project: Path, clips: Path) -> None:
    FAKE.discovered = _remote(6, clips)
    FAKE.latency_s = 0.2
    kb = project / "kbs" / "remote"

    def first_done(run: Run) -> bool:
        return run.tally.outcomes["done"] >= 1

    run, counts = _process(_settings(), 6, stop_when=first_done)
    assert run.tally.interrupted
    assert "processing" not in counts and counts.get("done", 0) >= 1 and counts.get("pending", 0) >= 1
    assert not any((project / "tmp" / "mkb").rglob("*"))  # scratch is gone
    for side in kb.glob("notes/*/*.json"):  # every file that exists is whole
        VideoRecord.model_validate_json(side.read_text())
    report = _run("remote")
    assert report.counts == {"done": 6}
    assert validate_bundle(kb) == []


def test_restart_resumes_an_item_at_its_summary(
    project: Path, clips: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mkb.extract import frames as frames_mod

    # Stream and checkpointing are under test, not OCR: skip the slow local OCR so frame extraction stays
    # well under the 1 s summary latency and both items checkpoint before either summary finishes.
    sample = frames_mod.sample_frames
    monkeypatch.setattr(
        frames_mod, "sample_frames", lambda media, ws, cfg: sample(media, ws, cfg, ocr=lambda img: [])
    )
    FAKE.discovered = _remote(2, clips)
    FAKE.llm_latency_s = {"summary": 1.0}
    kb = project / "kbs" / "remote"

    def both_checkpointed(run: Run) -> bool:
        return len(list(kb.glob("notes/*/*.json"))) == 2

    run, counts = _process(_settings(), 2, stop_when=both_checkpointed)
    assert run.tally.interrupted and counts == {"pending": 2}
    assert all(Gap.SUMMARY in r.gaps() and r.summary is None for r in read_records(kb))
    FAKE.calls.clear()
    FAKE.llm_latency_s = {}
    report = _run("remote")
    assert report.counts == {"done": 2}
    assert not [c for c in FAKE.calls if c.startswith(("fetch:", "transcribe:", "llm:observe"))]
    assert FAKE.calls.count("llm:summary") == 2
    assert all(r.summary is not None and not r.gaps() for r in read_records(kb))


# ---------------------------------------------------------------- the write lock


def _summary_off() -> Settings:
    s = _settings()
    return s.model_copy(update={"llm": s.llm.model_copy(update={"summarize": False})})


def _summary_json(s: Settings, rec: VideoRecord) -> str:
    llm = FakeLlm(s, load_secrets())
    return json.dumps(llm._summary(None, {"timeline": timeline_of(rec)}))  # type: ignore[arg-type]  # pyright: ignore[reportPrivateUsage, reportArgumentType]


def test_concurrent_puts_do_not_clobber_each_other(project: Path) -> None:
    s = _summary_off()
    run_kb("demo", s, load_secrets(), OPTS, overrides=FAKES)
    kb = project / "kbs" / "demo"
    gaps = [r for r in read_records(kb) if Gap.SUMMARY in r.gaps()]
    assert len(gaps) >= 2
    errors: list[BaseException] = []

    def fill(rec: VideoRecord) -> None:
        try:
            put("demo", s, load_secrets(), "summary", rec.attribution.video_id, _summary_json(s, rec))
        except BaseException as e:  # surfaced below
            errors.append(e)

    threads = [threading.Thread(target=fill, args=(r,)) for r in gaps]
    for th in threads:
        th.start()
    for th in threads:
        th.join(30)
    assert not errors
    assert not [r for r in read_records(kb) if Gap.SUMMARY in r.gaps()]
    rows = {row.video_id: row for row in read_manifest(kb)}
    assert all(not rows[r.attribution.video_id].gaps for r in gaps)  # the last manifest saw every put


def test_put_waits_for_a_write_and_runs_during_a_run(project: Path) -> None:
    s = _summary_off()
    run_kb("demo", s, load_secrets(), OPTS, overrides=FAKES)
    kb = project / "kbs" / "demo"
    rec = next(r for r in read_records(kb) if Gap.SUMMARY in r.gaps())
    store = StateStore(project / "state" / "mkb.db")
    done: list[float] = []

    def fill() -> None:
        t0 = time.monotonic()
        put("demo", s, load_secrets(), "summary", rec.attribution.video_id, _summary_json(s, rec))
        done.append(time.monotonic() - t0)

    try:
        with store.run_lock():  # a run is active, between two of its writes
            with store.write_lock(1.0):  # ... now inside one
                th = threading.Thread(target=fill)
                th.start()
                time.sleep(0.3)
                assert not done  # waiting, not failed
            th.join(30)
            assert done and done[0] >= 0.25
        short = s.model_copy(update={"project": s.project.model_copy(update={"lock_timeout_s": 0.2})})
        with store.write_lock(1.0), pytest.raises(LockTimeout):
            put("demo", short, load_secrets(), "summary", rec.attribution.video_id, "{}")
    finally:
        store.close()


def test_enrichment_put_creates_the_creator_page_and_wiki_keeps_it(project: Path) -> None:
    s = _summary_off()
    run_kb("demo", s, load_secrets(), OPTS, overrides=FAKES)
    kb = project / "kbs" / "demo"
    page = kb / "wiki" / "creators" / "fitcoach.md"
    page.unlink()  # as for a creator the run has not compiled yet
    src = "- Beacons: https://beacons.ai/fitcoach. Sheet of finds"
    assert put_enrichment("demo", s, load_secrets(), "fitcoach", src) == "wiki/creators/fitcoach.md"
    assert creator_enrichment(kb, "fitcoach") == src
    assert "<!-- mkb:auto -->" in page.read_text()
    item = next(i for i in pending("demo", s, "summary")["items"] if "fitcoach" in i["note_path"])
    assert item["creator_enrichment"] == src
    run_kb("demo", s, load_secrets(), OPTS, overrides=FAKES)  # finalize recompiles the page
    assert creator_enrichment(kb, "fitcoach") == src
    put_enrichment("demo", s, load_secrets(), "fitcoach", "- nothing useful on the profile")
    assert creator_enrichment(kb, "fitcoach") == "- nothing useful on the profile"
    assert page.read_text().count("<!-- mkb:enrichment -->") == 1
    assert validate_bundle(kb) == []
    store = StateStore(project / "state" / "mkb.db")
    assert Status.PROCESSING not in {i.status for i in store.items("demo")}
    store.close()
