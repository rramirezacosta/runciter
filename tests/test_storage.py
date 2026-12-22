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
    assert storage.format_bytes(1024) == "1 KiB"
    assert storage.format_bytes(196_608) == "192 KiB"
    assert storage.format_bytes(1536) == "1.5 KiB"
    assert storage.format_bytes(1024**2) == "1 MiB"
    assert storage.format_bytes(512 * 1024**2) == "512 MiB"
    assert storage.format_bytes(int(1.5 * 1024**3)) == "1.5 GiB"
    assert storage.format_bytes(32 * 1024**3) == "32 GiB"
    assert storage.format_bytes(1024**4) == "1 TiB"
    assert storage.format_bytes(int(2.5 * 1024**4)) == "2.5 TiB"
    assert storage.format_bytes(1023.96 * 1024**2) == "1 GiB"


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


async def test_move_disk_reports_progress_same_fs(tmp_path: Path) -> None:
    src = tmp_path / "src" / "disk0.qcow2"
    src.parent.mkdir()
    payload = b"QFI\xfbsame-fs-progress"
    src.write_bytes(payload)
    dst = tmp_path / "dst" / "disk0.qcow2"

    updates: list[tuple[int, int]] = []
    await storage.move_disk(
        src, dst, on_progress=lambda copied, total: updates.append((copied, total))
    )

    assert not src.exists()
    assert dst.read_bytes() == payload
    assert updates == [(len(payload), len(payload))]


async def test_move_disk_reports_chunked_progress_cross_fs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "src" / "disk0.qcow2"
    src.parent.mkdir()
    payload = b"x" * 100
    src.write_bytes(payload)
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
    monkeypatch.setattr(storage, "_COPY_CHUNK_BYTES", 30)

    updates: list[tuple[int, int]] = []
    await storage.move_disk(
        src, dst, on_progress=lambda copied, total: updates.append((copied, total))
    )

    assert not src.exists()
    assert dst.read_bytes() == payload
    assert updates == [(0, 100), (30, 100), (60, 100), (90, 100), (100, 100)]


def test_format_move_progress() -> None:
    from runciter.ui.settings_pages import _format_move_progress

    dest = Path("/mnt/games/vm1")
    assert _format_move_progress(dest, 0, 0) == ("Moving to /mnt/games/vm1…", 0.0)

    subtitle, frac = _format_move_progress(dest, 500 * 1024 * 1024, 1000 * 1024 * 1024)
    assert "50%" in subtitle
    assert "Moving to /mnt/games/vm1" in subtitle
    assert frac == 0.5

    subtitle_done, frac_done = _format_move_progress(dest, 1000, 1000)
    assert "100%" in subtitle_done
    assert "Finalizing" in subtitle_done
    assert frac_done == 1.0


async def test_compact_disk_rejects_raw_and_snapshots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw_disk = tmp_path / "disk.raw"
    raw_disk.write_bytes(b"\x00" * 64)
    with pytest.raises(storage.StorageError, match="only qcow2"):
        await storage.compact_disk(raw_disk)

    qcow = tmp_path / "disk.qcow2"
    qcow.write_bytes(b"QFI\xfb" + b"\x00" * 60)

    async def fake_snaps(_path: Path) -> list[storage.SnapshotInfo]:
        return [storage.SnapshotInfo(id="1", tag="clean", vm_size=0, date="2026-12-21")]

    monkeypatch.setattr(storage, "list_snapshots", fake_snaps)
    with pytest.raises(storage.StorageError, match="internal snapshots"):
        await storage.compact_disk(qcow)


@pytest.mark.skipif(shutil.which("qemu-img") is None, reason="qemu-img not installed")
async def test_compact_disk_rewrites_image(tmp_path: Path) -> None:
    payload = bytes(range(256)) * (8 * 1024)  # 2 MiB of non-zero data
    raw = tmp_path / "data.raw"
    raw.write_bytes(payload)
    disk = tmp_path / "disk.qcow2"
    await storage.export_disk(raw, disk, "qcow2")

    progress: list[float] = []
    before, after = await storage.compact_disk(disk, on_progress=progress.append)
    assert before > 0 and after > 0
    assert storage.detect_disk_format(disk) == "qcow2"
    assert progress[0] == 0.0
    assert progress[-1] == 100.0

    # Compaction must preserve the guest-visible content.
    restored = tmp_path / "restored.raw"
    await storage.export_disk(disk, restored, "raw")
    assert restored.read_bytes() == payload


