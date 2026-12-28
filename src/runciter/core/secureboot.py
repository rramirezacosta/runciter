"""Enroll Microsoft Secure Boot certificates into an OVMF variable store.

The OVMF `VARS` template ships with an empty key database, so Secure Boot would
stay in setup mode. This module reads the OVMF flash variable store (an
authenticated EFI variable store inside a firmware volume), writes PK, KEK and
db entries containing the Microsoft certificates, and writes it back with a
valid firmware-volume checksum.

Layout references: edk2 `MdeModulePkg/Include/Guid/VariableFormat.h` and
`OvmfPkg`'s variable store initialization.
"""

from __future__ import annotations

import struct
import uuid
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from runciter.core.store import atomic_write_bytes

EFI_GLOBAL_VARIABLE = uuid.UUID("8be4df61-93ca-11d2-aa0d-00e098032b8c")
EFI_IMAGE_SECURITY_DATABASE_GUID = uuid.UUID("d719b2cb-3d3a-4596-a3bc-dad00e67656f")
EFI_CERT_X509_GUID = uuid.UUID("a5c059a1-94e4-4aa7-87b5-ab155c2bf072")
EFI_AUTHENTICATED_VARIABLE_GUID = uuid.UUID("aaf32c78-947b-439a-a180-2e144ec37792")

VAR_ADDED = 0x3F
# NV | BS | RT | TIME_BASED_AUTHENTICATED_WRITE_ACCESS
ATTR_AUTHENTICATED = 0x27

STORAGE_HEADER_SIZE = 28
AUTH_HEADER_SIZE = 60

PK_CERT = "MicrosoftWindowsProductionPCA2011.der"
KEK_CERT = "MicrosoftCorporationKEKCA2011.der"
DB_CERTS = (
    "MicrosoftWindowsProductionPCA2011.der",
    "MicrosoftCorporationUEFICA2011.der",
    "WindowsUEFICA2023.der",
)


class VariableStoreError(RuntimeError):
    pass


@dataclass(slots=True)
class Variable:
    guid: uuid.UUID
    name: str
    attributes: int
    state: int
    monotonic: int
    timestamp: bytes
    pubkey_index: int
    data: bytes


def certificate(name: str) -> bytes:
    """Read one bundled Microsoft certificate (DER)."""
    return resources.files("runciter.resources").joinpath("secure-boot", name).read_bytes()


def signature_list(certificates: list[bytes]) -> bytes:
    """Concatenated EFI_SIGNATURE_LISTs (one per X.509 certificate).

    Each list holds a single signature because the certificates have different
    sizes, and one list can only hold same-sized entries.
    """
    owner = uuid.UUID("77fa9abd-0359-4d32-bd60-28f4e77f4a30")  # Microsoft
    out = b""
    for cert in certificates:
        entry = owner.bytes_le + cert
        out += (
            EFI_CERT_X509_GUID.bytes_le
            + struct.pack("<III", 28 + len(entry), 0, len(entry))
            + entry
        )
    return out


