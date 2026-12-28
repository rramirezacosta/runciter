"""Typed VM configuration model.

Pure Python: no GTK, no QEMU. `VmConfig` maps 1:1 to `vm.toml` (PLAN §4.2) and
validates itself before anything is written to disk.
"""

from __future__ import annotations

import random
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

SCHEMA_VERSION = 1

ARCHES = ("x86_64", "aarch64")
MACHINES = {"x86_64": "q35", "aarch64": "virt"}
FIRMWARE_KINDS = ("bios", "uefi")
GL_MODES = ("auto", "on", "off")
AUDIO_MODELS = ("hda", "virtio")
DISK_FORMATS = ("qcow2", "raw")
DISK_BUSES = ("virtio", "nvme", "sata")
DISK_CACHE_MODES = ("writeback", "none", "directsync", "writethrough")
NIC_MODES = ("user", "none", "bridge")
NIC_MODELS = ("virtio-net-pci", "e1000e", "e1000", "rtl8139", "vmxnet3", "virtio-net-device")
MEDIA_TYPES = ("cdrom", "floppy")
COLOR_TAGS = ("", "indigo", "blue", "teal", "green", "amber", "orange", "red", "purple")
SHARE_TAG_MAX_BYTES = 36
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_SHARE_TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_BRIDGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,14}$")
_CPU_TOKEN_RE = re.compile(r"^[A-Za-z0-9._+-]+(=[A-Za-z0-9._+-]+)?$")
_MAC_RE = re.compile(r"^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")


class ValidationError(ValueError):
    """Raised when a VM configuration is not usable."""

    def __init__(self, problems: list[str]) -> None:
        self.problems = problems
        super().__init__("; ".join(problems))


def utc_now() -> str:
    """Current UTC time in the `vm.toml` timestamp format."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_uuid() -> str:
    return str(uuid.uuid4())


def new_mac() -> str:
    """A random locally-administered MAC in QEMU's 52:54:00 OUI."""
    suffix = ":".join(f"{random.randrange(256):02x}" for _ in range(3))
    return f"52:54:00:{suffix}"


def _require(cond: bool, problems: list[str], message: str) -> None:
    if not cond:
        problems.append(message)


def _as_int(value: Any, default: int, field_name: str) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValidationError([f"{field_name} must be an integer"])
    try:
        return int(value)
    except ValueError as exc:
        raise ValidationError([f"{field_name} must be an integer"]) from exc


