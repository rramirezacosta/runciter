"""qemu-img wrappers, ISO inspection and qcow2 snapshots."""

from __future__ import annotations

import asyncio
import contextlib
import errno
import json
import os
import re
import shutil
import struct
import tarfile
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from runciter.core import host
from runciter.core.store import fsync_dir

EXPORT_FORMATS = ("qcow2", "raw", "vmdk", "vdi", "vhd")
_OVA_FREE_SPACE_RESERVE = 64 * 1024 * 1024
_SAFE_DISK_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


class StorageError(RuntimeError):
    pass


def _binary() -> str:
    binary = host.find_qemu_img()
    if binary is None:
        raise StorageError("qemu-img not found (install QEMU or set RUNCITER_QEMU_DIR)")
    return binary


async def _run(*args: str, timeout: float | None = 120.0) -> str:
    process = await asyncio.create_subprocess_exec(
        _binary(),
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout)
    except TimeoutError:
        process.kill()
        await process.wait()
        raise StorageError(f"qemu-img {args[0]} timed out") from None
    if process.returncode != 0:
        message = stderr.decode("utf-8", "replace").strip()
        raise StorageError(f"qemu-img {args[0]} failed: {message}")
    return stdout.decode("utf-8", "replace")


async def create_disk(path: Path, size_gb: int, *, fmt: str = "qcow2") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    extra = ("-o", "extended_l2=on") if fmt == "qcow2" else ()
    await _run("create", "-f", fmt, *extra, str(path), f"{size_gb}G")


def disk_key_path(vm_dir: Path, disk_id: str) -> Path:
    """Where a disk's LUKS key lives (inside the VM folder, mode 0600)."""
    if not _SAFE_DISK_ID_RE.fullmatch(disk_id):
        raise ValueError(f"invalid disk id: {disk_id!r}")
    return vm_dir / "keys" / f"{disk_id}.key"


def ensure_disk_key(path: Path) -> Path:
    """Create a random LUKS key at `path` (0600) if it does not exist."""
    if path.is_symlink():
        raise StorageError(f"disk encryption key must not be a symlink: {path}")
    if path.is_file():
        st = path.stat()
        if st.st_size == 0:
            raise StorageError(f"disk encryption key is empty: {path}")
        with contextlib.suppress(OSError):
            os.chmod(path, 0o600)
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(os.urandom(32).hex())
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise
    fsync_dir(path.parent)
    return path


