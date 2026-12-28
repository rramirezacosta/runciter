"""Unit tests for 1 Hz process CPU/RSS sampling."""

from __future__ import annotations

import asyncio
import os

import pytest

from runciter.core import stats


def _stat_line(comm: str, *, utime: int, stime: int, rss_pages: int) -> str:
    # Fields after ') ': index 0..21 where utime=11, stime=12, rss=21.
    fields = ["0"] * 22
    fields[0] = "S"
    fields[11] = str(utime)
    fields[12] = str(stime)
    fields[21] = str(rss_pages)
    return f"123 ({comm}) {' '.join(fields)}\n"


def test_read_proc_stat_handles_parens_and_spaces_in_comm(monkeypatch: pytest.MonkeyPatch) -> None:
    line = _stat_line("qemu (x86_64) vm", utime=150, stime=50, rss_pages=100)

    class _FakeFile:
        def __enter__(self) -> _FakeFile:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def read(self) -> str:
            return line

    monkeypatch.setattr("builtins.open", lambda *_a, **_kw: _FakeFile())
    reading = stats._read_proc_stat(123)
    assert reading is not None
    ticks, rss_mb = reading
    assert ticks == 200
    assert rss_mb == pytest.approx(100 * stats.PAGE_SIZE_MB)


def test_read_proc_stat_returns_none_on_malformed_or_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert stats._read_proc_stat(999_999_999) is None

    class _BadFile:
        def __init__(self, text: str) -> None:
            self._text = text

        def __enter__(self) -> _BadFile:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def read(self) -> str:
            return self._text

    for broken in ("no parens", "1 (qemu) S 1 2", "1 (qemu) " + " ".join(["x"] * 25)):
        monkeypatch.setattr("builtins.open", lambda *_a, _t=broken, **_kw: _BadFile(_t))
        assert stats._read_proc_stat(1) is None


def test_sampler_uses_monotonic_elapsed_and_clamps_negative(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    readings = iter(
        [
            (100, 64.0),
            (100 + stats.CLOCK_TICKS, 128.0),  # 1s of CPU over 2s elapsed -> 50%
            (50, 96.0),  # backwards tick jump -> clamped to 0%
        ]
    )
    times = iter([10.0, 12.0, 13.0])

    monkeypatch.setattr(stats, "_read_proc_stat", lambda _pid: next(readings))
    monkeypatch.setattr(stats.time, "monotonic", lambda: next(times))

    sampler = stats.ProcessSampler(pid=os.getpid(), interval=1.0)
    first = sampler.sample()
    assert first is not None
    assert first.cpu_percent == 0.0
    assert first.rss_mb == 64.0

    second = sampler.sample()
    assert second is not None
    assert second.cpu_percent == pytest.approx(50.0)
    assert second.rss_mb == 128.0

    third = sampler.sample()
    assert third is not None
    assert third.cpu_percent == 0.0
    assert third.rss_mb == 96.0


async def test_sampler_run_isolates_callback_errors_and_stops_on_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    readings = iter([(10, 10.0), (20, 20.0), (30, 30.0), None])
    monkeypatch.setattr(stats, "_read_proc_stat", lambda _pid: next(readings))

    received: list[stats.ProcessSample] = []

    def flaky_callback(sample: stats.ProcessSample) -> None:
        received.append(sample)
        if len(received) == 1:
            raise RuntimeError("boom")

    sampler = stats.ProcessSampler(pid=123, interval=0.01)
    sampler.interval = 0.01
    await sampler.run(flaky_callback)

    assert len(received) == 2
    assert received[0].rss_mb == 20.0
    assert received[1].rss_mb == 30.0


async def test_sampler_start_and_stop_cancels_task(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stats, "_read_proc_stat", lambda _pid: (10, 16.0))
    sampler = stats.ProcessSampler(pid=123, interval=10.0)
    sampler.start(lambda _sample: None)
    await asyncio.sleep(0)
    assert sampler._task is not None
    await sampler.stop()
    assert sampler._task is None