def _as_dict(value: Any, field_name: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValidationError([f"{field_name} must be a table"])
    return value


def _as_list(value: Any, field_name: str) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ValidationError([f"{field_name} must be a list of tables"])
    return [item for item in value if isinstance(item, dict)]


def _valid_cpu_model(model: str) -> bool:
    if not model or model.strip() != model:
        return False
    parts = model.split(",")
    return all(bool(_CPU_TOKEN_RE.fullmatch(part)) for part in parts)


@dataclass(slots=True)
class SystemConfig:
    arch: str = "x86_64"
    machine: str = "q35"
    firmware: str = "uefi"
    secure_boot: bool = False
    tpm: bool = False

    def validate(self, problems: list[str]) -> None:
        _require(self.arch in ARCHES, problems, f"system.arch must be one of {ARCHES}")
        _require(
            self.machine == MACHINES.get(self.arch, ""),
            problems,
            f"system.machine must be {MACHINES.get(self.arch)!r} for {self.arch}",
        )
        _require(
            self.firmware in FIRMWARE_KINDS,
            problems,
            f"system.firmware must be one of {FIRMWARE_KINDS}",
        )
        _require(
            not (self.firmware == "bios" and self.arch == "aarch64"),
            problems,
            "system.firmware 'bios' is not supported on aarch64",
        )
        _require(
            not (self.secure_boot and self.firmware != "uefi"),
            problems,
            "system.secure_boot requires system.firmware = 'uefi'",
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "arch": self.arch,
            "machine": self.machine,
            "firmware": self.firmware,
            "secure_boot": self.secure_boot,
            "tpm": self.tpm,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SystemConfig:
        arch = str(data.get("arch", "x86_64"))
        default_machine = MACHINES.get(arch, "q35")
        return cls(
            arch=arch,
            machine=str(data.get("machine", default_machine)),
            firmware=str(data.get("firmware", "uefi")),
            secure_boot=bool(data.get("secure_boot", False)),
            tpm=bool(data.get("tpm", False)),
        )


@dataclass(slots=True)
class CpuConfig:
    count: int = 2
    model: str = "host"

    def validate(self, problems: list[str]) -> None:
        _require(1 <= self.count <= 255, problems, "cpu.count must be between 1 and 255")
        _require(_valid_cpu_model(self.model), problems, "cpu.model is invalid")

    def to_dict(self) -> dict[str, Any]:
        return {"count": self.count, "model": self.model}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CpuConfig:
        return cls(
            count=_as_int(data.get("count"), 2, "cpu.count"),
            model=str(data.get("model", "host")),
        )


@dataclass(slots=True)
class MemoryConfig:
    mb: int = 4096
    hugepages: bool = False
    prealloc: bool = False

    def validate(self, problems: list[str]) -> None:
        _require(256 <= self.mb <= 1_048_576, problems, "memory.mb must be between 256 and 1048576")

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"mb": self.mb}
        if self.hugepages:
            data["hugepages"] = True
        if self.prealloc:
            data["prealloc"] = True
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MemoryConfig:
        return cls(
            mb=_as_int(data.get("mb"), 4096, "memory.mb"),
            hugepages=bool(data.get("hugepages", False)),
            prealloc=bool(data.get("prealloc", False)),
        )


@dataclass(slots=True)
class DisplayConfig:
    gl: str = "auto"
    width: int = 1920
    height: int = 1080

    def validate(self, problems: list[str]) -> None:
        _require(self.gl in GL_MODES, problems, f"display.gl must be one of {GL_MODES}")
        _require(
            320 <= self.width <= 16384 and 200 <= self.height <= 16384,
            problems,
            "display.width/height out of range",
        )

    def to_dict(self) -> dict[str, Any]:
        return {"gl": self.gl, "width": self.width, "height": self.height}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DisplayConfig:
        return cls(
            gl=str(data.get("gl", "auto")),
            width=_as_int(data.get("width"), 1920, "display.width"),
            height=_as_int(data.get("height"), 1080, "display.height"),
        )


@dataclass(slots=True)
class AudioConfig:
    enabled: bool = True
    model: str = "hda"
    microphone: bool = False

    def validate(self, problems: list[str]) -> None:
        _require(
            self.model in AUDIO_MODELS,
            problems,
            f"audio.model must be one of {AUDIO_MODELS}",
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "model": self.model,
            "microphone": self.microphone,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AudioConfig:
        return cls(
            enabled=bool(data.get("enabled", True)),
            model=str(data.get("model", "hda")),
            microphone=bool(data.get("microphone", False)),
        )


@dataclass(slots=True)
class PowerConfig:
    shutdown_timeout_s: int = 10

    def validate(self, problems: list[str]) -> None:
        _require(
            0 <= self.shutdown_timeout_s <= 600, problems, "power.shutdown_timeout_s out of range"
        )

    def to_dict(self) -> dict[str, Any]:
        return {"shutdown_timeout_s": self.shutdown_timeout_s}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PowerConfig:
        return cls(
            shutdown_timeout_s=_as_int(
                data.get("shutdown_timeout_s"), 10, "power.shutdown_timeout_s"
            )
        )


@dataclass(slots=True)
class DiskConfig:
    id: str
    path: str
    format: str = "qcow2"
    bus: str = "virtio"
    boot_index: int = 0
    managed: bool = True
    cache: str = ""
    encrypted: bool = False

    def validate(self, problems: list[str]) -> None:
        _require(
            bool(_SAFE_ID_RE.fullmatch(self.id)),
            problems,
            f"disk.id {self.id!r} must match [A-Za-z0-9_-]{{1,32}}",
        )
        _require(bool(self.path), problems, f"disk {self.id!r}: path must not be empty")
        _require(self.format in DISK_FORMATS, problems, f"disk {self.id!r}: unsupported format")
        _require(
            not (self.encrypted and self.format != "qcow2"),
            problems,
            f"disk {self.id!r}: encryption is only supported for qcow2 disks",
        )
        _require(self.bus in DISK_BUSES, problems, f"disk {self.id!r}: unsupported bus")
        _require(
            self.cache in ("", *DISK_CACHE_MODES),
            problems,
            f"disk {self.id!r}: unsupported cache mode",
        )
        _require(self.boot_index >= 0, problems, f"disk {self.id!r}: boot_index must be >= 0")

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "path": self.path,
            "format": self.format,
            "bus": self.bus,
            "boot_index": self.boot_index,
        }
        if not self.managed:
            data["managed"] = False
        if self.cache:
            data["cache"] = self.cache
        if self.encrypted:
            data["encrypted"] = True
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DiskConfig:
        return cls(
            id=str(data.get("id", "d0")),
            path=str(data.get("path", "")),
            format=str(data.get("format", "qcow2")),
            bus=str(data.get("bus", "virtio")),
            boot_index=_as_int(data.get("boot_index"), 0, "disk.boot_index"),
            managed=bool(data.get("managed", True)),
            cache=str(data.get("cache", "")),
            encrypted=bool(data.get("encrypted", False)),
        )


@dataclass(slots=True)
class UsbDeviceConfig:
    """A host USB device passed through to the guest via `usb-host`."""

    id: str
    vendor_id: str
    product_id: str
    label: str = ""
    bus: str = ""
    address: str = ""

    def validate(self, problems: list[str]) -> None:
        _require(
            bool(_SAFE_ID_RE.fullmatch(self.id)),
            problems,
            f"usb.id {self.id!r} must match [A-Za-z0-9_-]{{1,32}}",
        )
        for key, value in (("vendor_id", self.vendor_id), ("product_id", self.product_id)):
            _require(
                bool(re.fullmatch(r"[0-9a-fA-F]{4}", value)),
                problems,
                f"usb {self.id!r}: {key} must be four hex digits",
            )
        for key, value in (("bus", self.bus), ("address", self.address)):
            _require(
                not value or value.isdigit(),
                problems,
                f"usb {self.id!r}: {key} must be numeric",
            )

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "vendor_id": self.vendor_id.lower(),
            "product_id": self.product_id.lower(),
        }
        for key in ("label", "bus", "address"):
            value = getattr(self, key)
            if value:
                data[key] = value
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> UsbDeviceConfig:
        return cls(
            id=str(data.get("id", "usb0")),
            vendor_id=str(data.get("vendor_id", "")),
            product_id=str(data.get("product_id", "")),
            label=str(data.get("label", "")),
            bus=str(data.get("bus", "")),
            address=str(data.get("address", "")),
        )


