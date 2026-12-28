"""VM presets used by the wizard and the CLI."""

from __future__ import annotations

from dataclasses import dataclass

from runciter.core.models import (
    MACHINES,
    DiskConfig,
    HostFwd,
    MediaConfig,
    NicConfig,
    VmConfig,
    new_mac,
)


@dataclass(frozen=True, slots=True)
class Preset:
    id: str
    label: str
    description: str
    os_hint: str
    firmware: str
    secure_boot: bool
    tpm: bool
    cpus: int
    memory_mb: int
    disk_gb: int
    disk_bus: str = "virtio"
    nic_model: str = "virtio-net-pci"
    display_gl: str = "auto"
    experimental: bool = False


PRESETS: dict[str, Preset] = {
    "linux": Preset(
        id="linux",
        label="Linux",
        description="UEFI, virtio devices, 4 GB RAM, 2 vCPU, 32 GB disk.",
        os_hint="linux",
        firmware="uefi",
        secure_boot=False,
        tpm=False,
        cpus=2,
        memory_mb=4096,
        disk_gb=32,
    ),
    "freebsd": Preset(
        id="freebsd",
        label="FreeBSD",
        description="UEFI, virtio disk & NIC, 2D display, 4 GB RAM, 2 vCPU, 32 GB disk.",
        os_hint="freebsd",
        firmware="uefi",
        secure_boot=False,
        tpm=False,
        cpus=2,
        memory_mb=4096,
        disk_gb=32,
        display_gl="off",
    ),
    "windows11": Preset(
        id="windows11",
        label="Windows 11",
        description=(
            "Experimental: UEFI + Secure Boot + vTPM (swtpm), NVMe disk, e1000e NIC, "
            "8 GB RAM, 4 vCPU, 64 GB disk."
        ),
        os_hint="windows",
        firmware="uefi",
        secure_boot=True,
        tpm=True,
        cpus=4,
        memory_mb=8192,
        disk_gb=64,
        disk_bus="nvme",
        nic_model="e1000e",
        experimental=True,
    ),
    "generic": Preset(
        id="generic",
        label="Other / generic ISO",
        description="UEFI, 2 GB RAM, 2 vCPU, 16 GB disk.",
        os_hint="generic",
        firmware="uefi",
        secure_boot=False,
        tpm=False,
        cpus=2,
        memory_mb=2048,
        disk_gb=16,
    ),
}

DEFAULT_PRESET = "linux"


def get_preset(preset_id: str) -> Preset:
    try:
        return PRESETS[preset_id]
    except KeyError:
        raise KeyError(
            f"unknown preset {preset_id!r}; choose from {', '.join(sorted(PRESETS))}"
        ) from None


def build_vm(
    name: str,
    *,
    preset_id: str = DEFAULT_PRESET,
    arch: str = "x86_64",
    iso_path: str | None = None,
    cpus: int | None = None,
    memory_mb: int | None = None,
    disk_size_gb: int | None = None,
) -> VmConfig:
    """Create a fresh VmConfig from a preset.

    The disk entry points at `disks/disk0.qcow2` relative to the VM directory;
    the caller creates the actual qcow2 with `disk_size_gb` (defaults to the
    preset size) via `runciter.core.storage.create_disk`.
    """
    preset = get_preset(preset_id)
    vm = VmConfig.new(name, os_hint=preset.os_hint, arch=arch)
    vm.system.machine = MACHINES[arch]
    vm.system.firmware = preset.firmware
    vm.system.secure_boot = preset.secure_boot
    vm.system.tpm = preset.tpm
    vm.cpu.count = preset.cpus if cpus is None else cpus
    vm.memory.mb = preset.memory_mb if memory_mb is None else memory_mb
    vm.display.gl = preset.display_gl
    vm.disks = [DiskConfig(id="d0", path="disks/disk0.qcow2", bus=preset.disk_bus, boot_index=1)]
    if iso_path:
        vm.media = [MediaConfig(id="cd0", type="cdrom", path=iso_path, attached=True)]
    vm.nics = [
        NicConfig(
            id="n0",
            mode="user",
            model=preset.nic_model,
            mac=new_mac(),
            hostfwd=[HostFwd(host_port=2222, guest_port=22)],
        )
    ]
    return vm


def disk_size_for(preset_id: str, override: int | None = None) -> int:
    return get_preset(preset_id).disk_gb if override is None else override