class VarStore:
    """An OVMF firmware-volume variable store."""

    def __init__(self, data: bytes) -> None:
        self.raw = bytearray(data)
        if len(self.raw) < 72 or self.raw[40:44] != b"_FVH":
            raise VariableStoreError("not an OVMF firmware volume (no _FVH signature)")
        self.fv_header_length = struct.unpack_from("<H", self.raw, 48)[0]
        if (
            self.fv_header_length < 52
            or self.fv_header_length % 2 != 0
            or self.fv_header_length + STORAGE_HEADER_SIZE > len(self.raw)
        ):
            raise VariableStoreError("invalid firmware volume header length")
        self.store_offset = self.fv_header_length
        store_sig = uuid.UUID(bytes_le=bytes(self.raw[self.store_offset : self.store_offset + 16]))
        if store_sig != EFI_AUTHENTICATED_VARIABLE_GUID:
            raise VariableStoreError("firmware volume does not contain an authenticated varstore")
        # VARIABLE_STORE_HEADER.Size includes the 28-byte header itself.
        self.store_size = struct.unpack_from("<I", self.raw, self.store_offset + 16)[0]
        if (
            self.store_size <= STORAGE_HEADER_SIZE
            or self.store_offset + self.store_size > len(self.raw)
        ):
            raise VariableStoreError("invalid variable store size")

    @classmethod
    def from_file(cls, path: Path) -> VarStore:
        return cls(path.read_bytes())

    # -- parsing ---------------------------------------------------------

    def variables(self) -> list[Variable]:
        variables: list[Variable] = []
        pos = self.store_offset + STORAGE_HEADER_SIZE
        end = self.store_offset + self.store_size
        while pos + AUTH_HEADER_SIZE <= end:
            if self.raw[pos : pos + 2] != b"\xaa\x55":
                break
            state = self.raw[pos + 2]
            attributes = struct.unpack_from("<I", self.raw, pos + 4)[0]
            monotonic = struct.unpack_from("<Q", self.raw, pos + 8)[0]
            timestamp = bytes(self.raw[pos + 16 : pos + 32])
            pubkey_index, name_size, data_size = struct.unpack_from("<III", self.raw, pos + 32)
            data_start = pos + AUTH_HEADER_SIZE + name_size
            if name_size == 0 or data_start > end or data_start + data_size > end:
                raise VariableStoreError("corrupted variable header bounds")
            guid = uuid.UUID(bytes_le=bytes(self.raw[pos + 44 : pos + 60]))
            name_bytes = bytes(self.raw[pos + 60 : data_start])
            name = name_bytes.decode("utf-16-le", "replace").rstrip("\x00")
            data = bytes(self.raw[data_start : data_start + data_size])
            variables.append(
                Variable(
                    guid=guid,
                    name=name,
                    attributes=attributes,
                    state=state,
                    monotonic=monotonic,
                    timestamp=timestamp,
                    pubkey_index=pubkey_index,
                    data=data,
                )
            )
            pos = (data_start + data_size + 3) & ~3
        return variables

    def find(self, guid: uuid.UUID, name: str) -> Variable | None:
        for variable in self.variables():
            if variable.state == VAR_ADDED and variable.guid == guid and variable.name == name:
                return variable
        return None

    # -- mutation ----------------------------------------------------------

    def upsert(
        self,
        guid: uuid.UUID,
        name: str,
        data: bytes,
        *,
        attributes: int = ATTR_AUTHENTICATED,
    ) -> None:
        existing = self.find(guid, name)
        entry = Variable(
            guid=guid,
            name=name,
            attributes=attributes,
            state=VAR_ADDED,
            monotonic=existing.monotonic if existing else 0,
            timestamp=existing.timestamp if existing else bytes(16),
            pubkey_index=existing.pubkey_index if existing else 0,
            data=data,
        )
        kept = [
            variable
            for variable in self.variables()
            if variable.state == VAR_ADDED and not (variable.guid == guid and variable.name == name)
        ]
        self._write_entries(kept + [entry])

    def _write_entries(self, variables: list[Variable]) -> None:
        start = self.store_offset + STORAGE_HEADER_SIZE
        end = self.store_offset + self.store_size
        encoded: list[tuple[Variable, bytes]] = []
        cursor = start
        for variable in variables:
            name_bytes = variable.name.encode("utf-16-le") + b"\x00\x00"
            needed = AUTH_HEADER_SIZE + len(name_bytes) + len(variable.data)
            if cursor + needed > end:
                raise VariableStoreError("variable store is full")
            encoded.append((variable, name_bytes))
            cursor = (cursor + needed + 3) & ~3
        for variable, name_bytes in encoded:
            struct.pack_into("<HBB", self.raw, start, 0x55AA, variable.state, 0)
            struct.pack_into("<I", self.raw, start + 4, variable.attributes)
            struct.pack_into("<Q", self.raw, start + 8, variable.monotonic)
            self.raw[start + 16 : start + 32] = variable.timestamp
            struct.pack_into(
                "<III",
                self.raw,
                start + 32,
                variable.pubkey_index,
                len(name_bytes),
                len(variable.data),
            )
            self.raw[start + 44 : start + 60] = variable.guid.bytes_le
            self.raw[start + 60 : start + 60 + len(name_bytes)] = name_bytes
            data_start = start + AUTH_HEADER_SIZE + len(name_bytes)
            self.raw[data_start : data_start + len(variable.data)] = variable.data
            start = (data_start + len(variable.data) + 3) & ~3
        self.raw[start:end] = b"\xff" * (end - start)
        self._fix_checksum()

    def _fix_checksum(self) -> None:
        struct.pack_into("<H", self.raw, 50, 0)
        total = 0
        header = self.raw[: self.fv_header_length]
        for index in range(0, len(header), 2):
            total += struct.unpack_from("<H", header, index)[0]
        checksum = (0x10000 - (total & 0xFFFF)) & 0xFFFF
        struct.pack_into("<H", self.raw, 50, checksum)

    def to_bytes(self) -> bytes:
        return bytes(self.raw)

    def save(self, path: Path) -> None:
        atomic_write_bytes(path, self.to_bytes(), mode=0o600)


def enroll_microsoft(path: Path) -> bool:
    """Enroll the Microsoft PK/KEK/db into the variable store at `path`.

    Returns True when something was written, False when PK was already
    enrolled (idempotent).
    """
    store = VarStore.from_file(path)
    if store.find(EFI_GLOBAL_VARIABLE, "PK") is not None:
        return False
    pk = certificate(PK_CERT)
    kek = certificate(KEK_CERT)
    db_certs = [certificate(name) for name in DB_CERTS]
    store.upsert(EFI_GLOBAL_VARIABLE, "PK", signature_list([pk]))
    store.upsert(EFI_GLOBAL_VARIABLE, "KEK", signature_list([kek]))
    store.upsert(EFI_IMAGE_SECURITY_DATABASE_GUID, "db", signature_list(db_certs))
    store.save(path)
    return True


def has_enrolled_keys(path: Path) -> bool:
    try:
        store = VarStore.from_file(path)
    except (OSError, VariableStoreError):
        return False
    return store.find(EFI_GLOBAL_VARIABLE, "PK") is not None
