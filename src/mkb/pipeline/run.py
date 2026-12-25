"""The run loop: collect -> process (one coroutine per video, on lanes) -> wiki -> index -> manifest + log.
The only module that knows stage order (ADR-022)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import signal
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, Final

from mkb import __version__
from mkb.core.config import Secrets, Settings
from mkb.core.errors import (
    POLICY,
    Blocked,
    BreakerOpen,
    BudgetExceeded,
    ConfigError,
    ErrorClass,
    ExtractorBroken,
    ItemError,
    PolicyError,
    ProviderUnavailable,
    RateLimited,
    classify,
)
from mkb.core.fsutil import Workspace, fingerprint, sha256_file
from mkb.core.models import (
    Attribution,
    Availability,
    FileChange,
    FrameObservations,
    ItemState,
    KbSnapshot,
    ManifestRow,
    MediaBundle,
    Provenance,
    RunReport,
    Sampled,
    SpeechGate,
    ToolInfo,
    Transcript,
    Usage,
    VideoMeta,
    VideoRecord,
    VideoSummary,
)
from mkb.core.paths import MediaStore, find_sidecar, move_note_pair, relocate_by_uid
from mkb.core.protocols import Collector, Downloader, Llm, SearchIndex, Transcriber, WikiCompiler
from mkb.core.status import Status
from mkb.core.types import DataPolicy, Gap, Kind, Lane, LlmRole, Order, utcnow
from mkb.extract import frames as frames_mod
from mkb.extract import stt as stt_mod
from mkb.extract import vad as vad_mod
from mkb.extract.audio import extract_audio, probe_duration
from mkb.extract.captions import transcript_from_captions
from mkb.extract.prompts import prompt_sha
from mkb.extract.summarize import summarize
from mkb.extract.vision import observe_frames
from mkb.kb.manifest import read_records
from mkb.kb.render import (
    render_indexes,
    render_log_entry,
    render_manifest,
    render_note,
    render_sidecar,
    timeline_of,
)
from mkb.kb.write import KbWriter
from mkb.llm.localserver import LocalServer
from mkb.pipeline.registry import COLLECTOR_FOR, DOWNLOADER_ORDER, FALLBACK_DOWNLOADER, PROVIDERS, build
from mkb.pipeline.tags import retag, source_tags
from mkb.runtime.lanes import Flow, Lanes, Stage
from mkb.runtime.pacing import Breaker, Pacer
from mkb.state.store import StateStore

log = logging.getLogger("mkb.pipeline.run")
RETRY_BASE_S: Final = 300.0
RETRY_CAP_S: Final = 86400.0
EXTRACTION_STAGES: Final = ("transcribe", "frames", "observe")


# ---------------------------------------------------------------- providers (lazy, one per kind)


class Providers:
    """Builds each provider on first use, so a missing Mac extra fails only when its stage runs."""

    def __init__(
        self, settings: Settings, secrets: Secrets, overrides: Mapping[tuple[Kind, str], str] | None = None
    ) -> None:
        self.settings, self.secrets = settings, secrets
        table = dict(PROVIDERS)
        table[("transcriber", "default")] = PROVIDERS[("transcriber", settings.stt.resolved())]
        table.update(overrides or {})
        self.table: dict[tuple[Kind, str], str] = table
        self._cache: dict[tuple[str, str], Any] = {}

    def _get[P](self, kind: Kind, name: str, proto: type[P], **kw: Any) -> P:
        key = (kind, name + repr(sorted(kw.items())))
        if key not in self._cache:
            self._cache[key] = build(
                kind, name, self.settings, self.secrets, proto, providers=self.table, **kw
            )
        return self._cache[key]

    def collector(self, name: str) -> Collector:
        return self._get("collector", name, Collector)

    def downloader(self, name: str) -> Downloader:
        return self._get("downloader", name, Downloader)

    def transcriber(self) -> Transcriber:
        return self._get("transcriber", "default", Transcriber)

    def llm(self, role: LlmRole) -> Llm:
        return self._get("llm", "default", Llm, target=self.settings.llm.target(role))

    def search(self) -> SearchIndex:
        return self._get("search", "default", SearchIndex)

    def wiki(self) -> WikiCompiler:
        return self._get("wiki", "default", WikiCompiler)

    def fingerprints(self) -> dict[str, str]:
        """Stage fingerprints from configured identities (not runtime objects), so they are computable
        without loading models. A change re-runs that stage and everything downstream (§14.2)."""
        s, llm = self.settings, self.settings.llm
        model = {"local": llm.local_model, "openrouter": llm.openrouter_model, "external": "external"}
        t = fingerprint(
            "transcribe",
            self.table[("transcriber", "default")],
            s.stt.resolved(),
            s.stt.model,
            stt_mod.PARAKEET,
            stt_mod.WHISPER,
            stt_mod.MIN_LOGPROB,
            stt_mod.MAX_NO_SPEECH_PROB,
            vad_mod.VERSION,
            vad_mod.THRESHOLD,
            vad_mod.MIN_SPEECH_S,
        )
        f = fingerprint("frames", frames_mod.VERSION, s.frames.scan_fps)
        o = fingerprint(
            "observe",
            self.table[("llm", "default")],
            llm.vision,
            model[llm.vision],
            prompt_sha("observe_system.md.j2", "observe_user.md.j2"),
        )  # not the frames fingerprint: an unchanged frame set keeps its observations (_stage_visual)
        sm = fingerprint(
            "summary",
            self.table[("llm", "default")],
            llm.summary,
            model[llm.summary],
            prompt_sha("summary_system.md.j2", "summary_user.md.j2"),
            t,
            o,
        )
        return {"transcribe": t, "frames": f, "observe": o, "summary": sm}


# ---------------------------------------------------------------- outcomes


@dataclass(frozen=True, slots=True)
class Done:
    record: VideoRecord
    adopted: bool


@dataclass(frozen=True, slots=True)
class Failed:
    error: ItemError


type Outcome = Done | Failed


@dataclass
class Tally:
    usage_usd: float = 0.0
    breaker_tripped: bool = False
    budget_exceeded: bool = False
    interrupted: bool = False
    outcomes: Counter[str] = field(default_factory=Counter[str])


@dataclass(eq=False)
class Job:
    """One video in the streaming pipeline. Each stage fills its fields; `outcome` ends the walk."""

    item: ItemState
    prior: VideoRecord | None = None
    reuse: VideoRecord | None = None  # transcript to reuse (fingerprint matches)
    rec: VideoRecord | None = None  # built (or adopted) record, waiting for its summary
    adopted: bool = False
    ws: Workspace | None = None
    media: MediaBundle | None = None
    transcript: Transcript | None = None
    stt_tool: ToolInfo | None = None
    sampled: Sampled | None = None
    outcome: Outcome | None = None

    def close(self) -> None:
        if self.ws is not None:
            self.ws.__exit__(None, None, None)
            self.ws = None


# ---------------------------------------------------------------- the run


class Run:
    def __init__(
        self,
        kb: str,
        settings: Settings,
        providers: Providers,
        store: StateStore,
        run_id: str,
        now: datetime,
        lanes: Lanes | None = None,
        *,
        force: bool = False,
        order: Order = Order.OLDEST,
    ) -> None:
        self.kb, self.settings, self.p, self.store, self.run_id, self.now = (
            kb,
            settings,
            providers,
            store,
            run_id,
            now,
        )
        self.kb_dir = settings.kb_dir(kb)
        self.media = MediaStore(self.kb_dir)
        self.writer = KbWriter(self.kb_dir, now)
        self.lanes = lanes or Lanes(settings.lanes)
        self.flow: Flow[Job] | None = None
        self._task: asyncio.Task[None] | None = None
        self.pacer = Pacer(settings.ratelimit.download_gap_s)
        self.breaker = Breaker(settings.ratelimit.breaker_threshold)
        self.fps = providers.fingerprints()
        self.tally = Tally()
        self._vad: vad_mod.SpeechGater | None = None
        self.changed: list[str] = []
        self.force = force
        self.order = order
        self.seen_creators: dict[str, str] = {}
        self._creator_votes: dict[str, Counter[str]] = {}

    # ------------------------------------------------------------ collect
    def collect(self, only_source: str | None = None) -> int:
        new_total = 0
        for src in self.settings.kb(self.kb).sources:
            if only_source and src.id != only_source:
                continue
            collector = self.p.collector(COLLECTOR_FOR[src.kind])
            known, cursor = self.store.load_cursor(self.kb, src.id, 1)
            cursor = cursor if known else None
            while True:
                try:
                    page = collector.discover(self.kb, src, cursor)
                except ItemError as e:
                    self.store.event(
                        self.run_id, self.kb, "error", f"collect {src.id}: {e}", error=e.error_class
                    )
                    log.warning("collect %s failed: %s", src.id, e)
                    break
                kept = tuple(d for d in page.items if src.keeps(d))
                new, _ = self.store.upsert_discovered(self.kb, kept)
                new_total += new
                self._record_creators(kept)
                self.store.save_cursor(self.kb, src.id, 1, page.next_cursor)
                if page.next_cursor is None:
                    break
                cursor = page.next_cursor
        return new_total

    def _record_creators(self, items: Sequence[Any]) -> None:
        for d in items:
            c = getattr(d, "creator", None)
            if c is None or not c.platform_user_id or not c.handle:
                continue
            counts = self._creator_votes.setdefault(c.platform_user_id, Counter())
            counts[c.handle] += 1
            self.seen_creators[c.platform_user_id] = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[
                0
            ][0]

    def _retag(self) -> None:
        """Config tags changed, or an item was seen in another source: rewrite the affected notes."""
        cfg = self.settings.kb(self.kb)
        stale = [
            new
            for r in read_records(self.kb_dir)
            if (new := retag(cfg, self.store, self.kb, r)).tags != r.tags
        ]
        written = self.writer.apply([c for r in stale for c in (render_note(r, self.kb), render_sidecar(r))])
        self.changed += written.written

    def _apply_renames(self) -> None:
        changed = relocate_by_uid(self.kb_dir, self.seen_creators)
        if not changed:
            return
        recs = [r for r in read_records(self.kb_dir) if r.attribution.video_id in set(changed)]
        written = self.writer.apply([c for r in recs for c in (render_note(r, self.kb), render_sidecar(r))])
        self.changed += written.written

    # ------------------------------------------------------------ process
    def write_lock(self) -> contextlib.AbstractContextManager[None]:
        """Short critical section for bundle and state writes; `mkb fill put` interleaves between them."""
        return self.store.write_lock(self.settings.project.lock_timeout_s)

    def _flow(self) -> Flow[Job]:
        cfg = self.settings.lanes
        steps: list[tuple[str, Callable[[Job], Awaitable[bool]], int]] = [
            ("download", self._stage_download, 1),  # one IO thread; the pacer spaces downloads
            ("transcribe", self._stage_transcribe, cfg.cpu),
            ("visual", self._stage_visual, cfg.net),
            ("summary", self._stage_summary, cfg.net),
        ]
        return Flow([Stage(name, self._isolated(fn), n, cfg.buffer) for name, fn, n in steps])

    def _isolated(self, fn: Callable[[Job], Awaitable[bool]]) -> Callable[[Job], Awaitable[bool]]:
        """A failing item ends with a Failed outcome; only run-level errors stop the flow."""

        async def step(job: Job) -> bool:
            try:
                return await fn(job)
            except ItemError as e:
                job.outcome = Failed(e)
            except (BreakerOpen, BudgetExceeded, ConfigError, PolicyError, ProviderUnavailable):
                raise  # run-level: stop the whole run
            except Exception as e:  # anything an adapter let escape: classify, never crash the run
                log.exception("unexpected error on %s", job.item.key)
                job.outcome = Failed(classify(e))
            return False

        return step

    async def process(self, limit: int) -> None:
        """Stream up to `limit` items through download, transcribe, visual, summary. An item moves to
        its next stage as soon as one is free; each is committed as soon as it finishes."""
        self.flow = flow = self._flow()
        self._task = asyncio.current_task()
        loop = asyncio.get_running_loop()
        with contextlib.suppress(NotImplementedError, RuntimeError):  # not the main thread
            loop.add_signal_handler(signal.SIGTERM, self.stop)
        try:
            try:
                async with asyncio.TaskGroup() as tg:
                    for item in self.store.next_batch(self.kb, limit=limit, now=utcnow(), order=self.order):
                        await flow.admit()  # backpressure: claim the next item only when it can enter
                        self.breaker.check()
                        self._check_budget()
                        claimed = self.store.transition(item, Status.PROCESSING)
                        tg.create_task(self._item(Job(claimed)))
            except* BreakerOpen:
                self.tally.breaker_tripped = True
            except* BudgetExceeded:
                self.tally.budget_exceeded = True
        except asyncio.CancelledError:
            if not self.tally.interrupted:
                raise  # not ours (Ctrl-C): asyncio.run turns it into KeyboardInterrupt
            if (task := asyncio.current_task()) is not None:
                task.uncancel()
        finally:
            with contextlib.suppress(NotImplementedError, RuntimeError):
                loop.remove_signal_handler(signal.SIGTERM)
            with self.write_lock():
                self.store.recover(self.settings.project.tmp_dir)

    def stop(self) -> None:
        """SIGTERM: cancel every in-flight item. Committed items stay; the rest go back to pending."""
        self.tally.interrupted = True
        if self._task is not None:
            self._task.cancel()

    async def _item(self, job: Job) -> None:
        assert self.flow is not None
        try:
            await self.flow.walk(job)
        finally:
            job.close()
        if job.outcome is not None:
            with self.write_lock():
                self.commit(job.item, job.outcome)

    def commit(self, item: ItemState, outcome: Outcome) -> None:
        """Loop thread: the single writer of state."""
        match outcome:
            case Done(record=rec):
                sha = self._write_record(rec)
                self.store.transition(
                    item,
                    Status.DONE,
                    gaps=rec.gaps(),
                    note_path=rec.note_relpath(),
                    content_sha256=sha,
                    error_class=None,
                    last_error=None,
                    attempts=0,
                )
                self.store.record_fingerprints(self.kb, item.key, rec.provenance.fingerprints)
                self.tally.outcomes["adopted" if outcome.adopted else "done"] += 1
            case Failed(error=err):
                pol = POLICY[err.error_class]
                self.store.event(self.run_id, self.kb, "error", str(err), key=item.key, error=err.error_class)
                attempts = item.attempts + 1
                if pol.gone:
                    self._mark_gone(item, str(err))
                    self.store.transition(
                        item,
                        Status.GONE,
                        error_class=err.error_class,
                        last_error=str(err)[:500],
                        attempts=attempts,
                    )
                elif pol.item_retry and attempts < self.settings.ratelimit.max_attempts:
                    delay = min(RETRY_BASE_S * 2 ** (attempts - 1), RETRY_CAP_S) * random.uniform(0.8, 1.2)
                    self.store.transition(
                        item,
                        Status.RETRY,
                        error_class=err.error_class,
                        last_error=str(err)[:500],
                        attempts=attempts,
                        next_attempt_at=utcnow() + timedelta(seconds=delay),
                    )
                else:
                    self.store.transition(
                        item,
                        Status.DEAD,
                        error_class=err.error_class,
                        last_error=str(err)[:500],
                        attempts=attempts,
                    )
                self.tally.outcomes[err.error_class.value] += 1

    def _write_record(self, rec: VideoRecord) -> str:
        old = find_sidecar(self.kb_dir, rec.attribution.video_id)
        dest = self.kb_dir / rec.sidecar_relpath()
        if old is not None and old.resolve() != dest.resolve():
            move_note_pair(old, dest)
        rec = retag(self.settings.kb(self.kb), self.store, self.kb, rec)
        report = self.writer.apply([render_note(rec, self.kb), render_sidecar(rec)])
        self.changed += report.written
        return sha256_file(self.kb_dir / rec.note_relpath())

    def _mark_gone(self, item: ItemState, reason: str) -> None:
        side = self._sidecar(item, self.kb_dir)
        if side is None:
            return
        rec = VideoRecord.model_validate_json(side.read_text())
        gone = Availability(status="gone", checked_at=self.now, reason=reason[:200])
        rec = rec.model_copy(
            update={"attribution": rec.attribution.model_copy(update={"availability": gone})}
        )
        self._write_record(rec.roundtrip())

    # ------------------------------------------------------------ one video
    def _sidecar(self, item: ItemState, kb_dir: Path) -> Path | None:
        return find_sidecar(kb_dir, item.discovered.video_id)

    def _find_sidecar(self, item: ItemState) -> VideoRecord | None:
        dirs = [self.kb_dir, *sorted(d for d in self.settings.project.kbs_dir.glob("*") if d != self.kb_dir)]
        for d in dirs:
            side = self._sidecar(item, d)
            if side is not None:
                try:
                    return VideoRecord.model_validate_json(side.read_text())
                except ValueError:
                    continue
        return None

    def _attribution(self, item: ItemState, base: Attribution | None, meta: Any) -> Attribution:
        refs = self.store.refs(self.kb, item.key) or (item.discovered.ref,)
        if base is not None:
            avail = base.availability
            if avail.status != "available":
                avail = Availability(status="available", checked_at=self.now)
            return base.model_copy(update={"collections": refs, "availability": avail})
        d = item.discovered
        return Attribution(
            platform=d.platform,
            video_id=d.video_id,
            canonical_url=d.url,
            creator=meta.creator,
            posted_at=meta.posted_at,
            collected_at=self.now,
            collections=refs,
            availability=Availability(status="available", checked_at=self.now),
        )

    def _adopt(self, job: Job) -> bool:
        """Reuse a matching sidecar. Returns True when nothing needs extracting: the job either has an
        outcome or a record that only needs its summary."""
        item = job.item
        job.prior = prior = self._find_sidecar(item)
        reusable = None if self.force else prior
        stages = ("transcribe", "frames") if self.settings.llm.vision == "external" else EXTRACTION_STAGES
        if reusable is not None and all(
            reusable.provenance.fingerprints.get(s) == self.fps[s] for s in stages
        ):
            rec = reusable.model_copy(
                update={"attribution": self._attribution(item, reusable.attribution, reusable.meta)}
            ).roundtrip()
            summary_ok = reusable.provenance.fingerprints.get("summary") == self.fps["summary"]
            frames_kept = (
                self.settings.llm.vision == "external"
                and Gap.VISUAL in reusable.gaps()
                and self.media.find_frames(item.discovered.video_id)
            )
            if (summary_ok and not reusable.gaps()) or frames_kept:
                job.outcome = Done(rec, adopted=True)
                return True
            if Gap.VISUAL not in reusable.gaps() and Gap.TRANSCRIPT not in reusable.gaps():
                if not self.settings.llm.summarize:
                    job.outcome = Done(rec, adopted=True)
                else:
                    job.rec, job.adopted = rec, True
                return True
        if (
            reusable is not None
            and reusable.provenance.fingerprints.get("transcribe") == self.fps["transcribe"]
            and Gap.TRANSCRIPT not in reusable.gaps()
        ):
            job.reuse = reusable
        return False

    async def _stage_download(self, job: Job) -> bool:
        if self._adopt(job):
            return job.outcome is None
        self.breaker.check()  # another item may have tripped it while this one waited
        job.ws = Workspace.create(self.settings.project.tmp_dir, self.run_id, job.item.key).__enter__()
        job.media = await self._download(job.item, job.ws)
        return True

    async def _download(self, item: ItemState, ws: Workspace) -> MediaBundle:
        prior = self._find_sidecar(item)
        c = item.discovered.creator or (prior.attribution.creator if prior else None)
        handle, uid = (c.handle, c.platform_user_id) if c else (None, None)
        root = self.media.get(item.discovered.video_id, handle, uid)
        media = None
        if root is not None:
            video, images, audio = self.media.split(root)
            meta = prior.meta if prior is not None else VideoMeta.from_info({}, item.discovered, self.now)
            if video is not None:
                media = MediaBundle(video=video, info=meta, tool="kept-media")
            elif images:
                media = MediaBundle(video=None, images=images, audio_src=audio, info=meta, tool="kept-media")
        if media is None:
            media = await self._fetch_media(item, ws)
            video, images, audio = self.media.put(
                handle,
                uid,
                item.discovered.video_id,
                video=media.video,
                images=media.images,
                audio=media.audio_src,
            )
            media = media.model_copy(update={"video": video, "images": images, "audio_src": audio})
        if media.info.duration_s is None and media.video is not None:
            dur = await self.lanes.run(Lane.CPU, probe_duration, media.video)
            media = media.model_copy(update={"info": media.info.model_copy(update={"duration_s": dur})})
        if media.images and media.info.duration_s is None:
            media = media.model_copy(
                update={"info": media.info.model_copy(update={"duration_s": float(len(media.images))})}
            )
        return media

    async def _fetch_media(self, item: ItemState, ws: Workspace) -> MediaBundle:
        d = item.discovered
        dl = next((x for x in (self.p.downloader(n) for n in DOWNLOADER_ORDER) if x.can_fetch(d)), None)
        if dl is None:
            dl = self.p.downloader("ytdlp")
        local = dl.name == "local-file"
        try:
            if local:
                media = await self.lanes.run(Lane.IO, dl.fetch, d, ws)
            else:
                async with self.pacer:
                    try:
                        media = await self.lanes.run(Lane.IO, dl.fetch, d, ws)
                    except ExtractorBroken:
                        fb = self.p.downloader(FALLBACK_DOWNLOADER)
                        if fb is dl:
                            raise
                        media = await self.lanes.run(Lane.IO, fb.fetch, d, ws)
                self.breaker.ok()
        except (RateLimited, Blocked):
            self.breaker.fail()  # raises BreakerOpen at the threshold; the item then returns to pending
            raise
        return media

    def vad(self) -> vad_mod.SpeechGater:
        if self._vad is None:
            self._vad = vad_mod.SpeechGater()
        return self._vad

    async def _transcribe(
        self, media: MediaBundle, audio: Path | None, gate: SpeechGate, reuse: VideoRecord | None
    ) -> tuple[Transcript, ToolInfo | None]:
        if reuse is not None:
            return reuse.transcript, reuse.provenance.tools.get("transcribe")
        if audio is None:
            return Transcript(source="none", skipped_reason="no_audio"), None
        if not gate.has_speech:
            # skip platform captions too: lyric tracks on music-only clips are not speech
            return Transcript(source="none", skipped_reason="no_speech", speech_s=gate.speech_s), None
        caps = transcript_from_captions(media.captions, media.info.language_hint)
        if caps is not None:
            segs = stt_mod.filter_segments(
                caps.segments, SpeechGate(speech_s=0, windows=(), has_speech=True), media.info.duration_s
            )
            return caps.model_copy(update={"segments": segs, "speech_s": gate.speech_s}), ToolInfo(
                name="tiktok-captions", version=media.tool
            )
        tr = self.p.transcriber()
        t = await self.lanes.run(tr.lane, tr.transcribe, audio, gate, media.info.language_hint)
        segs = stt_mod.filter_segments(t.segments, gate, media.info.duration_s)
        if not any(s.dropped is None for s in segs):
            return (
                Transcript(source="none", skipped_reason="no_speech", segments=segs, speech_s=gate.speech_s),
                ToolInfo(name=tr.name, version=tr.version(), data_policy=tr.data_policy),
            )
        return t.model_copy(update={"segments": segs, "speech_s": gate.speech_s}), ToolInfo(
            name=tr.name, version=tr.version(), data_policy=tr.data_policy
        )

    def _check_budget(self) -> None:
        """Before every paid call: an over-budget run stops; in-flight items return to pending."""
        if self.tally.budget_exceeded:
            raise BudgetExceeded(f"llm.max_usd_per_run ${self.settings.llm.max_usd_per_run} reached")

    def _spend(self, usage: Usage) -> None:
        self.tally.usage_usd += usage.cost_usd or 0.0
        if self.tally.usage_usd >= self.settings.llm.max_usd_per_run > 0:
            self.tally.budget_exceeded = True

    async def _observe(
        self, sampled: Sampled, media: MediaBundle
    ) -> tuple[FrameObservations | None, ToolInfo | None]:
        if not sampled.frames:
            return None, None
        self._check_budget()
        try:
            llm = self.p.llm("vision")
        except ProviderUnavailable as e:
            log.warning("observe skipped: %s", e)
            return None, None
        try:
            obs, usage = await self.lanes.run(
                llm.lane, observe_frames, llm, sampled.frames, media.info, self.settings.frames.batch
            )
        except ItemError as e:
            log.warning("observe failed (%s): %s", type(e).__name__, e)
            return None, None
        self._spend(usage)
        return obs, ToolInfo(name=llm.endpoint, version=llm.version(), data_policy=llm.data_policy)

    def _summarizes(self, rec: VideoRecord) -> bool:
        return self.settings.llm.summarize and Gap.VISUAL not in rec.gaps() and bool(timeline_of(rec).events)

    async def _summary(self, rec: VideoRecord) -> tuple[VideoSummary | None, ToolInfo | None]:
        tl = timeline_of(rec)
        self._check_budget()
        llm = self.p.llm("summary")
        cfg = self.settings.kb(self.kb)
        try:
            done = await self.lanes.run(
                llm.lane,
                partial(
                    summarize,
                    vocabulary=cfg.tags,
                    source_tags=source_tags(cfg, self.store, self.kb, rec),
                ),
                llm,
                rec.meta,
                rec.transcript,
                tl,
            )
        except ItemError as e:
            log.warning("summary failed (%s): %s", type(e).__name__, e)
            return None, None
        self._spend(done.usage)
        return done.value, ToolInfo(name=llm.endpoint, version=llm.version(), data_policy=llm.data_policy)

    def _with_summary(
        self, rec: VideoRecord, summary: VideoSummary | None, tool: ToolInfo | None
    ) -> VideoRecord:
        gaps = set(rec.provenance.gaps) - {Gap.SUMMARY}
        tl_has_content = bool(timeline_of(rec).events)
        if summary is None and tl_has_content:
            gaps.add(Gap.SUMMARY)
        tools = dict(rec.provenance.tools)
        if tool is not None:
            tools["summary"] = tool
        fps = {**rec.provenance.fingerprints, "summary": self.fps["summary"]}
        prov = rec.provenance.model_copy(
            update={"gaps": tuple(sorted(gaps)), "tools": tools, "fingerprints": fps, "run_id": self.run_id}
        )
        return rec.model_copy(update={"summary": summary, "provenance": prov}).roundtrip()

    async def _stage_transcribe(self, job: Job) -> bool:
        if job.rec is not None:
            return True
        assert job.media is not None and job.ws is not None
        media, ws = job.media, job.ws
        audio = await self.lanes.run(Lane.CPU, extract_audio, media, ws)
        gate = await self.lanes.run(Lane.CPU, self.vad().gate, audio)
        frames_task = asyncio.create_task(
            self.lanes.run(Lane.CPU, frames_mod.sample_frames, media, ws, self.settings.frames)
        )
        try:
            job.transcript, job.stt_tool = await self._transcribe(media, audio, gate, job.reuse)
            job.sampled = await frames_task
        finally:
            if not frames_task.done():
                frames_task.cancel()
        return True

    async def _stage_visual(self, job: Job) -> bool:
        if job.rec is not None:
            return True
        assert job.media is not None and job.sampled is not None and job.transcript is not None
        item, media, sampled = job.item, job.media, job.sampled
        if (kept := self._unchanged_frames(job)) is not None:
            job.close()
            job.outcome = Done(kept, adopted=False)
            return False
        if self.settings.llm.vision == "external" and sampled.frames:
            c = media.info.creator
            handle, uid = (c.handle, c.platform_user_id) if c else (None, None)
            kept = self.media.put_frames(
                handle, uid, item.discovered.video_id, [f.path for f in sampled.frames]
            )
            sampled = sampled.model_copy(
                update={
                    "frames": tuple(
                        f.model_copy(update={"path": p}) for f, p in zip(sampled.frames, kept, strict=True)
                    )
                }
            )
            obs, obs_tool = None, None
        else:
            obs, obs_tool = await self._observe(sampled, media)
        job.close()  # frames are observed or kept; scratch is no longer needed
        gaps: set[Gap] = set()
        if sampled.frames and obs is None:
            gaps.add(Gap.VISUAL)
        tools: dict[str, ToolInfo] = {
            "downloader": ToolInfo(name=media.tool.split("/")[0], version=media.tool),
            "vad": ToolInfo(name="silero-onnx", version=self.vad().version()),
            "frames": ToolInfo(name="ffmpeg", version=frames_mod.VERSION),
        }
        if job.stt_tool:
            tools["transcribe"] = job.stt_tool
        if obs_tool:
            tools["observe"] = obs_tool
        fps = {k: v for k, v in self.fps.items() if k != "summary"}
        if Gap.VISUAL in gaps:
            fps.pop("observe")
        base = job.prior.attribution if job.prior is not None else None
        job.rec = VideoRecord(
            key=item.key,
            attribution=self._attribution(item, base, media.info),
            meta=media.info,
            transcript=job.transcript,
            frames=sampled.frames,
            scenes=sampled.scenes,
            observations=obs,
            provenance=Provenance(
                mkb_version=__version__,
                run_id=self.run_id,
                tools=tools,
                fingerprints=fps,
                gaps=tuple(sorted(gaps)),
            ),
        ).roundtrip()
        if self._summarizes(job.rec):
            # checkpoint: a restart resumes this item at its summary (the summary gap re-queues it)
            with self.write_lock():
                self._write_record(self._with_summary(job.rec, None, None))
        return True

    def _unchanged_frames(self, job: Job) -> VideoRecord | None:
        """Re-extracted frames identical to the prior record's (same times and image hashes), with the
        transcript reused: keep the prior record and stamp the new frames fingerprint, so a frames
        version bump re-runs visual and summary only where the frame set actually changed."""
        prior, sampled = job.prior, job.sampled
        if prior is None or sampled is None or job.reuse is None or Gap.VISUAL in prior.gaps():
            return None
        if [(f.t_s, f.sha1) for f in prior.frames] != [(f.t_s, f.sha1) for f in sampled.frames]:
            return None
        tool = ToolInfo(name="ffmpeg", version=frames_mod.VERSION)
        prov = prior.provenance.model_copy(
            update={
                "fingerprints": {**prior.provenance.fingerprints, "frames": self.fps["frames"]},
                "tools": {**prior.provenance.tools, "frames": tool},
                "run_id": self.run_id,
            }
        )
        attribution = self._attribution(job.item, prior.attribution, prior.meta)
        return prior.model_copy(update={"provenance": prov, "attribution": attribution}).roundtrip()

    async def _stage_summary(self, job: Job) -> bool:
        assert job.rec is not None
        summary, tool = await self._summary(job.rec) if self._summarizes(job.rec) else (None, None)
        job.outcome = Done(self._with_summary(job.rec, summary, tool), adopted=job.adopted)
        return False

    # ------------------------------------------------------------ finalize
    def snapshot(self) -> KbSnapshot:
        cfg = self.settings.kb(self.kb)
        recs = read_records(self.kb_dir)
        statuses = {i.key: i.status for i in self.store.items(self.kb)}
        return KbSnapshot(
            name=self.kb,
            title=cfg.title,
            description=cfg.description,
            source_ids=tuple(s.id for s in cfg.sources),
            records=tuple(recs),
            statuses=statuses,
            tag_groups=cfg.tags,
        )

    def finalize(self, *, wiki_llm: bool) -> KbSnapshot:
        """One critical section: renames, retags, manifest, indexes, wiki. Puts wait for it (long only
        when wiki synthesis calls an LLM)."""
        with self.write_lock():
            return self._finalize(wiki_llm=wiki_llm)

    def _finalize(self, *, wiki_llm: bool) -> KbSnapshot:
        self._apply_renames()
        self._retag()
        snap = self.snapshot()
        rows = [
            ManifestRow.project(
                r, snap.statuses.get(r.key, Status.DONE), sha256_file(self.kb_dir / r.note_relpath())
            )
            for r in snap.records
        ]
        changes: list[FileChange] = [render_manifest(rows), *render_indexes(snap, self.settings.config_sha())]
        wiki = self.p.wiki()
        llm = self.p.llm("wiki") if wiki_llm and snap.records else None
        changes += wiki.compile(snap, self.kb_dir, llm)
        self.changed += self.writer.apply(changes).written
        return snap


# ---------------------------------------------------------------- sync entry point


@dataclass(frozen=True, slots=True)
class RunOptions:
    collect: bool = True
    process: bool = True
    wiki: bool = True
    wiki_llm: bool = True
    index: bool = True
    embed: bool = True
    limit: int | None = None
    source: str | None = None
    command: str = "run"
    force: bool = False  # re-extract from kept media even when fingerprints match
    order: Order = Order.OLDEST


def run_kb(
    kb: str,
    settings: Settings,
    secrets: Secrets,
    opts: RunOptions = RunOptions(),
    overrides: Mapping[tuple[Kind, str], str] | None = None,
    lanes: Lanes | None = None,
) -> RunReport:
    """Sync entry point used by the CLI and tests: lock, recover, collect, process, finalize, index, log."""
    settings.kb(kb)  # ConfigError early for an unknown KB
    store = StateStore(settings.project.state_dir / "mkb.db")
    t0 = time.monotonic()
    providers = Providers(settings, secrets, overrides)
    try:
        with store.run_lock():
            with store.write_lock(settings.project.lock_timeout_s):
                store.recover(settings.project.tmp_dir)
            run_id = store.begin_run(kb, opts.command)
            run = Run(
                kb, settings, providers, store, run_id, utcnow(), lanes, force=opts.force, order=opts.order
            )
            discovered = run.collect(opts.source) if opts.collect else 0
            with contextlib.ExitStack() as stack:
                if (opts.process or opts.wiki) and _needs_local_server(settings, providers):
                    stack.enter_context(
                        LocalServer(settings.llm.local_model, settings.project.state_dir / "logs")
                    )
                _process_and_finalize(run, opts, secrets)
            index_ok = True
            if opts.index:
                try:
                    run.p.search().sync(kb, run.kb_dir, settings.kb(kb).description, embed=opts.embed)
                except Exception as e:  # search is rebuildable; never lose a run's results over it
                    index_ok = False
                    store.event(run_id, kb, "warning", f"index failed: {e}")
                    log.warning("qmd index failed: %s", e)
            report = RunReport(
                run_id=run_id,
                kb=kb,
                command=opts.command,
                counts=store.counts(kb),
                discovered=discovered,
                breaker_tripped=run.tally.breaker_tripped,
                budget_exceeded=run.tally.budget_exceeded,
                interrupted=run.tally.interrupted,
                duration_s=time.monotonic() - t0,
                changed_files=len(set(run.changed)),
                cost_usd=round(run.tally.usage_usd, 4),
                finished_at=utcnow(),
            )
            if report.changed_files:
                with run.write_lock():
                    run.writer.append_log(report.finished_at.date().isoformat(), render_log_entry(report))
            store.end_run(report)
            if not index_ok:
                log.warning("run finished; search index is stale (mkb index %s)", kb)
            return report
    finally:
        store.close()


def _process_and_finalize(run: Run, opts: RunOptions, secrets: Secrets) -> None:
    settings, providers = run.settings, run.p
    if opts.process:
        roles: list[LlmRole] = []
        if settings.llm.vision != "external":
            roles.append("vision")
        if settings.llm.summarize:
            roles.append("summary")
        for role in roles:  # preflight: config, key and policy errors surface now
            try:
                providers.llm(role)
            except ProviderUnavailable as e:
                if role == "summary":
                    raise
                log.warning("vision unavailable (%s); items will keep a visual gap", e)
        try:
            asyncio.run(run.process(opts.limit or settings.ratelimit.max_downloads_per_run))
        except KeyboardInterrupt:
            run.tally.interrupted = True
        finally:
            run.lanes.shutdown(wait=True)  # drain lane threads before scratch is wiped
            with run.write_lock():
                run.store.recover(settings.project.tmp_dir)
    if opts.wiki or opts.process:
        run.finalize(wiki_llm=opts.wiki and opts.wiki_llm and _llm_ok(settings, secrets, providers))


def _needs_local_server(settings: Settings, providers: Providers) -> bool:
    real = providers.table[("llm", "default")] == PROVIDERS[("llm", "default")]
    roles = [settings.llm.vision, settings.llm.wiki]
    if settings.llm.summarize:
        roles.append(settings.llm.summary)
    return real and "local" in roles


def _llm_ok(settings: Settings, secrets: Secrets, providers: Providers) -> bool:
    """Wiki synthesis is optional: skip it (deterministic pages still compile) when its LLM is unusable."""
    if settings.llm.wiki == "external":
        return False
    try:
        providers.llm("wiki")
        return True
    except Exception as e:
        log.info("wiki synthesis skipped: %s", e)
        return False


def render_all(kb: str, settings: Settings) -> int:
    """`mkb render`: re-resolve tags and re-render every note from sidecars (no network, no models)."""
    kb_dir = settings.kb_dir(kb)
    writer = KbWriter(kb_dir, utcnow())
    store = StateStore(settings.project.state_dir / "mkb.db")
    try:
        with store.write_lock(settings.project.lock_timeout_s):
            recs = [retag(settings.kb(kb), store, kb, r) for r in read_records(kb_dir)]
            report = writer.apply([c for r in recs for c in (render_note(r, kb), render_sidecar(r))])
    finally:
        store.close()
    return len(report.written)


def stale(
    kb: str, settings: Settings, secrets: Secrets, overrides: Mapping[tuple[Kind, str], str] | None = None
) -> dict[str, list[str]]:
    """`mkb stale`: keys per stage whose stored fingerprint differs from the current config."""
    fps = Providers(settings, secrets, overrides).fingerprints()
    out: dict[str, list[str]] = {s: [] for s in fps}
    for rec in read_records(settings.kb_dir(kb)):
        for stage, fp in fps.items():
            have = rec.provenance.fingerprints.get(stage)
            if have is not None and have != fp:
                out[stage].append(rec.key)
    return out


def requeue(
    kb: str,
    settings: Settings,
    *,
    statuses: Sequence[Status],
    gaps_only: bool = False,
    keys: Sequence[str] | None = None,
) -> int:
    store = StateStore(settings.project.state_dir / "mkb.db")
    try:
        with store.run_lock(), store.write_lock(settings.project.lock_timeout_s):
            n = 0
            for item in store.items(kb, statuses):
                if keys is not None and item.key not in keys:
                    continue
                if gaps_only and not item.gaps:
                    continue
                store.transition(item, Status.PENDING, next_attempt_at=None)
                n += 1
            return n
    finally:
        store.close()


def rebuild_state(kb: str, settings: Settings) -> int:
    """`mkb state rebuild`: restore done rows from committed sidecars on a fresh machine."""
    from mkb.core.models import CollectionRef, Discovered

    store = StateStore(settings.project.state_dir / "mkb.db")
    n = 0
    try:
        with store.run_lock(), store.write_lock(settings.project.lock_timeout_s):
            for rec in read_records(settings.kb_dir(kb)):
                a = rec.attribution
                for ref in a.collections:
                    d = Discovered(
                        key=rec.key,
                        platform=a.platform,
                        video_id=a.video_id,
                        url=a.canonical_url,
                        kind=rec.meta.kind,
                        creator=a.creator,
                        posted_at=a.posted_at,
                        caption=rec.meta.caption,
                        hashtags=rec.meta.hashtags,
                        stats=rec.meta.stats,
                        ref=CollectionRef.model_validate(ref.model_dump()),
                    )
                    store.upsert_discovered(kb, [d])
                item = store.get(kb, rec.key)
                if item is not None and item.status is Status.PENDING:
                    to = Status.GONE if a.availability.status == "gone" else Status.DONE
                    store.transition(
                        store.transition(item, Status.PROCESSING),
                        to,
                        gaps=rec.gaps(),
                        note_path=rec.note_relpath(),
                        content_sha256=sha256_file(settings.kb_dir(kb) / rec.note_relpath()),
                    )
                    store.record_fingerprints(kb, rec.key, rec.provenance.fingerprints)
                    n += 1
            return n
    finally:
        store.close()


def refresh_stats(
    kb: str, settings: Settings, secrets: Secrets, overrides: Mapping[tuple[Kind, str], str] | None = None
) -> int:
    """`mkb refresh-stats`: re-list sources (no downloads). Updates counts and missing captions."""
    providers = Providers(settings, secrets, overrides)
    fresh: dict[str, Any] = {}
    current: dict[str, str] = {}
    for src in settings.kb(kb).sources:
        cursor = None
        while True:
            page = providers.collector(COLLECTOR_FOR[src.kind]).discover(kb, src, cursor)
            for d in page.items:
                fresh[d.key] = d
                if d.creator and d.creator.platform_user_id and d.creator.handle:
                    current[d.creator.platform_user_id] = d.creator.handle
            if (cursor := page.next_cursor) is None:
                break
    kb_dir = settings.kb_dir(kb)
    store = StateStore(settings.project.state_dir / "mkb.db")
    try:
        with store.write_lock(settings.project.lock_timeout_s):
            renamed = set(relocate_by_uid(kb_dir, current))
            changes: list[FileChange] = []
            for rec in read_records(kb_dir):
                found = fresh.get(rec.key)
                stats = found.stats if found is not None else None
                c = rec.attribution.creator
                handle = current.get(c.platform_user_id or "")
                new_creator = c.model_copy(update={"handle": handle}) if handle and handle != c.handle else c
                if found is not None and found.creator and (found.creator.bio or found.creator.bio_link):
                    extras = (("bio", found.creator.bio), ("bio_link", found.creator.bio_link))
                    upd = {k: v for k, v in extras if v and getattr(new_creator, k) is None}
                    if upd:
                        new_creator = new_creator.model_copy(update=upd)
                new_meta = rec.meta
                if stats is not None and stats != rec.meta.stats:
                    new_meta = rec.meta.model_copy(update={"stats": stats})
                if found is not None and found.caption and not rec.meta.caption:
                    tags = found.hashtags or rec.meta.hashtags
                    new_meta = new_meta.model_copy(update={"caption": found.caption, "hashtags": tags})
                if new_creator is c and new_meta is rec.meta and rec.attribution.video_id not in renamed:
                    continue
                attr = rec.attribution.model_copy(update={"creator": new_creator})
                if new_meta.creator != new_creator:
                    new_meta = new_meta.model_copy(update={"creator": new_creator})
                new = rec.model_copy(update={"attribution": attr, "meta": new_meta}).roundtrip()
                changes += [render_note(new, kb), render_sidecar(new)]
            return len(KbWriter(kb_dir, utcnow()).apply(changes).written)
    finally:
        store.close()


__all__ = [
    "DataPolicy",
    "ErrorClass",
    "Providers",
    "Run",
    "RunOptions",
    "rebuild_state",
    "render_all",
    "requeue",
    "run_kb",
    "stale",
]
