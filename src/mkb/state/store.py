"""SQLite store: the queue + state machine. Loop-thread only; the one writer of state/mkb.db."""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import sqlite3
import time
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from mkb.core.errors import ErrorClass, LockTimeout, RunActive
from mkb.core.fsutil import scratch_root
from mkb.core.models import CollectionRef, Cursor, Discovered, ItemState, RunReport
from mkb.core.status import Status, check_transition
from mkb.core.types import Gap, Order, RunId, new_run_id, utcnow

_SCHEMA = """
CREATE TABLE IF NOT EXISTS videos (
  kb TEXT NOT NULL, key TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('pending','processing','done','retry','dead','gone')),
  gaps TEXT NOT NULL DEFAULT '[]', attempts INTEGER NOT NULL DEFAULT 0, next_attempt_at TEXT,
  error_class TEXT, last_error TEXT, discovered_json TEXT NOT NULL, note_path TEXT, content_sha256 TEXT,
  discovered_at TEXT NOT NULL, updated_at TEXT NOT NULL, PRIMARY KEY (kb, key));
CREATE INDEX IF NOT EXISTS videos_claim ON videos(kb, status, next_attempt_at);
CREATE TABLE IF NOT EXISTS video_sources (kb TEXT, key TEXT, source_id TEXT, ref_json TEXT,
  first_seen_at TEXT, last_seen_at TEXT, PRIMARY KEY (kb, key, source_id));
CREATE TABLE IF NOT EXISTS stages (kb TEXT, key TEXT, stage TEXT, fingerprint TEXT,
  PRIMARY KEY (kb, key, stage));
CREATE TABLE IF NOT EXISTS source_cursors (kb TEXT, source_id TEXT, pass_no INTEGER, cursor TEXT,
  updated_at TEXT, PRIMARY KEY (kb, source_id, pass_no));
CREATE TABLE IF NOT EXISTS runs (run_id TEXT PRIMARY KEY, kb TEXT, command TEXT, started_at TEXT,
  finished_at TEXT, report_json TEXT);
CREATE TABLE IF NOT EXISTS events (ts TEXT, run_id TEXT, kb TEXT, key TEXT, level TEXT, stage TEXT,
  error_class TEXT, message TEXT);
"""
_FIELDS = frozenset(
    {"attempts", "gaps", "next_attempt_at", "error_class", "last_error", "note_path", "content_sha256"}
)


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat().replace("+00:00", "Z") if dt else None