@dataclass(slots=True)
class MediaConfig:
    id: str
    type: str = "cdrom"
    path: str = ""
    attached: bool = True

    def validate(self, problems: list[str]) -> None:
        _require(
            bool(_SAFE_ID_RE.fullmatch(self.id)),
            problems,
            f"media.id {self.id!r} must match [A-Za-z0-9_-]{{1,32}}",
        )
        _require(self.type in MEDIA_TYPES, problems, f"media {self.id!r}: unsupported type")
        if self.attached:
            _require(bool(self.path), problems, f"media {self.id!r}: attached media needs a path")

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "type": self.type, "path": self.path, "attached": self.attached}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MediaConfig:
        return cls(
            id=str(data.get("id", "cd0")),
            type=str(data.get("type", "cdrom")),
            path=str(data.get("path", "")),
            attached=bool(data.get("attached", True)),
        )


@dataclass(slots=True)
class HostFwd:
    proto: str = "tcp"
    host_port: int = 2222
    guest_port: int = 22

    def validate(self, problems: list[str]) -> None:
        _require(self.proto in ("tcp", "udp"), problems, "hostfwd.proto must be tcp or udp")
        _require(1 <= self.host_port <= 65535, problems, "hostfwd.host_port must be 1-65535")
        _require(1 <= self.guest_port <= 65535, problems, "hostfwd.guest_port must be 1-65535")

    def to_qemu(self) -> str:
        return f"{self.proto}:127.0.0.1:{self.host_port}-:{self.guest_port}"

    def to_dict(self) -> dict[str, Any]:
        return {"proto": self.proto, "host_port": self.host_port, "guest_port": self.guest_port}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> HostFwd:
        return cls(
            proto=str(data.get("proto", "tcp")),
            host_port=_as_int(data.get("host_port"), 2222, "hostfwd.host_port"),
            guest_port=_as_int(data.get("guest_port"), 22, "hostfwd.guest_port"),
        )