async def create_encrypted_disk(path: Path, size_gb: int, key_path: Path) -> None:
    """Create a LUKS-encrypted qcow2 disk unlocked by the key at `key_path`."""
    await asyncio.to_thread(ensure_disk_key, key_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    escaped_key = str(key_path).replace(",", ",,")
    await _run(
        "create",
        "--object",
        f"secret,id=sec0,file={escaped_key},format=raw",
        "-f",
        "qcow2",
        "-o",
        "extended_l2=on,encrypt.format=luks,encrypt.key-secret=sec0",
        str(path),
        f"{size_gb}G",
    )


async def disk_info(path: Path) -> dict[str, object]:
    output = await _run("info", "-U", "--output=json", str(path))
    info: dict[str, object] = json.loads(output)
    return info


async def resize_disk(path: Path, size_gb: int) -> None:
    await _run("resize", str(path), f"{size_gb}G")


@dataclass(frozen=True, slots=True)
class SnapshotInfo:
    id: str
    tag: str
    vm_size: int
    date: str


def _as_int(value: object) -> int:
    return int(value) if isinstance(value, (int, float, str)) else 0


async def list_snapshots(path: Path) -> list[SnapshotInfo]:
    # `qemu-img info --output=json` carries the snapshot list; `snapshot -l`
    # has no JSON output.
    info = await disk_info(path)
    snapshots: list[SnapshotInfo] = []
    raw = info.get("snapshots", [])
    items: list[dict[str, object]] = raw if isinstance(raw, list) else []
    for item in items:
        date_sec = _as_int(item.get("date-sec"))
        date = datetime.fromtimestamp(date_sec).strftime("%Y-%m-%d %H:%M") if date_sec else ""
        snapshots.append(
            SnapshotInfo(
                id=str(item.get("id", "")),
                tag=str(item.get("name", "")),
                vm_size=_as_int(item.get("vm-state-size")),
                date=date,
            )
        )
    return snapshots


async def create_snapshot(path: Path, name: str) -> None:
    await _run("snapshot", "-c", name, str(path))


async def restore_snapshot(path: Path, name: str) -> None:
    await _run("snapshot", "-a", name, str(path))


async def delete_snapshot(path: Path, name: str) -> None:
    await _run("snapshot", "-d", name, str(path))


def iso_volume_label(path: Path) -> str | None:
    """Read the ISO9660 volume label (cheap header parse, no mount)."""
    try:
        with open(path, "rb") as handle:
            for sector in range(16, 32):
                handle.seek(sector * 2048)
                header = handle.read(2048)
                if len(header) < 88:
                    return None
                kind = header[0]
                magic = header[1:6]
                if magic != b"CD001":
                    if kind == 0xFF:
                        return None
                    continue
                if kind == 1:  # primary volume descriptor
                    label = header[40:72].decode("ascii", "replace").strip()
                    return label or None
    except OSError:
        return None
    return None


def iso_magic(path: Path) -> bool:
    """True when the file looks like an ISO9660 image."""
    try:
        with open(path, "rb") as handle:
            handle.seek(16 * 2048)
            return handle.read(6)[1:6] == b"CD001"
    except OSError:
        return False


_SIZE_UNITS = ("B", "KiB", "MiB", "GiB", "TiB", "PiB")


def format_bytes(size: int | float) -> str:
    """Format a byte count using human-readable binary units (B, KiB, MiB, …)."""
    if size < 0:
        return f"-{format_bytes(-size)}"
    value = float(size)
    unit_idx = 0
    while value >= 1024.0 and unit_idx < len(_SIZE_UNITS) - 1:
        value /= 1024.0
        unit_idx += 1
    if unit_idx == 0:
        return f"{int(round(value))} B"
    rounded = round(value, 1)
    if rounded >= 1024.0 and unit_idx < len(_SIZE_UNITS) - 1:
        rounded = round(rounded / 1024.0, 1)
        unit_idx += 1
    formatted = f"{rounded:.1f}".rstrip("0").rstrip(".")
    return f"{formatted} {_SIZE_UNITS[unit_idx]}"


def qcow2_virtual_size(path: Path) -> int | None:
    """Virtual size in bytes from the qcow2 header (no qemu-img needed)."""
    try:
        with open(path, "rb") as handle:
            header = handle.read(32)
    except OSError:
        return None
    if len(header) < 32 or header[:4] != b"QFI\xfb":
        return None
    size: int = struct.unpack(">Q", header[24:32])[0]
    return size


def detect_disk_format(path: Path) -> str:
    """Detect whether `path` is qcow2 or raw from its header magic."""
    try:
        with open(path, "rb") as handle:
            magic = handle.read(4)
    except OSError:
        return "qcow2" if path.suffix.lower() == ".qcow2" else "raw"
    return "qcow2" if magic == b"QFI\xfb" else "raw"


def free_space_bytes(path: Path) -> int | None:
    """Available free bytes on the filesystem containing `path` (or nearest parent)."""
    candidate = path.expanduser()
    while not candidate.exists():
        if candidate.parent == candidate:
            return None
        candidate = candidate.parent
    try:
        return shutil.disk_usage(candidate).free
    except OSError:
        return None


MoveProgressCallback = Callable[[int, int], None]

_COPY_CHUNK_BYTES = 4 * 1024 * 1024


def _move_disk_sync(
    src: Path,
    dst: Path,
    on_progress: MoveProgressCallback | None = None,
) -> None:
    if not src.exists():
        raise StorageError(f"source disk does not exist: {src}")
    if src.resolve() == dst.resolve():
        return
    if dst.exists():
        raise StorageError(f"destination already exists: {dst}")
    total = src.stat().st_size
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(src, dst)
        fsync_dir(dst.parent)
        if on_progress is not None:
            on_progress(total, total)
        return
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise StorageError(f"could not move disk: {exc}") from exc

    fd, tmp_name = tempfile.mkstemp(dir=dst.parent, prefix=f".{dst.name}.", suffix=".moving.tmp")
    tmp = Path(tmp_name)
    try:
        if on_progress is not None:
            on_progress(0, total)
        copied = 0
        with open(src, "rb") as src_f, os.fdopen(fd, "wb") as dst_f:
            while chunk := src_f.read(_COPY_CHUNK_BYTES):
                if any(chunk):
                    dst_f.write(chunk)
                else:
                    # Preserve sparseness when copying across filesystems.
                    dst_f.seek(len(chunk), os.SEEK_CUR)
                copied += len(chunk)
                if on_progress is not None:
                    on_progress(copied, total)
            dst_f.truncate(copied)
            dst_f.flush()
            with contextlib.suppress(OSError):
                os.fsync(dst_f.fileno())
        # Preserving permissions/timestamps is best-effort: NTFS/exFAT/FAT32/FUSE
        # mounts often reject chmod/utime with EPERM/ENOTSUP.
        with contextlib.suppress(OSError):
            shutil.copystat(src, tmp)
        if dst.exists():
            raise StorageError(f"destination already exists: {dst}")
        os.replace(tmp, dst)
        fsync_dir(dst.parent)
    except (KeyboardInterrupt, asyncio.CancelledError):
        with contextlib.suppress(OSError):
            if tmp.exists():
                tmp.unlink()
        raise
    except BaseException as exc:
        with contextlib.suppress(OSError):
            if tmp.exists():
                tmp.unlink()
        if isinstance(exc, StorageError):
            raise
        raise StorageError(f"could not copy disk across filesystems: {exc}") from exc
    try:
        src.unlink()
        fsync_dir(src.parent)
    except OSError as exc:
        raise StorageError(
            f"copied disk to {dst}, but could not remove source {src}: {exc}"
        ) from exc
    if on_progress is not None and copied != total:
        on_progress(total, total)


async def move_disk(
    src: Path,
    dst: Path,
    *,
    on_progress: MoveProgressCallback | None = None,
) -> None:
    """Move a disk image from `src` to `dst`, supporting cross-filesystem copies."""
    await asyncio.to_thread(_move_disk_sync, src, dst, on_progress)


CompactProgressCallback = Callable[[float], None]

_PROGRESS_RE = re.compile(r"\((\d+(?:\.\d+)?)/100%\)")


async def compact_disk(
    path: Path,
    *,
    on_progress: CompactProgressCallback | None = None,
) -> tuple[int, int]:
    """Reclaim unused space in a qcow2 disk via `qemu-img convert`.

    Returns `(before_bytes, after_bytes)`. Refuses to run when internal
    snapshots exist because `qemu-img convert` does not preserve them.
    """
    if not path.is_file():
        raise StorageError(f"disk does not exist: {path}")
    if detect_disk_format(path) != "qcow2":
        raise StorageError("only qcow2 disks can be compacted")
    info = await disk_info(path)
    if info.get("encrypted"):
        raise StorageError("encrypted qcow2 disks cannot be compacted")
    raw_snaps = info.get("snapshots", [])
    if isinstance(raw_snaps, list) and raw_snaps:
        raise StorageError("cannot compact a disk that has internal snapshots; delete them first")

    before = path.stat().st_size
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".compact.tmp")
    os.close(fd)
    tmp = Path(tmp_name)

    if on_progress is not None:
        on_progress(0.0)

    process = await asyncio.create_subprocess_exec(
        _binary(),
        "convert",
        "-O",
        "qcow2",
        "-o",
        "extended_l2=on",
        "-p",
        str(path),
        str(tmp),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        if process.stdout is None or process.stderr is None:
            raise StorageError("qemu-img convert did not provide output pipes")
        stderr_task = asyncio.create_task(process.stderr.read())
        buf = b""
        while True:
            chunk = await process.stdout.read(256)
            if not chunk:
                break
            buf += chunk
            text = buf.decode("utf-8", "replace")
            matches = list(_PROGRESS_RE.finditer(text))
            if matches:
                pct = max(0.0, min(100.0, float(matches[-1].group(1))))
                if on_progress is not None:
                    on_progress(pct)
                buf = text[matches[-1].end() :].encode("utf-8", "replace")
        stderr_bytes = await stderr_task
        returncode = await process.wait()
        if returncode != 0:
            message = stderr_bytes.decode("utf-8", "replace").strip()
            raise StorageError(f"qemu-img convert failed: {message}")
        with contextlib.suppress(OSError):
            with open(tmp, "rb") as handle:
                os.fsync(handle.fileno())
        with contextlib.suppress(OSError):
            shutil.copystat(path, tmp)
        os.replace(tmp, path)
        fsync_dir(path.parent)
    except (KeyboardInterrupt, asyncio.CancelledError):
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            with contextlib.suppress(Exception):
                await process.wait()
        with contextlib.suppress(OSError):
            if tmp.exists():
                tmp.unlink()
        raise
    except BaseException as exc:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            with contextlib.suppress(Exception):
                await process.wait()
        with contextlib.suppress(OSError):
            if tmp.exists():
                tmp.unlink()
        if isinstance(exc, StorageError):
            raise
        raise StorageError(f"could not compact disk: {exc}") from exc

    after = path.stat().st_size
    if on_progress is not None:
        on_progress(100.0)
    return before, after


async def export_disk(source: Path, dest: Path, fmt: str = "qcow2") -> None:
    """Convert `source` into a new disk image at `dest`.

    Writes to a partial file first, so a failed conversion never leaves a
    half-written image at the destination.
    """
    if fmt not in EXPORT_FORMATS:
        raise StorageError(f"unsupported export format: {fmt}")
    if not source.is_file():
        raise StorageError(f"disk does not exist: {source}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, partial_name = tempfile.mkstemp(
        dir=dest.parent, prefix=f".{dest.name}.", suffix=".partial"
    )
    os.close(fd)
    partial = Path(partial_name)
    extra = ("-o", "extended_l2=on") if fmt == "qcow2" else ()
    try:
        await _run("convert", "-O", fmt, *extra, str(source), str(partial), timeout=None)
        with contextlib.suppress(OSError):
            with open(partial, "rb") as handle:
                os.fsync(handle.fileno())
        os.replace(partial, dest)
        fsync_dir(dest.parent)
    except BaseException:
        with contextlib.suppress(OSError):
            if partial.exists():
                partial.unlink()
        raise


def extract_ova(path: Path, dest_dir: Path) -> Path:
    """Extract the largest disk image from an OVA archive into `dest_dir`.

    Members are written by basename only, so archive paths cannot escape
    `dest_dir`. Only the single largest disk member is extracted, and actual
    bytes written are checked against available space with a safety reserve.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    try:
        available = shutil.disk_usage(dest_dir).free
    except OSError:
        available = None
    disk_suffixes = (".vmdk", ".qcow2", ".raw", ".img", ".vhd", ".vdi")
    target: Path | None = None
    try:
        with tarfile.open(path) as archive:
            best_index = -1
            best_member: tarfile.TarInfo | None = None
            for index, member in enumerate(archive):
                if not member.isfile():
                    continue
                name = Path(member.name).name
                if "\x00" in name or name in ("", ".", ".."):
                    continue
                if Path(name).suffix.lower() not in disk_suffixes:
                    continue
                if best_member is None or member.size > best_member.size:
                    best_member = member
                    best_index = index
            if best_member is None:
                raise StorageError("no disk image found inside the OVA archive")
            limit = max(0, available - _OVA_FREE_SPACE_RESERVE) if available is not None else None
            if limit is not None and best_member.size > limit:
                raise StorageError("not enough free space to extract the OVA archive")
            source = archive.extractfile(best_member)
            if source is None:
                raise StorageError("could not read disk image from OVA archive")
            safe_name = Path(best_member.name).name
            target = dest_dir / f"{best_index}-{safe_name}"
            written = 0
            with source, open(target, "wb") as out:
                while chunk := source.read(_COPY_CHUNK_BYTES):
                    written += len(chunk)
                    if limit is not None and written > limit:
                        raise StorageError("not enough free space to extract the OVA archive")
                    out.write(chunk)
    except StorageError:
        if target is not None:
            with contextlib.suppress(OSError):
                target.unlink()
        raise
    except (tarfile.TarError, OSError, ValueError) as exc:
        if target is not None:
            with contextlib.suppress(OSError):
                target.unlink()
        raise StorageError(f"not a valid OVA archive: {exc}") from exc
    return target


async def import_disk(source: Path, dest: Path) -> None:
    """Import an existing image (qcow2/raw/vmdk/vdi/vhd/ova) as qcow2 at `dest`."""
    source = Path(source).expanduser()
    if not source.is_file():
        raise StorageError(f"disk image not found: {source}")
    if source.suffix.lower() == ".ova":
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".runciter-ova-", dir=dest.parent) as tmp:
            extracted = await asyncio.to_thread(extract_ova, source, Path(tmp))
            await export_disk(extracted, dest, "qcow2")
        return
    await export_disk(source, dest, "qcow2")