class StateStore:
    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._db = sqlite3.connect(db_path, isolation_level=None, check_same_thread=True)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.execute("PRAGMA busy_timeout=5000")
        self._db.executescript(_SCHEMA)

    def close(self) -> None:
        self._db.close()

    # ------------------------------------------------------------ lock + recovery
    @contextmanager
    def run_lock(self) -> Generator[None]:
        """Held for a whole run (and requeue, state rebuild): one at a time per project. Fails at once
        with RunActive when another holds it."""
        path = self.db_path.with_suffix(".run.lock")
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            other = Path(path).read_text().strip() or "?"
            os.close(fd)
            raise RunActive(f"another mkb run is active (pid {other})") from None
        os.ftruncate(fd, 0)
        os.write(fd, str(os.getpid()).encode())
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    @contextmanager
    def write_lock(self, timeout_s: float) -> Generator[None]:
        """Held for each short write to the KB bundle or state: one item's note, a put, finalize.
        Waits up to `timeout_s` for another writer, then raises LockTimeout. Not reentrant."""
        path = self.db_path.with_suffix(".lock")
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
        deadline = time.monotonic() + timeout_s
        delay = 0.01
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    os.close(fd)
                    raise LockTimeout(
                        f"{path.name} still held after {timeout_s:.0f}s (project.lock_timeout_s)"
                    ) from None
                time.sleep(delay)
                delay = min(delay * 2, 0.5)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def recover(self, tmp_dir: Path) -> int:
        """Run start (and end): drop tmp/mkb/ scratch; put `processing` rows back to pending.

        Other files in tmp/ (runner fill output, locks) are left alone.
        """
        scratch = scratch_root(tmp_dir)
        if scratch.exists():
            shutil.rmtree(scratch, ignore_errors=True)
        cur = self._db.execute(
            "UPDATE videos SET status='pending', updated_at=? WHERE status='processing'", (_iso(utcnow()),)
        )
        return cur.rowcount

    # ------------------------------------------------------------ discovery
    def upsert_discovered(self, kb: str, items: Sequence[Discovered]) -> tuple[int, int]:
        """Insert new videos as pending; add collection refs to known ones. Never touches status."""
        new = seen = 0
        now = _iso(utcnow())
        with self._tx():
            for d in items:
                exists = self._db.execute("SELECT 1 FROM videos WHERE kb=? AND key=?", (kb, d.key)).fetchone()
                if exists:
                    seen += 1
                else:
                    new += 1
                    self._db.execute(
                        "INSERT INTO videos(kb,key,status,discovered_json,discovered_at,updated_at)"
                        " VALUES (?,?,'pending',?,?,?)",
                        (kb, d.key, d.model_dump_json(), now, now),
                    )
                self._db.execute(
                    "INSERT INTO video_sources VALUES (?,?,?,?,?,?) ON CONFLICT(kb,key,source_id) DO UPDATE"
                    " SET last_seen_at=excluded.last_seen_at",
                    (kb, d.key, d.ref.source_id, d.ref.model_dump_json(), now, now),
                )
        return new, seen

    def refs(self, kb: str, key: str) -> tuple[CollectionRef, ...]:
        rows = self._db.execute(
            "SELECT ref_json FROM video_sources WHERE kb=? AND key=? ORDER BY source_id", (kb, key)
        ).fetchall()
        return tuple(CollectionRef.model_validate_json(r["ref_json"]) for r in rows)

    def first_seen(self, kb: str, key: str) -> str | None:
        row = self._db.execute(
            "SELECT min(first_seen_at) f FROM video_sources WHERE kb=? AND key=?", (kb, key)
        ).fetchone()
        return row["f"] if row else None

    def save_cursor(self, kb: str, source: str, pass_no: int, cursor: Cursor | None) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO source_cursors VALUES (?,?,?,?,?)",
            (kb, source, pass_no, cursor.model_dump_json() if cursor else None, _iso(utcnow())),
        )

    def load_cursor(self, kb: str, source: str, pass_no: int) -> tuple[bool, Cursor | None]:
        """(known, cursor): known=False means never started; cursor=None with known=True means finished."""
        row = self._db.execute(
            "SELECT cursor FROM source_cursors WHERE kb=? AND source_id=? AND pass_no=?",
            (kb, source, pass_no),
        ).fetchone()
        if row is None:
            return False, None
        return True, Cursor.model_validate_json(row["cursor"]) if row["cursor"] else None

    def reset_cursors(self, kb: str) -> None:
        self._db.execute("DELETE FROM source_cursors WHERE kb=?", (kb,))

    # ------------------------------------------------------------ claims + transitions
    def _row(self, r: sqlite3.Row) -> ItemState:
        return ItemState(
            kb=r["kb"],
            key=r["key"],
            status=Status(r["status"]),
            attempts=r["attempts"],
            gaps=tuple(Gap(g) for g in json.loads(r["gaps"])),
            next_attempt_at=r["next_attempt_at"],
            discovered=Discovered.model_validate_json(r["discovered_json"]),
            note_path=r["note_path"],
        )

    def get(self, kb: str, key: str) -> ItemState | None:
        r = self._db.execute("SELECT * FROM videos WHERE kb=? AND key=?", (kb, key)).fetchone()
        return self._row(r) if r else None

    def items(self, kb: str, statuses: Sequence[Status] | None = None) -> list[ItemState]:
        q, args = "SELECT * FROM videos WHERE kb=?", [kb]
        if statuses:
            q += f" AND status IN ({','.join('?' * len(statuses))})"
            args += [s.value for s in statuses]
        return [self._row(r) for r in self._db.execute(q + " ORDER BY key", args)]

    def next_batch(self, kb: str, limit: int, now: datetime, order: Order = Order.OLDEST) -> list[ItemState]:
        """Pending items plus retries whose backoff elapsed (moved to pending), in `order`."""
        for r in self._db.execute(
            "SELECT * FROM videos WHERE kb=? AND status='retry' "
            "AND (next_attempt_at IS NULL OR next_attempt_at<=?)",
            (kb, _iso(now)),
        ).fetchall():
            self.transition(self._row(r), Status.PENDING)
        by = (
            "discovered_at, key"
            if order is Order.OLDEST
            else "json_extract(discovered_json, '$.posted_at') DESC, key DESC"
        )
        rows = self._db.execute(
            f"SELECT * FROM videos WHERE kb=? AND status='pending' ORDER BY {by} LIMIT ?", (kb, limit)
        ).fetchall()
        return [self._row(r) for r in rows]

    def transition(self, item: ItemState, to: Status, **fields: Any) -> ItemState:
        current = self.get(item.kb, item.key)
        frm = current.status if current else item.status
        if to != frm:
            check_transition(frm, to)
        unknown = set(fields) - _FIELDS
        if unknown:
            raise TypeError(f"unknown state fields: {unknown}")
        cols = {"status": to.value, "updated_at": _iso(utcnow())}
        for k, v in fields.items():
            val = v
            if k == "gaps":
                val = json.dumps(sorted(g.value for g in v))
            elif isinstance(v, datetime):
                val = _iso(v)
            elif isinstance(v, ErrorClass):
                val = v.value
            cols[k] = val
        sets = ", ".join(f"{k}=?" for k in cols)
        self._db.execute(
            f"UPDATE videos SET {sets} WHERE kb=? AND key=?", (*cols.values(), item.kb, item.key)
        )
        new = self.get(item.kb, item.key)
        assert new is not None
        return new

    def counts(self, kb: str) -> dict[str, int]:
        rows = self._db.execute("SELECT status, count(*) n FROM videos WHERE kb=? GROUP BY status", (kb,))
        return {r["status"]: r["n"] for r in rows}

    def content_sha(self, kb: str, key: str) -> str | None:
        r = self._db.execute("SELECT content_sha256 FROM videos WHERE kb=? AND key=?", (kb, key)).fetchone()
        return r["content_sha256"] if r else None

    def last_errors(self, kb: str, limit: int = 20) -> list[Mapping[str, Any]]:
        rows = self._db.execute(
            "SELECT key, status, attempts, error_class, last_error, next_attempt_at FROM videos"
            " WHERE kb=? AND error_class IS NOT NULL AND status IN ('retry','dead','gone')"
            " ORDER BY updated_at DESC LIMIT ?",
            (kb, limit),
        )
        return [dict(r) for r in rows]

    # ------------------------------------------------------------ fingerprints, runs, events
    def record_fingerprints(self, kb: str, key: str, fps: Mapping[str, str]) -> None:
        with self._tx():
            for stage, fp in fps.items():
                self._db.execute("INSERT OR REPLACE INTO stages VALUES (?,?,?,?)", (kb, key, stage, fp))

    def stage_fingerprints(self, kb: str, key: str) -> dict[str, str]:
        rows = self._db.execute("SELECT stage, fingerprint FROM stages WHERE kb=? AND key=?", (kb, key))
        return {r["stage"]: r["fingerprint"] for r in rows}

    def begin_run(self, kb: str, command: str) -> RunId:
        run_id = new_run_id()
        self._db.execute(
            "INSERT INTO runs(run_id,kb,command,started_at) VALUES (?,?,?,?)",
            (run_id, kb, command, _iso(utcnow())),
        )
        return run_id

    def end_run(self, report: RunReport) -> None:
        self._db.execute(
            "UPDATE runs SET finished_at=?, report_json=? WHERE run_id=?",
            (_iso(report.finished_at), report.model_dump_json(), report.run_id),
        )

    def last_run(self, kb: str) -> RunReport | None:
        r = self._db.execute(
            "SELECT report_json FROM runs WHERE kb=? AND report_json IS NOT NULL"
            " ORDER BY started_at DESC LIMIT 1",
            (kb,),
        ).fetchone()
        return RunReport.model_validate_json(r["report_json"]) if r else None

    def event(
        self,
        run: str,
        kb: str,
        level: str,
        message: str,
        *,
        key: str | None = None,
        stage: str | None = None,
        error: ErrorClass | None = None,
    ) -> None:
        self._db.execute(
            "INSERT INTO events VALUES (?,?,?,?,?,?,?,?)",
            (_iso(utcnow()), run, kb, key, level, stage, error.value if error else None, message[:2000]),
        )

    @contextmanager
    def _tx(self) -> Generator[None]:
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        self._db.execute("COMMIT")
