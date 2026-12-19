"""Tests for the pure-Python ISO 9660 + Joliet builder."""

from __future__ import annotations

import shutil
import stat
import struct
import subprocess
from pathlib import Path

import pytest

from runciter.core import iso9660, storage


def _parse_joliet_files(image: bytes) -> dict[str, bytes]:
    """Read back files from the Joliet Supplementary Volume Descriptor."""
    svd = image[17 * 2048 : 18 * 2048]
    assert svd[0] == 2
    assert svd[1:6] == b"CD001"
    assert svd[88:91] == b"%/E"

    root_rec = svd[156 : 156 + 34]
    root_lba = struct.unpack("<I", root_rec[2:6])[0]
    root_size = struct.unpack("<I", root_rec[10:14])[0]
    root_data = image[root_lba * 2048 : root_lba * 2048 + root_size]

    files: dict[str, bytes] = {}
    offset = 0
    while offset < len(root_data):
        rec_len = root_data[offset]
        if rec_len == 0:
            next_sector = ((offset // 2048) + 1) * 2048
            offset = next_sector
            continue
        rec = root_data[offset : offset + rec_len]
        offset += rec_len
        flags = rec[25]
        if flags & 0x02:
            continue
        lba = struct.unpack("<I", rec[2:6])[0]
        size = struct.unpack("<I", rec[10:14])[0]
        id_len = rec[32]
        name = rec[33 : 33 + id_len].decode("utf-16-be").removesuffix(";1")
        files[name] = image[lba * 2048 : lba * 2048 + size]
    return files


def test_build_iso_roundtrip_joliet_and_volume_label(tmp_path: Path) -> None:
    xml = b'<?xml version="1.0" encoding="utf-8"?><unattend/>'
    script = b"Write-Host 'hello'\r\n"
    image = iso9660.build_iso(
        {"autounattend.xml": xml, "runciter-firstlogon.ps1": script},
        volume_id="RUNCITER_UNATTEND",
    )
    assert len(image) % 2048 == 0

    # PVD signature & volume label readable by our own storage.iso_volume_label
    iso_path = tmp_path / "unattend.iso"
    iso_path.write_bytes(image)
    assert storage.iso_volume_label(iso_path) == "RUNCITER_UNATTEND"

    # Joliet entries read back byte-for-byte
    extracted = _parse_joliet_files(image)
    assert extracted == {"autounattend.xml": xml, "runciter-firstlogon.ps1": script}


def test_build_iso_rejects_nested_paths() -> None:
    with pytest.raises(ValueError, match="root-level"):
        iso9660.build_iso({"sub/autounattend.xml": b"x"})


def test_write_iso_sets_private_permissions(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "unattend.iso"
    iso9660.write_iso(target, {"autounattend.xml": b"<unattend/>"})
    assert target.is_file()
    mode = stat.S_IMODE(target.stat().st_mode)
    assert mode == 0o600


@pytest.mark.skipif(shutil.which("isoinfo") is None, reason="isoinfo not installed")
def test_build_iso_readable_by_isoinfo(tmp_path: Path) -> None:
    xml = b'<?xml version="1.0" encoding="utf-8"?><unattend>hello</unattend>\n'
    target = tmp_path / "unattend.iso"
    iso9660.write_iso(target, {"autounattend.xml": xml})
    result = subprocess.run(
        ["isoinfo", "-J", "-x", "/autounattend.xml;1", "-i", str(target)],
        capture_output=True,
        check=True,
    )
    assert result.stdout == xml
