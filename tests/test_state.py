"""StateStore: the hypothesis state machine checks that any sequence of runs, crashes and requeues keeps
the store consistent; plus the single-writer lock."""

from __future__ import annotations

import tempfile
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

from mkb.core.errors import IllegalTransition, LockTimeout, RunActive
from mkb.core.models import CollectionRef, Discovered
from mkb.core.status import TERMINAL, TRANSITIONS, Status
from mkb.core.types import Order
from mkb.state.store import StateStore

KB = "kb"
REF = CollectionRef(kb=KB, source_id="src", source_kind="collection", discovered_via="t")


def disc(i: int) -> Discovered:
    vid = str(7300000000000000000 + i)
    return Discovered.from_url(f"https://www.tiktok.com/@user/video/{vid}", REF)  # type: ignore[return-value]


class StoreMachine(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.dir = Path(tempfile.mkdtemp())
        self.store = StateStore(self.dir / "mkb.db")
        self.known: set[str] = set()
        self.model: dict[str, Status] = {}

    @rule(ids=st.lists(st.integers(0, 15), max_size=5))
    def discover(self, ids: list[int]) -> None:
        items = [disc(i) for i in ids]
        new, _ = self.store.upsert_discovered(KB, items)
        fresh = {d.key for d in items} - self.known
        assert new == len(fresh)
        for k in fresh:
            self.model[k] = Status.PENDING
        self.known |= fresh

    @rule(
        limit=st.integers(1, 4),
        outcome=st.sampled_from([Status.DONE, Status.RETRY, Status.DEAD, Status.GONE, None]),
    )
    def process(self, limit: int, outcome: Status | None) -> None:
        later = datetime.now(UTC) + timedelta(days=365)
        for item in self.store.next_batch(KB, limit=limit, now=datetime.now(UTC)):
            assert self.model[item.key] in (Status.PENDING, Status.RETRY)
            claimed = self.store.transition(item, Status.PROCESSING)
            self.model[item.key] = Status.PROCESSING
            if outcome is None:
                continue  # crash: stays processing until recover()
            extra = {"next_attempt_at": later} if outcome is Status.RETRY else {}
            self.store.transition(claimed, outcome, **extra)
            self.model[item.key] = outcome

    @rule()
    def recover(self) -> None:
        self.store.recover(self.dir / "tmp")
        for k, s in self.model.items():
            if s is Status.PROCESSING:
                self.model[k] = Status.PENDING

    @rule(to=st.sampled_from(list(Status)))
    def illegal_moves_raise(self, to: Status) -> None:
        for item in self.store.items(KB)[:3]:
            if to != item.status and to not in TRANSITIONS[item.status]:
                with pytest.raises(IllegalTransition):
                    self.store.transition(item, to)

    @rule()
    def requeue_dead_and_retry(self) -> None:
        for item in self.store.items(KB, [Status.DEAD, Status.RETRY]):
            self.store.transition(item, Status.PENDING, next_attempt_at=None)
            self.model[item.key] = Status.PENDING

    @invariant()
    def store_matches_model(self) -> None:
        got = {i.key: i.status for i in self.store.items(KB)}
        assert got == self.model
        counts = self.store.counts(KB)
        assert sum(counts.values()) == len(self.known)

    def teardown(self) -> None:
        self.store.close()


StoreMachine.TestCase.settings = settings(max_examples=60, stateful_step_count=25, deadline=None)
TestStoreMachine = StoreMachine.TestCase


def test_terminal_states_only_leave_by_explicit_requeue() -> None:
    for s in TERMINAL:
        assert TRANSITIONS[s] <= {Status.PENDING, Status.PROCESSING}


def test_one_run_at_a_time(tmp_path: Path) -> None:
    a, b = StateStore(tmp_path / "mkb.db"), StateStore(tmp_path / "mkb.db")
    try:
        with a.run_lock(), pytest.raises(RunActive), b.run_lock():
            pass
        with b.run_lock():  # released after the first run ends
            pass
        with a.run_lock(), b.write_lock(1.0):  # a run does not hold the write lock between writes
            pass
    finally:
        a.close()
        b.close()


def test_write_lock_waits_then_times_out(tmp_path: Path) -> None:
    a, b = StateStore(tmp_path / "mkb.db"), StateStore(tmp_path / "mkb.db")
    got: list[float] = []

    def writer() -> None:
        t0 = time.monotonic()
        with b.write_lock(5.0):
            got.append(time.monotonic() - t0)

    try:
        with a.write_lock(1.0):
            th = threading.Thread(target=writer)
            th.start()
            time.sleep(0.3)
            assert not got  # still waiting, not failed
        th.join(5)
        assert got and got[0] >= 0.25
        with a.write_lock(1.0), pytest.raises(LockTimeout), b.write_lock(0.2):
            pass
    finally:
        a.close()
        b.close()


def test_recover_returns_processing_items_and_clears_tmp(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "mkb.db")
    store.upsert_discovered(KB, [disc(1)])
    (item,) = store.next_batch(KB, 5, datetime.now(UTC))
    store.transition(item, Status.PROCESSING)
    tmp = tmp_path / "tmp"
    (tmp / "mkb" / "run" / "x").mkdir(parents=True)
    (tmp / "fill-out").mkdir()
    (tmp / "fill-out" / "item.json").write_text("{}")
    (tmp / "food-put.lock").write_text("1")
    assert store.recover(tmp) == 1
    assert store.counts(KB) == {"pending": 1}
    assert not (tmp / "mkb").exists()
    assert (tmp / "food-put.lock").is_file() and (tmp / "fill-out" / "item.json").is_file()
    store.close()


def test_next_batch_order_newest_takes_latest_posted_first(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "mkb.db")
    day = datetime(2026, 1, 1, tzinfo=UTC)
    # discovered together, so the default order is by key; posted dates run the other way, except item 2
    posted = {1: day + timedelta(days=3), 2: day, 3: day + timedelta(days=1), 4: None}
    store.upsert_discovered(KB, [disc(i).model_copy(update={"posted_at": posted[i]}) for i in (3, 1, 4, 2)])
    k = {i: disc(i).key for i in posted}

    def keys(order: Order) -> list[str]:
        return [i.key for i in store.next_batch(KB, 4, datetime.now(UTC), order)]

    assert keys(Order.OLDEST) == [k[1], k[2], k[3], k[4]]
    assert keys(Order.NEWEST) == [k[1], k[3], k[2], k[4]]  # undated last
    assert [i.key for i in store.next_batch(KB, 2, datetime.now(UTC))] == [k[1], k[2]]
    store.close()
