from pathlib import Path

import pytest

from runciter.core import secureboot

HOST_VARS_TEMPLATES = [
    Path("/usr/share/OVMF/OVMF_VARS.fd"),
    Path("/usr/share/OVMF/OVMF_VARS.secboot.fd"),
    Path("/usr/share/edk2/ovmf/OVMF_VARS.fd"),
]


def host_template() -> Path:
    for path in HOST_VARS_TEMPLATES:
        if path.is_file():
            return path
    pytest.skip("no OVMF vars template on this host")


def test_signature_list_layout() -> None:
    certs = [secureboot.certificate("MicrosoftWindowsProductionPCA2011.der")]
    data = secureboot.signature_list(certs)
    assert data[:16] == secureboot.EFI_CERT_X509_GUID.bytes_le
    list_size = int.from_bytes(data[16:20], "little")
    assert list_size == len(data)
    assert int.from_bytes(data[20:24], "little") == 0  # signature header size
    entry_size = int.from_bytes(data[24:28], "little")
    assert entry_size == 16 + len(certs[0])


def test_signature_list_multiple_certs() -> None:
    certs = [
        secureboot.certificate("MicrosoftWindowsProductionPCA2011.der"),
        secureboot.certificate("MicrosoftCorporationUEFICA2011.der"),
    ]
    data = secureboot.signature_list(certs)
    # Two concatenated lists, one per certificate.
    offset = 0
    seen = 0
    while offset < len(data):
        assert data[offset : offset + 16] == secureboot.EFI_CERT_X509_GUID.bytes_le
        size = int.from_bytes(data[offset + 16 : offset + 20], "little")
        offset += size
        seen += 1
    assert offset == len(data)
    assert seen == 2


def test_enroll_into_host_template(tmp_path: Path) -> None:
    template = host_template()
    nvram = tmp_path / "nvram.fd"
    nvram.write_bytes(template.read_bytes())
    original = nvram.read_bytes()

    assert secureboot.has_enrolled_keys(nvram) is False
    assert secureboot.enroll_microsoft(nvram) is True
    assert secureboot.has_enrolled_keys(nvram) is True
    # Idempotent
    assert secureboot.enroll_microsoft(nvram) is False

    data = nvram.read_bytes()
    assert len(data) == len(original)

    store = secureboot.VarStore(data)
    pk = store.find(secureboot.EFI_GLOBAL_VARIABLE, "PK")
    kek = store.find(secureboot.EFI_GLOBAL_VARIABLE, "KEK")
    db = store.find(secureboot.EFI_IMAGE_SECURITY_DATABASE_GUID, "db")
    assert pk is not None and pk.data
    assert kek is not None and kek.data
    assert db is not None and db.data
    assert secureboot.certificate("MicrosoftWindowsProductionPCA2011.der") in pk.data
    assert secureboot.certificate("MicrosoftCorporationKEKCA2011.der") in kek.data
    assert secureboot.certificate("MicrosoftCorporationUEFICA2011.der") in db.data
    assert secureboot.certificate("WindowsUEFICA2023.der") in db.data

    # The firmware volume header checksum must still add up to zero.
    header_length = store.fv_header_length
    total = sum(int.from_bytes(data[i : i + 2], "little") for i in range(0, header_length, 2))
    assert total & 0xFFFF == 0


def test_enroll_preserves_other_variables(tmp_path: Path) -> None:
    template = host_template()
    nvram = tmp_path / "nvram.fd"
    nvram.write_bytes(template.read_bytes())
    before = {(v.guid, v.name) for v in secureboot.VarStore(nvram.read_bytes()).variables()}
    secureboot.enroll_microsoft(nvram)
    after = {(v.guid, v.name) for v in secureboot.VarStore(nvram.read_bytes()).variables()}
    assert before <= after


def _synthetic_ovmf_vars(store_size: int = 0x10000, ftw_sentinel: bytes = b"FTW_HDR!" * 4) -> bytes:
    """Build a minimal synthetic OVMF VARS volume with an adjacent FTW sentinel."""
    import struct

    fv_hdr_len = 0x48
    buf = bytearray(b"\xff" * (fv_hdr_len + store_size + len(ftw_sentinel)))
    buf[40:44] = b"_FVH"
    struct.pack_into("<H", buf, 48, fv_hdr_len)
    # Authenticated variable store header (28 bytes)
    buf[fv_hdr_len : fv_hdr_len + 16] = secureboot.EFI_AUTHENTICATED_VARIABLE_GUID.bytes_le
    struct.pack_into("<I", buf, fv_hdr_len + 16, store_size)
    # Place FTW working block sentinel right after the variable store
    ftw_offset = fv_hdr_len + store_size
    buf[ftw_offset : ftw_offset + len(ftw_sentinel)] = ftw_sentinel
    return bytes(buf)


def test_enroll_synthetic_preserves_ftw_working_block(tmp_path: Path) -> None:
    sentinel = b"FTW_WORKING_BLOCK_HEADER_32BYTES"
    nvram = tmp_path / "nvram.fd"
    nvram.write_bytes(_synthetic_ovmf_vars(ftw_sentinel=sentinel))

    assert secureboot.has_enrolled_keys(nvram) is False
    assert secureboot.enroll_microsoft(nvram) is True
    assert secureboot.has_enrolled_keys(nvram) is True
    assert secureboot.enroll_microsoft(nvram) is False

    data = nvram.read_bytes()
    store = secureboot.VarStore(data)
    ftw_offset = store.store_offset + store.store_size
    # Regression test: enrolling keys must never overwrite the adjacent FTW header.
    assert data[ftw_offset : ftw_offset + len(sentinel)] == sentinel
    assert store.find(secureboot.EFI_GLOBAL_VARIABLE, "PK") is not None
    assert store.find(secureboot.EFI_GLOBAL_VARIABLE, "KEK") is not None
    assert store.find(secureboot.EFI_IMAGE_SECURITY_DATABASE_GUID, "db") is not None

    total = sum(
        int.from_bytes(data[i : i + 2], "little") for i in range(0, store.fv_header_length, 2)
    )
    assert total & 0xFFFF == 0


def test_reject_non_firmware_volume(tmp_path: Path) -> None:
    bogus = tmp_path / "bogus.fd"
    bogus.write_bytes(b"\x00" * 256)
    with pytest.raises(secureboot.VariableStoreError):
        secureboot.VarStore.from_file(bogus)
