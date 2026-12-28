"""Minimal pure-Python ISO 9660 + Joliet image builder.

Used to package `autounattend.xml` (and optional first-logon helper scripts)
into a tiny readonly CD-ROM image without requiring `xorriso` or `genisoimage`.
"""

from __future__ import annotations

import re
import struct
from datetime import UTC, datetime
from pathlib import Path

from runciter.core.store import atomic_write_bytes

SECTOR_SIZE = 2048
_JOLIET_ESCAPE = b"%/E"  # UCS-2 Level 3


def _both16(value: int) -> bytes:
    return struct.pack("<H", value) + struct.pack(">H", value)


def _both32(value: int) -> bytes:
    return struct.pack("<I", value) + struct.pack(">I", value)


def _pad_sector(data: bytes) -> bytes:
    rem = len(data) % SECTOR_SIZE
    return data if rem == 0 else data + b"\x00" * (SECTOR_SIZE - rem)


def _sectors_for(size: int) -> int:
    return max(1, (size + SECTOR_SIZE - 1) // SECTOR_SIZE)


def _dir_timestamp(dt: datetime) -> bytes:
    return bytes(
        [
            max(0, min(255, dt.year - 1900)),
            dt.month,
            dt.day,
            dt.hour,
            dt.minute,
            dt.second,
            0,  # UTC offset in 15-min intervals
        ]
    )


def _pvd_timestamp(dt: datetime) -> bytes:
    return dt.strftime("%Y%m%d%H%M%S00").encode("ascii") + b"\x00"


def _d_chars(text: str, length: int) -> bytes:
    cleaned = re.sub(r"[^A-Z0-9_]", "_", text.upper())
    raw = cleaned.encode("ascii")[:length]
    return raw.ljust(length, b" ")


def _utf16be_padded(text: str, byte_len: int) -> bytes:
    even_len = byte_len - (byte_len % 2)
    encoded = text.encode("utf-16-be")[:even_len]
    pad_chars = (even_len - len(encoded)) // 2
    out = encoded + (b"\x00 " * pad_chars)
    return out + b"\x00" if byte_len % 2 else out


def _iso_level1_name(filename: str, used: set[str]) -> bytes:
    """Convert a filename to a unique ECMA-119 Level 1 identifier (`NAME.EXT;1`)."""
    if "." in filename:
        stem, dot, ext = filename.rpartition(".")
    else:
        stem, dot, ext = filename, "", ""
    clean_stem = re.sub(r"[^A-Z0-9_]", "_", stem.upper()) or "FILE"
    clean_ext = re.sub(r"[^A-Z0-9_]", "_", ext.upper()) if dot else ""
    base_stem = clean_stem[:8]
    base_ext = clean_ext[:3]
    candidate = f"{base_stem}.{base_ext}"
    counter = 1
    while candidate in used:
        suffix = f"_{counter}"
        candidate = f"{base_stem[: 8 - len(suffix)]}{suffix}.{base_ext}"
        counter += 1
    used.add(candidate)
    return f"{candidate};1".encode("ascii")


def _joliet_name(filename: str, used: set[str]) -> bytes:
    """Encode a unique filename for Joliet (UTF-16BE, max 64 UCS-2 code units incl. `;1`)."""
    # Keep BMP codepoints only so UTF-16BE stays 2 bytes/char (<= 128 bytes).
    bmp = "".join(ch if ord(ch) <= 0xFFFF else "_" for ch in filename)
    base = bmp[:62]
    candidate = base
    counter = 1
    while candidate.lower() in used:
        suffix = f"_{counter}"
        candidate = f"{base[: 62 - len(suffix)]}{suffix}"
        counter += 1
    used.add(candidate.lower())
    return (candidate + ";1").encode("utf-16-be")


def _dir_record(
    identifier: bytes,
    extent_lba: int,
    data_length: int,
    *,
    is_dir: bool,
    timestamp: bytes,
) -> bytes:
    id_len = len(identifier)
    rec_len = 33 + id_len + (1 if id_len % 2 == 0 else 0)
    flags = 0x02 if is_dir else 0x00
    body = bytearray()
    body.append(rec_len)
    body.append(0)  # extended attribute record length
    body.extend(_both32(extent_lba))
    body.extend(_both32(data_length))
    body.extend(timestamp)
    body.append(flags)
    body.append(0)  # file unit size
    body.append(0)  # interleave gap size
    body.extend(_both16(1))  # volume sequence number
    body.append(id_len)
    body.extend(identifier)
    if len(body) < rec_len:
        body.append(0)
    return bytes(body)


def _pack_directory(records: list[bytes]) -> bytes:
    """Pack directory records into 2048-byte sectors without crossing boundaries."""
    out = bytearray()
    sector_used = 0
    for rec in records:
        if sector_used + len(rec) > SECTOR_SIZE:
            out.extend(b"\x00" * (SECTOR_SIZE - sector_used))
            sector_used = 0
        out.extend(rec)
        sector_used += len(rec)
    if sector_used > 0 or not out:
        out.extend(b"\x00" * (SECTOR_SIZE - sector_used))
    return bytes(out)


def _path_table(root_lba: int, *, big_endian: bool) -> bytes:
    fmt = ">I" if big_endian else "<I"
    parent_fmt = ">H" if big_endian else "<H"
    entry = b"\x01\x00" + struct.pack(fmt, root_lba) + struct.pack(parent_fmt, 1) + b"\x00\x00"
    return entry


def _volume_descriptor(
    *,
    vd_type: int,
    volume_id: bytes,
    volume_sectors: int,
    path_table_size: int,
    l_path_lba: int,
    m_path_lba: int,
    root_record: bytes,
    pvd_time: bytes,
    escape_seq: bytes = b"",
) -> bytes:
    buf = bytearray(SECTOR_SIZE)
    buf[0] = vd_type
    buf[1:6] = b"CD001"
    buf[6] = 1  # version
    buf[8:40] = b" " * 32 if vd_type == 1 else _utf16be_padded("", 32)
    buf[40:72] = volume_id
    buf[80:88] = _both32(volume_sectors)
    if escape_seq:
        buf[88 : 88 + len(escape_seq)] = escape_seq
    buf[120:124] = _both16(1)  # volume set size
    buf[124:128] = _both16(1)  # volume sequence number
    buf[128:132] = _both16(SECTOR_SIZE)
    buf[132:140] = _both32(path_table_size)
    buf[140:144] = struct.pack("<I", l_path_lba)
    buf[148:152] = struct.pack(">I", m_path_lba)
    buf[156 : 156 + len(root_record)] = root_record
    blank = b" " * 128 if vd_type == 1 else _utf16be_padded("", 128)
    buf[190:318] = blank  # volume set id
    buf[318:446] = blank  # publisher id
    buf[446:574] = blank  # data preparer id
    buf[574:702] = _d_chars("RUNCITER", 128) if vd_type == 1 else _utf16be_padded("Runciter", 128)
    blank37 = b" " * 37 if vd_type == 1 else _utf16be_padded("", 37)
    buf[702:739] = blank37
    buf[739:776] = blank37
    buf[776:813] = blank37
    buf[813:830] = pvd_time
    buf[830:847] = pvd_time
    buf[847:864] = b"0" * 16 + b"\x00"
    buf[864:881] = b"0" * 16 + b"\x00"
    buf[881] = 1  # file structure version
    return bytes(buf)


def build_iso(
    files: dict[str, bytes],
    *,
    volume_id: str = "UNATTEND",
    timestamp: datetime | None = None,
) -> bytes:
    """Build an ISO 9660 + Joliet image containing root-level `files`."""
    for name, data in files.items():
        if not name or name in (".", "..") or "/" in name or "\\" in name or "\x00" in name:
            raise ValueError(f"only root-level filenames are supported: {name!r}")
        if len(data) >= 2**32:
            raise ValueError(f"file {name!r} exceeds 4 GiB ISO 9660 limit")

    now = (timestamp or datetime.now(UTC)).astimezone(UTC)
    dir_ts = _dir_timestamp(now)
    pvd_ts = _pvd_timestamp(now)

    # Prepare ISO Level 1 and Joliet identifiers for each file.
    used_l1: set[str] = set()
    used_jol: set[str] = set()
    entries: list[tuple[bytes, bytes, bytes]] = []
    for name in sorted(files):
        data = files[name]
        entries.append((_iso_level1_name(name, used_l1), _joliet_name(name, used_jol), data))

    # Fixed layout for descriptors and path tables:
    # 0..15:  System area (16 sectors)
    # 16:     Primary Volume Descriptor
    # 17:     Supplementary Volume Descriptor (Joliet)
    # 18:     Volume Descriptor Set Terminator
    # 19:     PVD L-Path Table
    # 20:     PVD M-Path Table
    # 21:     Joliet L-Path Table
    # 22:     Joliet M-Path Table
    # 23..:   PVD Root Directory, Joliet Root Directory, then file extents
    pvd_l_path_lba = 19
    pvd_m_path_lba = 20
    joliet_l_path_lba = 21
    joliet_m_path_lba = 22
    pvd_root_lba = 23

    # First pass to measure root directory sizes (usually 1 sector each).
    dummy_pvd_recs = [
        _dir_record(b"\x00", 0, SECTOR_SIZE, is_dir=True, timestamp=dir_ts),
        _dir_record(b"\x01", 0, SECTOR_SIZE, is_dir=True, timestamp=dir_ts),
        *[
            _dir_record(l1, 0, len(data), is_dir=False, timestamp=dir_ts)
            for l1, _jol, data in sorted(entries, key=lambda e: e[0])
        ],
    ]
    pvd_root_sectors = len(_pack_directory(dummy_pvd_recs)) // SECTOR_SIZE
    joliet_root_lba = pvd_root_lba + pvd_root_sectors

    dummy_jol_recs = [
        _dir_record(b"\x00", 0, SECTOR_SIZE, is_dir=True, timestamp=dir_ts),
        _dir_record(b"\x01", 0, SECTOR_SIZE, is_dir=True, timestamp=dir_ts),
        *[
            _dir_record(jol, 0, len(data), is_dir=False, timestamp=dir_ts)
            for _l1, jol, data in sorted(entries, key=lambda e: e[1])
        ],
    ]
    joliet_root_sectors = len(_pack_directory(dummy_jol_recs)) // SECTOR_SIZE

    # Assign LBAs to file extents (empty files get LBA 0 so they never point past EOF).
    next_lba = joliet_root_lba + joliet_root_sectors
    placed: list[tuple[bytes, bytes, bytes, int]] = []
    for l1, jol, data in entries:
        if data:
            lba = next_lba
            next_lba += _sectors_for(len(data))
        else:
            lba = 0
        placed.append((l1, jol, data, lba))

    total_sectors = next_lba

    # Build final root directories.
    pvd_root_size = pvd_root_sectors * SECTOR_SIZE
    pvd_root_records = [
        _dir_record(b"\x00", pvd_root_lba, pvd_root_size, is_dir=True, timestamp=dir_ts),
        _dir_record(b"\x01", pvd_root_lba, pvd_root_size, is_dir=True, timestamp=dir_ts),
        *[
            _dir_record(l1, lba, len(data), is_dir=False, timestamp=dir_ts)
            for l1, _jol, data, lba in sorted(placed, key=lambda e: e[0])
        ],
    ]
    pvd_root_bytes = _pack_directory(pvd_root_records)

    joliet_root_size = joliet_root_sectors * SECTOR_SIZE
    joliet_root_records = [
        _dir_record(b"\x00", joliet_root_lba, joliet_root_size, is_dir=True, timestamp=dir_ts),
        _dir_record(b"\x01", joliet_root_lba, joliet_root_size, is_dir=True, timestamp=dir_ts),
        *[
            _dir_record(jol, lba, len(data), is_dir=False, timestamp=dir_ts)
            for _l1, jol, data, lba in sorted(placed, key=lambda e: e[1])
        ],
    ]
    joliet_root_bytes = _pack_directory(joliet_root_records)

    # Path tables (10 bytes each).
    pvd_l_pt = _path_table(pvd_root_lba, big_endian=False)
    pvd_m_pt = _path_table(pvd_root_lba, big_endian=True)
    jol_l_pt = _path_table(joliet_root_lba, big_endian=False)
    jol_m_pt = _path_table(joliet_root_lba, big_endian=True)

    # Volume descriptors.
    pvd = _volume_descriptor(
        vd_type=1,
        volume_id=_d_chars(volume_id, 32),
        volume_sectors=total_sectors,
        path_table_size=len(pvd_l_pt),
        l_path_lba=pvd_l_path_lba,
        m_path_lba=pvd_m_path_lba,
        root_record=pvd_root_records[0],
        pvd_time=pvd_ts,
    )
    svd = _volume_descriptor(
        vd_type=2,
        volume_id=_utf16be_padded(volume_id, 32),
        volume_sectors=total_sectors,
        path_table_size=len(jol_l_pt),
        l_path_lba=joliet_l_path_lba,
        m_path_lba=joliet_m_path_lba,
        root_record=joliet_root_records[0],
        pvd_time=pvd_ts,
        escape_seq=_JOLIET_ESCAPE,
    )
    term = bytearray(SECTOR_SIZE)
    term[0] = 255
    term[1:6] = b"CD001"
    term[6] = 1

    # Assemble image.
    out = bytearray(16 * SECTOR_SIZE)
    out.extend(pvd)
    out.extend(svd)
    out.extend(term)
    out.extend(_pad_sector(pvd_l_pt))
    out.extend(_pad_sector(pvd_m_pt))
    out.extend(_pad_sector(jol_l_pt))
    out.extend(_pad_sector(jol_m_pt))
    out.extend(pvd_root_bytes)
    out.extend(joliet_root_bytes)
    for _l1, _jol, data, _lba in placed:
        if data:
            out.extend(_pad_sector(data))
    if len(out) != total_sectors * SECTOR_SIZE:
        raise ValueError(
            f"ISO layout mismatch: built {len(out)} bytes, expected {total_sectors * SECTOR_SIZE}"
        )
    return bytes(out)


def write_iso(
    path: Path,
    files: dict[str, bytes],
    *,
    volume_id: str = "UNATTEND",
    mode: int = 0o600,
) -> Path:
    """Write an ISO 9660 + Joliet image atomically with restricted permissions."""
    payload = build_iso(files, volume_id=volume_id)
    atomic_write_bytes(path, payload, mode=mode)
    return path
