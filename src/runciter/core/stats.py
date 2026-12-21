"""1 Hz CPU/RSS sampling of the QEMU process from /proc."""

from __future__ import annotations

import asyncio
import contextlib
import os
from collections.abc import Callable
from dataclasses import dataclass

CLOCK_TICKS = os.sysconf("SC_CLK_TCK")
PAGE_SIZE_MB = os.sysconf("SC_PAGE_SIZE") / (1024.0 * 1024.0)


@dataclass(frozen=True, slots=True)
class ProcessSample:
    cpu_percent: float
    rss_mb: float


def _read_proc_stat(pid: int) -> tuple[int, float] | None:
    """Read `(cpu_ticks, rss_mb)` from `/proc/<pid>/stat` in a single syscall."""
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as handle:
            raw = handle.read()
    except OSError:
        return None
    # Split after the last ')' so comm names containing spaces/parens cannot
    # shift subsequent field indices. After ') ': utime=11, stime=12, rss=21.
    rparen = raw.rfind(")")
    if rparen < 0:
        return None
    fields = raw[rparen + 2 :].split()
    if len(fields) <= 21:
        return None
    try:
        ticks = int(fields[11]) + int(fields[12])
        rss_mb = int(fields[21]) * PAGE_SIZE_MB
    except ValueError:
        return None
    return ticks, rss_mb


class ProcessSampler:
    """Samples one process every `interval` seconds and calls `callback`."""

    def __init__(self, pid: int, interval: float = 1.0) -> None:
        self.pid = pid
        self.interval = interval
        self._last_ticks: int | None = None
        self._task: asyncio.Task[None] | None = None

    def sample(self) -> ProcessSample | None:
        reading = _read_proc_stat(self.pid)
        if reading is None:
            return None
        ticks, rss_mb = reading
        cpu_percent = 0.0
        if self._last_ticks is not None:
            delta = ticks - self._last_ticks
            cpu_percent = delta / CLOCK_TICKS / self.interval * 100.0
        self._last_ticks = ticks
        return ProcessSample(cpu_percent=cpu_percent, rss_mb=rss_mb)

    async def run(self, callback: Callable[[ProcessSample], None]) -> None:
        self.sample()  # seed the tick baseline
        while True:
            await asyncio.sleep(self.interval)
            sample = self.sample()
            if sample is None:
                return
            callback(sample)

    def start(self, callback: Callable[[ProcessSample], None]) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self.run(callback), name="proc-sampler")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
