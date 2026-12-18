import errno
import os
from pathlib import Path

import pytest

from runciter.core import storage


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
