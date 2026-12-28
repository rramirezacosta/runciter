"""Unit tests for process, pidfile, and `/proc` inspection helpers."""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
from pathlib import Path

from runciter.core import proc


def test_pid_alive_and_read_pidfile(tmp_path: Path) -> None:
    assert proc.pid_alive(os.getpid()) is True
    assert proc.pid_alive(999_999_999) is False

    pid_path = tmp_path / "qemu.pid"
    assert proc.read_pidfile(pid_path) == 0
    pid_path.write_text("not-a-pid\n", encoding="utf-8")
    assert proc.read_pidfile(pid_path) == 0
    pid_path.write_text("4242\n", encoding="utf-8")
    assert proc.read_pidfile(pid_path) == 4242


def test_pid_alive_returns_false_for_zombie() -> None:
    import subprocess
    import time

    child = subprocess.Popen([sys.executable, "-c", "pass"])
    try:
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and proc.pid_alive(child.pid):
            time.sleep(0.02)
        assert proc.pid_alive(child.pid) is False
    finally:
        child.wait(timeout=5)


def test_pid_matches_daemon_rejects_missing_or_wrong_comm(tmp_path: Path) -> None:
    assert proc.pid_matches_daemon(999_999_999, "swtpm", tmp_path) is False
    assert proc.pid_matches_daemon(os.getpid(), "definitely-not-python", tmp_path) is False


def test_tail_file_and_read_proc_env(tmp_path: Path) -> None:
    path = tmp_path / "log.txt"
    path.write_text("0123456789abcdef", encoding="utf-8")
    assert proc.tail_file(path, max_bytes=6) == "abcdef"
    assert proc.tail_file(tmp_path / "missing.txt") == ""
    assert proc.read_proc_env(999_999_999, "PATH") is None


async def test_terminate_process_handles_exited_and_stubborn_child() -> None:
    # Already exited process is a safe no-op.
    quick = await asyncio.create_subprocess_exec(sys.executable, "-c", "pass")
    await quick.wait()
    await proc.terminate_process(quick, timeout=1.0)
    assert quick.returncode == 0

    # Child ignoring SIGTERM gets escalated to SIGKILL cleanly.
    stubborn = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)",
    )
    await asyncio.sleep(0.05)
    await proc.terminate_process(stubborn, timeout=0.1)
    assert stubborn.returncode is not None


async def test_detach_process_prevents_gc_sigkill() -> None:
    import gc

    child = await asyncio.create_subprocess_exec(
        sys.executable, "-c", "import time; time.sleep(30)"
    )
    pid = child.pid
    assert pid is not None
    try:
        proc.detach_process(child)
        del child
        gc.collect()
        await asyncio.sleep(0.05)
        assert proc.pid_alive(pid) is True
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, 9)
        with contextlib.suppress(ChildProcessError):
            os.waitpid(pid, 0)
