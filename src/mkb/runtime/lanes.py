"""Executors, stage limits, and the bounded hand-off between stages. The only module that creates
executors (ADR-022)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from mkb.core.config import LanesCfg
from mkb.core.types import Lane


class Lanes:
    """IO: one thread (yt-dlp instance reuse, paced). CPU: threads. GPU: one dedicated thread (MLX models
    never run concurrently). NET: threads (hosted calls)."""

    def __init__(self, cfg: LanesCfg | None = None) -> None:
        self.cfg = cfg = cfg or LanesCfg()
        self._io = ThreadPoolExecutor(1, thread_name_prefix="mkb-io")
        self._gpu = ThreadPoolExecutor(1, thread_name_prefix="mkb-gpu")
        self._cpu = ThreadPoolExecutor(cfg.cpu, thread_name_prefix="mkb-cpu")
        self._net = ThreadPoolExecutor(cfg.net, thread_name_prefix="mkb-net")

    async def run[T](self, lane: Lane, fn: Callable[..., T], /, *args: object) -> T:
        pool = {Lane.IO: self._io, Lane.GPU: self._gpu, Lane.CPU: self._cpu, Lane.NET: self._net}[lane]
        return await asyncio.get_running_loop().run_in_executor(pool, lambda: fn(*args))

    def shutdown(self, *, wait: bool) -> None:
        for pool in (self._io, self._gpu, self._cpu, self._net):
            pool.shutdown(wait=wait, cancel_futures=True)


@dataclass(eq=False)
class Stage[J]:
    """One step of a streaming pipeline. `workers` jobs run `fn` at once; at most `buffer` more wait.

    `fn` returns False when the job is finished and skips the stages after this one."""

    name: str
    fn: Callable[[J], Awaitable[bool]]
    workers: int
    buffer: int
    slots: asyncio.Semaphore = field(init=False, repr=False)
    busy: asyncio.Semaphore = field(init=False, repr=False)
    held: int = field(default=0, init=False)
    peak: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        self.slots = asyncio.Semaphore(self.workers + self.buffer)
        self.busy = asyncio.Semaphore(self.workers)

    async def enter(self) -> None:
        await self.slots.acquire()
        self.held += 1
        self.peak = max(self.peak, self.held)

    def leave(self) -> None:
        self.held -= 1
        self.slots.release()


class Flow[J]:
    """Moves each job through `stages` as soon as the previous stage finishes it. No barrier between
    stages: one job can be in the last stage while others are still in the first.

    Backpressure: a job takes a slot in the next stage before it gives up its slot in this one, so a
    full stage stalls the stages above it, up to the source. At most `sum(workers + buffer)` jobs are
    admitted at once. Cancellation propagates to every job; slots are released on the way out."""

    def __init__(self, stages: Sequence[Stage[J]]) -> None:
        self.stages = tuple(stages)

    @property
    def bound(self) -> int:
        return sum(s.workers + s.buffer for s in self.stages)

    @property
    def in_flight(self) -> int:
        return sum(s.held for s in self.stages)

    async def admit(self) -> None:
        """Wait for a slot in the first stage. Call before claiming the next job from the source."""
        await self.stages[0].enter()

    async def walk(self, job: J) -> None:
        """Run an admitted job through the stages. Exceptions from a stage propagate (the caller
        decides whether they are per-job or stop the whole flow)."""
        held = self.stages[0]
        try:
            for i, stage in enumerate(self.stages):
                if i:
                    await stage.enter()
                    held.leave()
                    held = stage
                async with stage.busy:
                    go_on = await stage.fn(job)
                if not go_on:
                    return
        finally:
            held.leave()