@dataclass(slots=True)
class NicConfig:
    id: str
    mode: str = "user"
    model: str = "virtio-net-pci"
    mac: str = ""
    bridge: str = ""
    hostfwd: list[HostFwd] = field(default_factory=list)

    def validate(self, problems: list[str]) -> None:
        _require(
            bool(_SAFE_ID_RE.fullmatch(self.id)),
            problems,
            f"nic.id {self.id!r} must match [A-Za-z0-9_-]{{1,32}}",
        )
        _require(
            self.mode in NIC_MODES, problems, f"nic {self.id!r}: mode must be one of {NIC_MODES}"
        )
        _require(
            self.model in NIC_MODELS,
            problems,
            f"nic {self.id!r}: model must be one of {NIC_MODELS}",
        )
        _require(
            not self.mac or bool(_MAC_RE.match(self.mac)),
            problems,
            f"nic {self.id!r}: mac must look like 52:54:00:ab:cd:ef",
        )
        if self.mode == "bridge":
            _require(
                bool(self.bridge.strip()),
                problems,
                f"nic {self.id!r}: bridge mode needs a bridge interface",
            )
            _require(
                bool(_BRIDGE_RE.fullmatch(self.bridge)),
                problems,
                f"nic {self.id!r}: invalid bridge interface name",
            )
        if self.mode == "user":
            seen: set[tuple[str, int]] = set()
            for rule in self.hostfwd:
                rule.validate(problems)
                key = (rule.proto, rule.host_port)
                if key in seen:
                    problems.append(
                        f"nic {self.id!r}: duplicate host port {rule.host_port}/{rule.proto}"
                    )
                seen.add(key)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "mode": self.mode,
            "model": self.model,
            "mac": self.mac,
        }
        if self.bridge:
            data["bridge"] = self.bridge
        if self.hostfwd:
            data["hostfwd"] = [rule.to_dict() for rule in self.hostfwd]
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> NicConfig:
        return cls(
            id=str(data.get("id", "n0")),
            mode=str(data.get("mode", "user")),
            model=str(data.get("model", "virtio-net-pci")),
            mac=str(data.get("mac", "")),
            bridge=str(data.get("bridge", "")),
            hostfwd=[
                HostFwd.from_dict(item) for item in _as_list(data.get("hostfwd"), "nic.hostfwd")
            ],
        )


