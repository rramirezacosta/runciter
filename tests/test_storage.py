import errno
import os
import shutil
import struct
from pathlib import Path

import pytest

from runciter.core import storage


def test_format_bytes() -> None:
    assert storage.format_bytes(0) == "0 B"
    assert storage.format_bytes(512) == "512 B"
    assert storage.format_bytes(1024) == "1 KB"
    assert storage.format_bytes(196_608) == "192 KB"
    assert storage.format_bytes(1536) == "1.5 KB"
    assert storage.format_bytes(1024**2) == "1 MB"
    assert storage.format_bytes(512 * 1024**2) == "512 MB"
    assert storage.format_bytes(int(1.5 * 1024**3)) == "1.5 GB"
    assert storage.format_bytes(32 * 1024**3) == "32 GB"
    assert storage.format_bytes(1024**4) == "1 TB"
    assert storage.format_bytes(int(2.5 * 1024**4)) == "2.5 TB"
    assert storage.format_bytes(1023.96 * 1024**2) == "1 GB"


def test_qcow2_virtual_size_header_offset(tmp_path: Path) -> None:
    disk = tmp_path / "disk0.qcow2"
    expected = 32 * 1024**3
    # Header: magic (4), version (4), backing_offset (8), backing_size (4),
    # cluster_bits (4 = 16), virtual size (8) at offset 24..32.
    header = struct.pack(">4sIQIIQ", b"QFI\xfb", 3, 0, 0, 16, expected)
    disk.write_bytes(header)
    assert storage.qcow2_virtual_size(disk) == expected


@pytest.mark.skipif(shutil.which("qemu-img") is None, reason="qemu-img not installed")
async def test_qcow2_virtual_size_real_image(tmp_path: Path) -> None:
    disk = tmp_path / "real.qcow2"
    await storage.create_disk(disk, 16)
    assert storage.qcow2_virtual_size(disk) == 16 * 1024**3


def test_detect_disk_format(tmp_path: Path) -> None:
    qcow = tmp_path / "a.qcow2"
    qcow.write_bytes(b"QFI\xfb" + b"\x00" * 20)
    assert storage.detect_disk_format(qcow) == "qcow2"

    raw = tmp_path / "b.img"
    raw.write_bytes(b"\x00" * 24)
    assert storage.detect_disk_format(raw) == "raw"


def test_free_space_bytes_walks_to_existing_parent(tmp_path: Path) -> None:
    nested = tmp_path / "does" / "not" / "exist"
    free = storage.free_space_bytes(nested)
    assert free is not None and free > 0


async def test_move_disk_same_fs(tmp_path: Path) -> None:
    src = tmp_path / "src" / "disk0.qcow2"
    src.parent.mkdir()
    src.write_bytes(b"QFI\xfbhello")
    dst = tmp_path / "dst" / "disk0.qcow2"

    await storage.move_disk(src, dst)
    assert not src.exists()
    assert dst.read_bytes() == b"QFI\xfbhello"


async def test_move_disk_cross_fs_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "src" / "disk0.qcow2"
    src.parent.mkdir()
    src.write_bytes(b"QFI\xfbcross-fs")
    dst = tmp_path / "dst" / "disk0.qcow2"

    real_replace = os.replace
    calls = 0

    def fake_replace(a: os.PathLike[str] | str, b: os.PathLike[str] | str) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        real_replace(a, b)

    monkeypatch.setattr(os, "replace", fake_replace)
    await storage.move_disk(src, dst)
    assert not src.exists()
    assert dst.read_bytes() == b"QFI\xfbcross-fs"
    assert calls == 2


async def test_move_disk_cross_fs_tolerates_copystat_eperm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil

    src = tmp_path / "src" / "disk0.qcow2"
    src.parent.mkdir()
    src.write_bytes(b"QFI\xfbntfs-target")
    dst = tmp_path / "dst" / "disk0.qcow2"

    real_replace = os.replace
    calls = 0

    def fake_replace(a: os.PathLike[str] | str, b: os.PathLike[str] | str) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        real_replace(a, b)

    def fail_copystat(*_args: object, **_kwargs: object) -> None:
        raise PermissionError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(os, "replace", fake_replace)
    monkeypatch.setattr(shutil, "copystat", fail_copystat)
    await storage.move_disk(src, dst)
    assert not src.exists()
    assert dst.read_bytes() == b"QFI\xfbntfs-target"


async def test_disk_info_uses_force_share(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, ...]] = []

    async def fake_run(*args: str, timeout: float = 120.0) -> str:
        seen.append(args)
        return '{"format": "qcow2", "snapshots": []}'

    monkeypatch.setattr(storage, "_run", fake_run)
    disk = tmp_path / "disk0.qcow2"
    info = await storage.disk_info(disk)
    assert info["format"] == "qcow2"
    assert seen == [("info", "-U", "--output=json", str(disk))]
