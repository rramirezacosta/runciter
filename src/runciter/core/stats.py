"""1 Hz CPU/RSS sampling of the QEMU process from /proc."""

from __future__ import annotations

import asyncio
import contextlib
import os
from collections.abc import Callable
from dataclasses import dataclass

CLOCK_TICKS = os.sysconf("SC_CLK_TCK")


@dataclass(frozen=True, slots=True)
class ProcessSample:
    cpu_percent: float
    rss_mb: float


def _cpu_ticks(pid: int) -> int | None:
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as handle:
            fields = handle.read().split()
    except OSError:
        return None
    # utime and stime are fields 14 and 15 (1-based), after comm (2).
    return int(fields[13]) + int(fields[14])


def _rss_mb(pid: int) -> float:
    try:
        with open(f"/proc/{pid}/status", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024.0
    except OSError:
        pass
    return 0.0


class ProcessSampler:
    """Samples one process every `interval` seconds and calls `callback`."""

    def __init__(self, pid: int, interval: float = 1.0) -> None:
        self.pid = pid
        self.interval = interval
        self._last_ticks: int | None = None
        self._task: asyncio.Task[None] | None = None

    def sample(self) -> ProcessSample | None:
        ticks = _cpu_ticks(self.pid)
        if ticks is None:
            return None
        cpu_percent = 0.0
        if self._last_ticks is not None:
            delta = ticks - self._last_ticks
            cpu_percent = delta / CLOCK_TICKS / self.interval * 100.0
        self._last_ticks = ticks
        return ProcessSample(cpu_percent=cpu_percent, rss_mb=_rss_mb(self.pid))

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
