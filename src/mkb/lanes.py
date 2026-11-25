"""Executors and limits. The only module that creates executors (ADR-022)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from mkb.types import Lane


@dataclass(frozen=True, slots=True)
class LaneCfg:
    media_tokens: int = 4  # videos alive at once (download -> temp dir deleted); bounds disk
    cpu: int = 2
    net: int = 4


class Lanes:
    """IO: one thread (yt-dlp instance reuse, paced). CPU: semaphore + threads. GPU: one dedicated thread
    (MLX models never run concurrently). NET: semaphore + threads (hosted calls)."""

    def __init__(self, cfg: LaneCfg = LaneCfg()) -> None:
        self.cfg = cfg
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
