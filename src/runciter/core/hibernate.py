"""Hibernate-to-disk: saved VM state manifest, paths and safety checks.

The VM state itself (guest RAM + device state) is a QEMU migration stream
written to ``<vm>/hibernate/state.bin``; ``manifest.json`` next to it records
what the state belongs to so a restore can be refused when the VM, its disks,
its NVRAM, the firmware or QEMU changed in between.

Pure Python (no GTK, no QEMU process management), so it is unit-testable and
shared by the engine, the CLI and the UI.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import json
import logging
import os
import shlex
import shutil
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from runciter.core.models import VmConfig
from runciter.core.store import atomic_write_text

log = logging.getLogger(__name__)

MANIFEST_SCHEMA_VERSION = 1
HIBERNATE_DIR = "hibernate"
MANIFEST_FILE = "manifest.json"
STATE_FILE = "state.bin"
PARTIAL_FILE = "state.bin.partial"
SAVE_LOCK_FILE = ".saving.lock"

# vm.toml keys that do not influence QEMU's device model.
_VOLATILE_KEYS = ("id", "name", "notes", "created", "modified", "power", "color_tag", "os_version")


class HibernateError(RuntimeError):
    """A hibernate/restore operation is not possible."""


def hibernate_dir(vm_dir: Path) -> Path:
    return vm_dir / HIBERNATE_DIR


def manifest_path(vm_dir: Path) -> Path:
    return hibernate_dir(vm_dir) / MANIFEST_FILE


def state_path(vm_dir: Path) -> Path:
    return hibernate_dir(vm_dir) / STATE_FILE


def partial_path(vm_dir: Path) -> Path:
    return hibernate_dir(vm_dir) / PARTIAL_FILE


def save_lock_path(vm_dir: Path) -> Path:
    return hibernate_dir(vm_dir) / SAVE_LOCK_FILE


def acquire_save_lock(vm_dir: Path) -> int:
    """Hold an exclusive lock while a hibernation save is in progress."""
    directory = hibernate_dir(vm_dir)
    directory.mkdir(parents=True, exist_ok=True)
    directory.chmod(0o700)
    flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(save_lock_path(vm_dir), flags, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise HibernateError("another hibernation save is already in progress") from None
    return fd


def release_save_lock(fd: int | None, vm_dir: Path) -> None:
    if fd is None:
        return
    with contextlib.suppress(OSError):
        fcntl.flock(fd, fcntl.LOCK_UN)
    with contextlib.suppress(OSError):
        os.close(fd)
    with contextlib.suppress(OSError):
        save_lock_path(vm_dir).unlink(missing_ok=True)


def is_saving(vm_dir: Path) -> bool:
    """True while another task/process holds the active hibernation save lock."""
    lock_file = save_lock_path(vm_dir)
    if not lock_file.is_file():
        return False
    try:
        fd = os.open(lock_file, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        except OSError as exc:
            return exc.errno in (errno.EAGAIN, errno.EACCES)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def clear(vm_dir: Path) -> None:
    """Delete the saved state and its manifest, if any."""
    shutil.rmtree(hibernate_dir(vm_dir), ignore_errors=True)


def utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# -- file stamps -----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FileStamp:
    """Identity + size + mtime of a file, to detect changes while hibernated."""

    path: str
    dev: int
    ino: int
    size: int
    mtime_ns: int

    @classmethod
    def capture(cls, path: Path) -> FileStamp | None:
        try:
            st = path.stat()
        except OSError:
            return None
        return cls(
            path=str(path),
            dev=st.st_dev,
            ino=st.st_ino,
            size=st.st_size,
            mtime_ns=st.st_mtime_ns,
        )

    def current(self) -> FileStamp | None:
        return FileStamp.capture(Path(self.path))

    def matches(self) -> bool:
        return self.current() == self

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "dev": self.dev,
            "ino": self.ino,
            "size": self.size,
            "mtime_ns": self.mtime_ns,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FileStamp:
        return cls(
            path=str(data["path"]),
            dev=int(data["dev"]),
            ino=int(data["ino"]),
            size=int(data["size"]),
            mtime_ns=int(data["mtime_ns"]),
        )


def capture_stamps(paths: list[Path]) -> list[FileStamp]:
    stamps: list[FileStamp] = []
    for path in paths:
        stamp = FileStamp.capture(path)
        if stamp is not None:
            stamps.append(stamp)
        else:
            log.warning("hibernate: could not stat %s", path)
    return stamps


# -- manifest --------------------------------------------------------------


@dataclass(slots=True)
class HibernateManifest:
    """What a saved state file belongs to (schema 1)."""

    vm_id: str
    created: str
    qemu_version: str
    accel: str
    gl: bool
    display: str
    was_paused: bool
    state_size: int
    vm_fingerprint: str
    schema_version: int = MANIFEST_SCHEMA_VERSION
    firmware: FileStamp | None = None
    nvram: FileStamp | None = None
    disks: list[FileStamp] = field(default_factory=list)
    media: list[FileStamp] = field(default_factory=list)
    key_files: list[FileStamp] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "schema_version": self.schema_version,
            "vm_id": self.vm_id,
            "created": self.created,
            "qemu_version": self.qemu_version,
            "accel": self.accel,
            "gl": self.gl,
            "display": self.display,
            "was_paused": self.was_paused,
            "state_size": self.state_size,
            "vm_fingerprint": self.vm_fingerprint,
            "disks": [stamp.to_dict() for stamp in self.disks],
            "media": [stamp.to_dict() for stamp in self.media],
            "key_files": [stamp.to_dict() for stamp in self.key_files],
        }
        if self.firmware is not None:
            data["firmware"] = self.firmware.to_dict()
        if self.nvram is not None:
            data["nvram"] = self.nvram.to_dict()
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> HibernateManifest:
        schema = int(data.get("schema_version", 0))
        if schema != MANIFEST_SCHEMA_VERSION:
            raise ValueError(f"unsupported hibernate manifest schema {schema}")
        firmware = data.get("firmware")
        nvram = data.get("nvram")
        return cls(
            schema_version=schema,
            vm_id=str(data["vm_id"]),
            created=str(data["created"]),
            qemu_version=str(data.get("qemu_version", "")),
            accel=str(data.get("accel", "kvm")),
            gl=bool(data.get("gl", False)),
            display=str(data.get("display", "dbus")),
            was_paused=bool(data.get("was_paused", False)),
            state_size=int(data.get("state_size", 0)),
            vm_fingerprint=str(data.get("vm_fingerprint", "")),
            firmware=FileStamp.from_dict(firmware) if isinstance(firmware, dict) else None,
            nvram=FileStamp.from_dict(nvram) if isinstance(nvram, dict) else None,
            disks=[FileStamp.from_dict(item) for item in data.get("disks", [])],
            media=[FileStamp.from_dict(item) for item in data.get("media", [])],
            key_files=[FileStamp.from_dict(item) for item in data.get("key_files", [])],
        )

    @classmethod
    def create(
        cls,
        vm: VmConfig,
        *,
        qemu_version: str,
        accel: str,
        gl: bool,
        display: str,
        was_paused: bool,
        state_size: int,
        firmware_code: Path | None,
        nvram_path: Path | None,
        disk_paths: list[Path],
        media_paths: list[Path],
        key_paths: list[Path],
    ) -> HibernateManifest:
        return cls(
            vm_id=vm.id,
            created=utc_now(),
            qemu_version=qemu_version,
            accel=accel,
            gl=gl,
            display=display,
            was_paused=was_paused,
            state_size=state_size,
            vm_fingerprint=vm_fingerprint(vm),
            firmware=FileStamp.capture(firmware_code) if firmware_code is not None else None,
            nvram=FileStamp.capture(nvram_path) if nvram_path is not None else None,
            disks=capture_stamps(disk_paths),
            media=capture_stamps(media_paths),
            key_files=capture_stamps(key_paths),
        )


def write_manifest(vm_dir: Path, manifest: HibernateManifest) -> None:
    path = manifest_path(vm_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    atomic_write_text(path, json.dumps(manifest.to_dict(), indent=2, sort_keys=True) + "\n")


def read_manifest(vm_dir: Path) -> HibernateManifest | None:
    try:
        data = json.loads(manifest_path(vm_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    try:
        return HibernateManifest.from_dict(data)
    except (KeyError, TypeError, ValueError) as exc:
        log.warning("hibernate: ignoring broken manifest in %s: %s", vm_dir, exc)
        return None


def load_manifest(vm_dir: Path) -> HibernateManifest | None:
    """Read the manifest, cleaning up leftovers from interrupted saves.

    A manifest whose state file is missing or truncated is dropped: the save
    never completed, and keeping it would block a normal start forever.
    Never touches files while an active hibernation save holds the save lock.
    """
    if is_saving(vm_dir):
        return None
    manifest = read_manifest(vm_dir)
    if manifest is None:
        partial_path(vm_dir).unlink(missing_ok=True)
        return None
    state = state_path(vm_dir)
    try:
        size = state.stat().st_size
    except OSError:
        size = -1
    if size != manifest.state_size:
        log.warning(
            "hibernate: dropping manifest for %s (state file is %s, expected %d bytes)",
            vm_dir,
            "missing" if size < 0 else f"{size} bytes",
            manifest.state_size,
        )
        clear(vm_dir)
        return None
    partial_path(vm_dir).unlink(missing_ok=True)
    return manifest


# -- compatibility ---------------------------------------------------------


def vm_fingerprint(vm: VmConfig) -> str:
    """Hash the parts of `vm.toml` that shape QEMU's device model."""
    data = vm.to_dict()
    for key in _VOLATILE_KEYS:
        data.pop(key, None)
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def migration_blockers(vm: VmConfig, *, gl: bool) -> list[str]:
    """Reasons this VM cannot be hibernated (QEMU migration incompatibilities)."""
    blockers: list[str] = []
    if any(share.enabled for share in vm.shares):
        blockers.append("shared folders (virtiofs) cannot be migrated")
    if vm.usb_devices:
        blockers.append("USB passthrough devices cannot be migrated")
    if vm.system.tpm:
        blockers.append("the virtual TPM cannot be hibernated yet")
    if gl:
        blockers.append(
            "3D acceleration (virgl) is not migratable; start the VM with GL off to hibernate it"
        )
    return blockers