@dataclass(slots=True)
class SharedDirConfig:
    id: str
    path: str
    tag: str
    read_only: bool = False
    enabled: bool = True

    def validate(self, problems: list[str]) -> None:
        _require(
            bool(_SAFE_ID_RE.fullmatch(self.id)),
            problems,
            f"share.id {self.id!r} must match [A-Za-z0-9_-]{{1,32}}",
        )
        _require(bool(self.path.strip()), problems, f"share {self.id!r}: path must not be empty")
        _require(bool(self.tag), problems, f"share {self.id!r}: tag must not be empty")
        if self.tag:
            _require(
                bool(_SHARE_TAG_RE.match(self.tag)),
                problems,
                f"share {self.id!r}: tag {self.tag!r} must start with an ASCII letter or "
                "digit and contain only ASCII letters, digits, '.', '_' or '-'",
            )
            _require(
                len(self.tag.encode("utf-8")) <= SHARE_TAG_MAX_BYTES,
                problems,
                f"share {self.id!r}: tag must be at most {SHARE_TAG_MAX_BYTES} bytes",
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "path": self.path,
            "tag": self.tag,
            "read_only": self.read_only,
            "enabled": self.enabled,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SharedDirConfig:
        return cls(
            id=str(data.get("id", "s0")),
            path=str(data.get("path", "")),
            tag=str(data.get("tag", "")),
            read_only=bool(data.get("read_only", False)),
            enabled=bool(data.get("enabled", True)),
        )


@dataclass(slots=True)
class ExtraConfig:
    rng: bool = True
    balloon: bool = False

    def validate(self, problems: list[str]) -> None:
        return None

    def to_dict(self) -> dict[str, Any]:
        return {"rng": self.rng, "balloon": self.balloon}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ExtraConfig:
        return cls(rng=bool(data.get("rng", True)), balloon=bool(data.get("balloon", False)))


@dataclass(slots=True)
class VmConfig:
    """One virtual machine, as stored in `vm.toml`."""

    id: str
    name: str
    schema_version: int = SCHEMA_VERSION
    os_hint: str = "generic"
    os_version: str = ""
    color_tag: str = ""
    notes: str = ""
    created: str = field(default_factory=utc_now)
    modified: str = field(default_factory=utc_now)
    system: SystemConfig = field(default_factory=SystemConfig)
    cpu: CpuConfig = field(default_factory=CpuConfig)
    memory: MemoryConfig = field(default_factory=MemoryConfig)
    display: DisplayConfig = field(default_factory=DisplayConfig)
    audio: AudioConfig = field(default_factory=AudioConfig)
    power: PowerConfig = field(default_factory=PowerConfig)
    disks: list[DiskConfig] = field(default_factory=list)
    media: list[MediaConfig] = field(default_factory=list)
    nics: list[NicConfig] = field(default_factory=list)
    usb_devices: list[UsbDeviceConfig] = field(default_factory=list)
    shares: list[SharedDirConfig] = field(default_factory=list)
    extras: ExtraConfig = field(default_factory=ExtraConfig)

    # -- construction ---------------------------------------------------

    @classmethod
    def new(cls, name: str, *, os_hint: str = "generic", arch: str = "x86_64") -> VmConfig:
        if arch not in MACHINES:
            raise ValidationError([f"system.arch must be one of {ARCHES}"])
        return cls(
            id=new_uuid(),
            name=name,
            os_hint=os_hint,
            system=SystemConfig(arch=arch, machine=MACHINES[arch]),
        )

    # -- validation -----------------------------------------------------

    def validate(self) -> None:
        problems: list[str] = []
        if self.schema_version != SCHEMA_VERSION:
            problems.append(
                f"schema_version {self.schema_version} is not supported (expected {SCHEMA_VERSION})"
            )
        try:
            uuid.UUID(self.id)
        except ValueError:
            problems.append(f"id {self.id!r} is not a valid UUID")
        _require(bool(self.name.strip()), problems, "name must not be empty")
        _require(len(self.name) <= 120, problems, "name must be at most 120 characters")
        _require(
            self.color_tag in COLOR_TAGS,
            problems,
            f"color_tag must be one of {COLOR_TAGS}",
        )
        self.system.validate(problems)
        self.cpu.validate(problems)
        self.memory.validate(problems)
        self.display.validate(problems)
        self.audio.validate(problems)
        self.power.validate(problems)
        _require(bool(self.disks), problems, "at least one disk is required")
        disk_ids = [disk.id for disk in self.disks]
        _require(len(set(disk_ids)) == len(disk_ids), problems, "disk ids must be unique")
        boot_indices = [disk.boot_index for disk in self.disks if disk.boot_index > 0]
        _require(
            len(set(boot_indices)) == len(boot_indices),
            problems,
            "disk boot_index values must be unique",
        )
        for disk in self.disks:
            disk.validate(problems)
        media_ids = [item.id for item in self.media]
        _require(len(set(media_ids)) == len(media_ids), problems, "media ids must be unique")
        for item in self.media:
            item.validate(problems)
        nic_ids = [nic.id for nic in self.nics]
        _require(len(set(nic_ids)) == len(nic_ids), problems, "nic ids must be unique")
        cross_nic_ports: dict[tuple[str, int], str] = {}
        for nic in self.nics:
            nic.validate(problems)
            if nic.mode == "user":
                for rule in nic.hostfwd:
                    key = (rule.proto, rule.host_port)
                    owner = cross_nic_ports.get(key)
                    if owner is not None and owner != nic.id:
                        problems.append(
                            f"host port {rule.host_port}/{rule.proto} is used by both "
                            f"{owner} and {nic.id}"
                        )
                    else:
                        cross_nic_ports[key] = nic.id
        usb_ids = [device.id for device in self.usb_devices]
        _require(len(set(usb_ids)) == len(usb_ids), problems, "usb device ids must be unique")
        for device in self.usb_devices:
            device.validate(problems)
        share_ids = [share.id for share in self.shares]
        _require(len(set(share_ids)) == len(share_ids), problems, "share ids must be unique")
        share_tags = [share.tag for share in self.shares if share.tag]
        _require(len(set(share_tags)) == len(share_tags), problems, "share tags must be unique")
        for share in self.shares:
            share.validate(problems)
        self.extras.validate(problems)
        if problems:
            raise ValidationError(problems)

    # -- serialization --------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "schema_version": self.schema_version,
            "id": self.id,
            "name": self.name,
            "os_hint": self.os_hint,
            "notes": self.notes,
            "created": self.created,
            "modified": self.modified,
            "system": self.system.to_dict(),
            "cpu": self.cpu.to_dict(),
            "memory": self.memory.to_dict(),
            "display": self.display.to_dict(),
            "audio": self.audio.to_dict(),
            "power": self.power.to_dict(),
            "disks": [disk.to_dict() for disk in self.disks],
            "media": [item.to_dict() for item in self.media],
            "nics": [nic.to_dict() for nic in self.nics],
            "extras": self.extras.to_dict(),
        }
        if self.color_tag:
            data["color_tag"] = self.color_tag
        if self.os_version:
            data["os_version"] = self.os_version
        if self.usb_devices:
            data["usb_devices"] = [device.to_dict() for device in self.usb_devices]
        if self.shares:
            data["shares"] = [share.to_dict() for share in self.shares]
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> VmConfig:
        if not isinstance(data, dict):
            raise ValidationError(["VM config must be a TOML table"])
        vm = cls(
            id=str(data.get("id", "")),
            name=str(data.get("name", "")),
            schema_version=_as_int(data.get("schema_version"), SCHEMA_VERSION, "schema_version"),
            os_hint=str(data.get("os_hint", "generic")),
            os_version=str(data.get("os_version", "")),
            color_tag=str(data.get("color_tag", "")),
            notes=str(data.get("notes", "")),
            created=str(data.get("created", "")),
            modified=str(data.get("modified", "")),
            system=SystemConfig.from_dict(_as_dict(data.get("system"), "system")),
            cpu=CpuConfig.from_dict(_as_dict(data.get("cpu"), "cpu")),
            memory=MemoryConfig.from_dict(_as_dict(data.get("memory"), "memory")),
            display=DisplayConfig.from_dict(_as_dict(data.get("display"), "display")),
            audio=AudioConfig.from_dict(_as_dict(data.get("audio"), "audio")),
            power=PowerConfig.from_dict(_as_dict(data.get("power"), "power")),
            disks=[DiskConfig.from_dict(item) for item in _as_list(data.get("disks"), "disks")],
            media=[MediaConfig.from_dict(item) for item in _as_list(data.get("media"), "media")],
            nics=[NicConfig.from_dict(item) for item in _as_list(data.get("nics"), "nics")],
            usb_devices=[
                UsbDeviceConfig.from_dict(item)
                for item in _as_list(data.get("usb_devices"), "usb_devices")
            ],
            shares=[
                SharedDirConfig.from_dict(item) for item in _as_list(data.get("shares"), "shares")
            ],
            extras=ExtraConfig.from_dict(_as_dict(data.get("extras"), "extras")),
        )
        if not vm.created:
            vm.created = utc_now()
        if not vm.modified:
            vm.modified = vm.created
        return vm

    def touch(self) -> None:
        self.modified = utc_now()
