"""The write lock: fill puts wait for a run's short writes and never clobber each other."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from mkb.core.config import Settings, load_secrets
from mkb.core.errors import LockTimeout
from mkb.core.models import VideoRecord
from mkb.core.types import Gap
from mkb.kb.manifest import read_manifest, read_records
from mkb.kb.render import timeline_of
from mkb.pipeline.fill import put
from mkb.pipeline.run import run_kb
from mkb.state.store import StateStore
from mkb.testing.fakes import FAKES, FakeLlm
from tests.test_e2e import OPTS, _settings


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