def test_format_compact_progress() -> None:
    from runciter.ui.settings_pages import _format_compact_progress

    assert _format_compact_progress(0.0) == ("Compacting · 0%", 0.0)
    assert _format_compact_progress(42.8) == ("Compacting · 42%", 0.428)
    subtitle_done, frac_done = _format_compact_progress(100.0)
    assert "100%" in subtitle_done
    assert "Finalizing" in subtitle_done
    assert frac_done == 1.0


@pytest.mark.skipif(shutil.which("qemu-img") is None, reason="qemu-img not installed")
async def test_create_encrypted_disk(tmp_path: Path) -> None:
    disk = tmp_path / "vms" / "vm1" / "disks" / "disk0.qcow2"
    key = storage.disk_key_path(tmp_path / "vms" / "vm1", "d0")
    await storage.create_encrypted_disk(disk, 1, key)

    assert disk.is_file()
    assert disk.read_bytes()[:4] == b"QFI\xfb"
    assert key.is_file()
    assert key.stat().st_mode & 0o777 == 0o600
    first_key = key.read_text()
    assert storage.ensure_disk_key(key) == key
    assert key.read_text() == first_key  # never regenerated


@pytest.mark.skipif(shutil.which("qemu-img") is None, reason="qemu-img not installed")
async def test_export_and_import_disk(tmp_path: Path) -> None:
    source = tmp_path / "source.qcow2"
    await storage.create_disk(source, 1)

    exported = tmp_path / "exported.vmdk"
    await storage.export_disk(source, exported, "vmdk")
    assert exported.is_file() and exported.stat().st_size > 0
    assert not (tmp_path / ".exported.vmdk.partial").exists()

    imported = tmp_path / "imported.qcow2"
    await storage.import_disk(exported, imported)
    assert storage.detect_disk_format(imported) == "qcow2"
    info = await storage.disk_info(imported)
    assert info["format"] == "qcow2"

    with pytest.raises(storage.StorageError, match="unsupported export format"):
        await storage.export_disk(source, tmp_path / "x.img", "nope")
    with pytest.raises(storage.StorageError, match="does not exist"):
        await storage.export_disk(tmp_path / "missing.qcow2", tmp_path / "x.qcow2")


def test_extract_ova_uses_basename(tmp_path: Path) -> None:
    import io
    import tarfile

    archive_path = tmp_path / "evil.ova"
    with tarfile.open(archive_path, "w") as archive:
        data = b"diskdata"
        info = tarfile.TarInfo("../escape.vmdk")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
        ovf = b"<ovf/>"
        ovf_info = tarfile.TarInfo("appliance.ovf")
        ovf_info.size = len(ovf)
        archive.addfile(ovf_info, io.BytesIO(ovf))

    result = storage.extract_ova(archive_path, tmp_path / "out")
    assert result.parent == tmp_path / "out"
    assert result.read_bytes() == b"diskdata"
    assert not (tmp_path / "escape.vmdk").exists()


@pytest.mark.skipif(shutil.which("qemu-img") is None, reason="qemu-img not installed")
async def test_import_ova(tmp_path: Path) -> None:
    import tarfile

    raw = tmp_path / "disk.raw"
    raw.write_bytes(b"\x00" * (1024 * 1024))
    ovf = tmp_path / "appliance.ovf"
    ovf.write_text("<ovf/>")
    ova = tmp_path / "appliance.ova"
    with tarfile.open(ova, "w") as archive:
        archive.add(raw, arcname="appliance-disk1.vmdk")
        archive.add(ovf, arcname="appliance.ovf")

    dest = tmp_path / "imported.qcow2"
    await storage.import_disk(ova, dest)
    assert storage.detect_disk_format(dest) == "qcow2"
