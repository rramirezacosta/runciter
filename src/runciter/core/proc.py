"""Process, pidfile, and `/proc` inspection utilities for VM lifecycle management."""

from __future__ import annotations

import asyncio
import contextlib
import errno
import fcntl
import os
import struct
from pathlib import Path


def pid_alive(pid: int) -> bool:
    """Return True when a live (non-zombie) process with `pid` currently exists."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    with contextlib.suppress(OSError):
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        rparen = stat.rfind(")")
        if rparen >= 0:
            fields = stat[rparen + 2 :].split()
            if fields and fields[0] in ("Z", "X", "x"):
                return False
    return True


def read_pidfile(path: Path) -> int:
    """Parse an integer PID from `path`, returning 0 when missing or invalid."""
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return 0


def pidfile_is_locked(path: Path) -> bool:
    """Return True if another process holds a POSIX lock on `path`.

    QEMU acquires an exclusive `lockf(F_TLOCK)` lock on its pidfile; testing
    that lock with `F_GETLK` is non-mutating (cannot contend with concurrent
    probes) and works across Flatpak PID namespaces where `os.kill(pid, 0)`
    cannot see the process.
    """
    if not path.is_file():
        return False
    try:
        fd = os.open(path, os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return False
    try:
        try:
            flock = struct.pack("@hhqqi", fcntl.F_WRLCK, os.SEEK_SET, 0, 0, 0)
            result = fcntl.fcntl(fd, fcntl.F_GETLK, flock)
            lock_type = struct.unpack("@hhqqi", result)[0]
            return bool(lock_type != fcntl.F_UNLCK)
        except (OSError, struct.error):
            try:
                fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            except OSError as exc:
                return exc.errno in (errno.EAGAIN, errno.EACCES)
            return False
    finally:
        os.close(fd)


def pid_matches_daemon(pid: int, expected_comm: str, runtime_dir: Path) -> bool:
    """Verify `pid` is the expected helper daemon belonging to this VM's `runtime_dir`."""
    try:
        comm = Path(f"/proc/{pid}/comm").read_text(encoding="utf-8").strip()
        if comm != expected_comm:
            return False
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", "replace")
    except OSError:
        return False
    return str(runtime_dir) in cmdline


async def terminate_process(process: asyncio.subprocess.Process, timeout: float = 5.0) -> None:
    """Safely terminate a child process, escalating to SIGKILL if needed."""
    if process.returncode is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        process.terminate()
    try:
        await asyncio.wait_for(process.wait(), timeout=timeout)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        await process.wait()


def detach_process(process: asyncio.subprocess.Process | None) -> None:
    """Disarm an asyncio subprocess transport so GC will not SIGKILL a detached child."""
    if process is None:
        return
    transport = getattr(process, "_transport", None)
    if transport is not None:
        # Marking the transport closed makes close()/__del__() a no-op without
        # mutating _proc or _returncode (which _process_exited() still inspects
        # if the child exits while the same event loop is running).
        transport._closed = True


def pid_owns_pidfile(pid: int, pid_path: Path) -> bool:
    """True when `pid` holds this VM's pidfile open (QEMU locks it for its lifetime).

    This is positive proof that `pid` is the VM's QEMU and not an unrelated
    process that merely reused the PID or mentions the VM in its arguments.
    An unreadable `/proc/<pid>/fd` is never treated as a match: losing track of
    a VM is better than signalling an unrelated process.
    """
    try:
        entries = list((Path("/proc") / str(pid) / "fd").iterdir())
        target = pid_path.resolve()
    except OSError:
        return False
    for entry in entries:
        try:
            if Path(os.readlink(entry)) == target:
                return True
        except OSError:
            continue
    return False


def read_proc_env(pid: int, key: str) -> str | None:
    """Read an environment variable from `/proc/<pid>/environ`, if accessible."""
    prefix = f"{key}=".encode()
    try:
        raw = Path(f"/proc/{pid}/environ").read_bytes()
    except OSError:
        return None
    for entry in raw.split(b"\x00"):
        if entry.startswith(prefix):
            return entry[len(prefix) :].decode("utf-8", "replace") or None
    return None


def tail_file(path: Path, max_bytes: int = 4096) -> str:
    """Read up to the last `max_bytes` bytes of `path` as UTF-8 text."""
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - max_bytes))
            return handle.read().decode("utf-8", "replace")
    except OSError:
        return ""