def free_space_problem(vm_dir: Path, memory_mb: int) -> str | None:
    try:
        free = shutil.disk_usage(vm_dir).free
    except OSError:
        return None
    needed = int(memory_mb * 1024 * 1024 * 1.1) + 64 * 1024 * 1024
    if free < needed:
        return (
            f"not enough free disk space to hibernate: need about "
            f"{needed // (1024 * 1024)} MB, {free // (1024 * 1024)} MB available"
        )
    return None


def check_restorable(
    vm: VmConfig,
    vm_dir: Path,
    manifest: HibernateManifest,
    *,
    force: bool = False,
) -> list[str]:
    """Problems that make restoring this state unsafe.

    Disk/NVRAM/media changes are always fatal; configuration and QEMU version
    differences can be overridden (`force`) by a user who knows the risk.
    """
    problems: list[str] = []
    if manifest.vm_id != vm.id:
        problems.append(f"saved state belongs to another VM ({manifest.vm_id})")
    if not force and manifest.vm_fingerprint != vm_fingerprint(vm):
        problems.append(
            "the VM hardware configuration changed since it was hibernated "
            "(restore with --force only if you know the change is harmless)"
        )
    state = state_path(vm_dir)
    try:
        state_size = state.stat().st_size
    except OSError:
        state_size = -1
    if state_size < 0:
        problems.append(f"saved state file is missing: {state}")
    elif state_size != manifest.state_size:
        problems.append(
            f"saved state file is truncated ({state_size} of {manifest.state_size} bytes)"
        )

    def check_stamp(stamp: FileStamp | None, label: str) -> None:
        if stamp is None:
            return
        if not stamp.matches():
            problems.append(f"{label} changed since hibernation: {stamp.path}")

    check_stamp(manifest.firmware, "UEFI firmware")
    check_stamp(manifest.nvram, "NVRAM")
    for stamp in manifest.disks:
        check_stamp(stamp, "disk")
    for stamp in manifest.media:
        check_stamp(stamp, "attached media")
    for stamp in manifest.key_files:
        check_stamp(stamp, "disk encryption key")
    return problems


# -- migration transport ---------------------------------------------------


def migration_uri(path: Path, *, incoming: bool, transport: str = "file") -> str:
    """QEMU migration URI for a state file.

    `file:` is supported by the bundled QEMU; `exec:` is the fallback for older
    local builds and is direction-dependent (`cat >` to save, `cat <` to load).
    """
    if transport == "file":
        escaped = str(path).replace(",", ",,")
        return f"file:{escaped}"
    redirect = "<" if incoming else ">"
    return f"exec:cat {redirect} {shlex.quote(str(path))}"


def prepare_state_file(vm_dir: Path) -> Path:
    """Create the hibernate dir (0700) and the partial state file (0600)."""
    directory = hibernate_dir(vm_dir)
    directory.mkdir(parents=True, exist_ok=True)
    directory.chmod(0o700)
    path = partial_path(vm_dir)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    os.close(fd)
    return path
