"""Pure `VmConfig -> QEMU argv` translation.

No process management here: golden-testable, and every path is explicit so the
same code works from the Flatpak or a development tree.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from runciter.core import host, unattend, virtio
from runciter.core.models import VmConfig

_DISPLAY_DEVICE = {
    "x86_64": ("virtio-vga-gl", "virtio-vga"),
    "aarch64": ("virtio-gpu-gl-pci", "virtio-gpu-pci"),
}

_WINDOWS_HYPERV_FLAGS = (
    "hv_relaxed,hv_vapic,hv_spinlocks=0x1fff,hv_vpindex,hv_runtime,"
    "hv_synic,hv_stimer,hv_reset,hv_time,hv_frequencies,"
    "hv_reenlightenment,hv_tlbflush,hv_ipi"
)


@dataclass(frozen=True, slots=True)
class RuntimePaths:
    """Per-VM paths used by the QEMU command line."""

    vm_dir: Path
    runtime_dir: Path
    log_path: Path
    nvram_path: Path
    disk_paths: tuple[Path, ...] = ()
    media_paths: tuple[Path, ...] = ()
    tpm_socket: Path | None = None
    qga_socket: Path | None = None
    share_sockets: tuple[tuple[str, str, Path], ...] = ()


@dataclass(frozen=True, slots=True)
class LaunchOptions:
    qemu_binary: str = "qemu-system-x86_64"
    qemu_data_dir: Path | None = None
    accel: str = "kvm"  # "kvm" | "tcg"
    display: str = "dbus"  # "dbus" | "gtk" | "sdl" | "none"
    gl: bool = False
    gl_render_node: str | None = None  # GPU QEMU's GL context should use
    audio_backend: str = "none"  # "pipewire" | "pa" | "none"
    audio_server: str | None = None
    disk_aio: str = "threads"  # "threads" | "io_uring" | "native"
    disk_cache: str = "writeback"  # "writeback" | "none" | "writethrough"
    firmware: host.Firmware | None = None
    hugepages_available: bool | None = None
    serial: str = "socket"  # "socket" | "stdio"
    incoming: str | None = None  # e.g. "defer" to restore a migration stream
    extra_args: tuple[str, ...] = field(default_factory=tuple)


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_.-]+", "-", name.strip()).strip("-").lower()
    return slug or "vm"


def _escape_option(value: str | Path) -> str:
    """Escape a value for QEMU's comma-separated option syntax (`,,` is a comma)."""
    return str(value).replace(",", ",,")


def effective_gl(vm: VmConfig, gl_supported: bool) -> bool:
    """Resolve display.gl auto/on/off against host capability."""
    if vm.display.gl == "on":
        return True
    if vm.display.gl == "off":
        return False
    return gl_supported


def accel_for(requested: str | None = None, guest_arch: str | None = None) -> str:
    """KVM for native guests when usable, TCG otherwise.

    Cross-architecture guests (aarch64 on x86_64 or vice versa) can only run
    under TCG, so KVM is never requested for them unless explicitly forced.
    """
    if requested in ("kvm", "tcg"):
        return requested
    if guest_arch is not None and not host.is_native_arch(guest_arch):
        return "tcg"
    return "kvm" if host.kvm_available() else "tcg"


def build_argv(vm: VmConfig, paths: RuntimePaths, options: LaunchOptions) -> list[str]:
    """Translate a VM config into a full QEMU argument list (without argv[0] env)."""
    arch = vm.system.arch
    argv: list[str] = [options.qemu_binary]
    if options.qemu_data_dir is not None:
        argv += ["-L", str(options.qemu_data_dir)]

    # Identity and machine
    has_shares = bool(paths.share_sockets)
    # Hugepages must be reserved on the host; fall back to preallocation when
    # the request cannot be satisfied so the VM still starts.
    if options.hugepages_available is not None:
        hugepages = vm.memory.hugepages and options.hugepages_available
    else:
        hugepages = vm.memory.hugepages and host.hugepages_free_mb() >= vm.memory.mb
    prealloc = vm.memory.prealloc or (vm.memory.hugepages and not hugepages)
    needs_mem_backend = has_shares or hugepages or prealloc
    firmware = options.firmware
    use_smm = (
        arch == "x86_64"
        and vm.system.machine == "q35"
        and vm.system.firmware == "uefi"
        and (vm.system.secure_boot or (firmware is not None and firmware.secure_boot))
    )
    argv += ["-name", f"guest={_escape_option(vm.name)},process={slugify(vm.name)}"]
    machine_arg = f"{vm.system.machine},accel={options.accel}"
    if arch == "aarch64" and vm.system.machine == "virt":
        machine_arg += ",gic-version=max"
    if use_smm:
        machine_arg += ",smm=on"
    if needs_mem_backend:
        machine_arg += ",memory-backend=mem"
    argv += ["-machine", machine_arg]
    if use_smm:
        argv += ["-global", "driver=cfi.pflash01,property=secure,value=on"]
    if options.accel == "kvm":
        cpu_arg = vm.cpu.model or "host"
        if arch == "x86_64" and vm.os_hint == "windows" and "hv_" not in cpu_arg:
            cpu_arg = f"{cpu_arg},{_WINDOWS_HYPERV_FLAGS}"
        argv += ["-cpu", cpu_arg]
    else:
        argv += ["-cpu", "max"]
    argv += ["-smp", f"{vm.cpu.count},sockets=1,cores={vm.cpu.count},threads=1"]
    argv += ["-m", str(vm.memory.mb)]
    if vm.os_hint == "windows":
        argv += ["-rtc", "base=localtime,driftfix=slew"]
    if needs_mem_backend:
        backend = f"memory-backend-memfd,id=mem,size={vm.memory.mb}M"
        if has_shares:
            backend += ",share=on"
        if hugepages:
            backend += ",hugetlb=on,hugetlbsize=2M"
        elif prealloc:
            backend += ",prealloc=on"
        argv += ["-object", backend]

    # Firmware
    if vm.system.firmware == "uefi" and firmware is not None:
        argv += [
            "-drive",
            f"if=pflash,format=raw,readonly=on,file={_escape_option(firmware.code)}",
        ]
        if firmware.vars_template is not None:
            argv += ["-drive", f"if=pflash,format=raw,file={_escape_option(paths.nvram_path)}"]

    # Disks
    has_virtio_disk = any(disk.bus == "virtio" for disk in vm.disks)
    if has_virtio_disk:
        argv += ["-object", "iothread,id=io0"]
    has_scsi_disk_bus = False

    def _ensure_scsi_disk_bus() -> None:
        nonlocal has_scsi_disk_bus
        if not has_scsi_disk_bus:
            argv.extend(["-device", "virtio-scsi-pci,id=scsi-disk"])
            has_scsi_disk_bus = True

    ide_bus = 0
    for index, disk in enumerate(vm.disks):
        drive_id = f"d{index}"
        path = paths.disk_paths[index] if index < len(paths.disk_paths) else disk.path
        cache = disk.cache or options.disk_cache
        if options.disk_aio == "native" and cache not in ("none", "directsync"):
            cache = "none"
        encrypt = ""
        if disk.encrypted:
            secret_id = f"luks-{drive_id}"
            key_path = paths.vm_dir / "keys" / f"{disk.id}.key"
            argv += [
                "-object",
                f"secret,id={secret_id},file={_escape_option(key_path)},format=raw",
            ]
            encrypt = f",encrypt.format=luks,encrypt.key-secret={secret_id}"
        argv += [
            "-drive",
            f"if=none,id={drive_id},format={disk.format},"
            f"cache={cache},aio={options.disk_aio},"
            f"discard=unmap,file={_escape_option(path)}{encrypt}",
        ]
        boot = f",bootindex={disk.boot_index}" if disk.boot_index > 0 else ""
        if disk.bus == "virtio":
            queues = f",num-queues={min(vm.cpu.count, 4)}" if vm.cpu.count > 1 else ""
            argv += ["-device", f"virtio-blk-pci,drive={drive_id}{boot},iothread=io0{queues}"]
        elif disk.bus == "nvme":
            argv += ["-device", f"nvme,drive={drive_id},serial=runciter{drive_id}{boot}"]
        elif disk.bus == "sata":
            if vm.system.machine == "virt" or (vm.system.machine == "q35" and ide_bus >= 6):
                # aarch64 'virt' has no IDE controller and q35 AHCI has 6 ports;
                # fall back to virtio-scsi so additional SATA disks still work.
                _ensure_scsi_disk_bus()
                argv += ["-device", f"scsi-hd,drive={drive_id}{boot},bus=scsi-disk.0"]
            else:
                bus_arg = f",bus=ide.{ide_bus}" if vm.system.machine == "q35" else ""
                ide_bus += 1
                argv += ["-device", f"ide-hd,drive={drive_id}{bus_arg}{boot}"]

    # Removable media
    has_virtio_cdrom = False
    has_unattend_cdrom = False
    has_scsi_cd_bus = False
    has_fdc = False
    use_scsi_cd = vm.system.machine == "virt"

    def _ensure_scsi_cd_bus() -> None:
        nonlocal has_scsi_cd_bus
        if not has_scsi_cd_bus:
            argv.extend(["-device", "virtio-scsi-pci,id=scsi-cd"])
            has_scsi_cd_bus = True

    for index, media in enumerate(vm.media):
        if not media.attached:
            continue
        media_id = f"cd{index}"
        path = paths.media_paths[index] if index < len(paths.media_paths) else media.path
        if media.type == "cdrom":
            argv += [
                "-drive",
                f"if=none,id={media_id},media=cdrom,readonly=on,file={_escape_option(path)}",
            ]
            if virtio.is_virtio_media(media) and not has_virtio_cdrom:
                dev_id = virtio.VIRTIO_DEVICE_ID
                has_virtio_cdrom = True
            elif unattend.is_unattend_media(media) and not has_unattend_cdrom:
                dev_id = unattend.UNATTEND_DEVICE_ID
                has_unattend_cdrom = True
            else:
                dev_id = f"cdrom-{index}"
            if use_scsi_cd or (vm.system.machine == "q35" and ide_bus >= 6):
                _ensure_scsi_cd_bus()
                argv += ["-device", f"scsi-cd,drive={media_id},bus=scsi-cd.0,id={dev_id}"]
            else:
                bus_arg = f",bus=ide.{ide_bus}" if vm.system.machine == "q35" else ""
                ide_bus += 1
                argv += ["-device", f"ide-cd,drive={media_id}{bus_arg},id={dev_id}"]
        elif vm.system.machine != "virt":
            if vm.system.machine == "q35" and not has_fdc:
                argv += ["-device", "isa-fdc"]
                has_fdc = True
            argv += [
                "-drive",
                f"if=none,id={media_id},format=raw,media=disk,file={_escape_option(path)}",
            ]
            argv += ["-device", f"floppy,drive={media_id}"]

    # Always expose one empty hot-swappable CD-ROM slot for live guest-driver
    # insertion (e.g. virtio-win.iso) if not already occupied.
    if not has_virtio_cdrom:
        if use_scsi_cd or (vm.system.machine == "q35" and ide_bus >= 6):
            _ensure_scsi_cd_bus()
            argv += ["-device", f"scsi-cd,bus=scsi-cd.0,id={virtio.VIRTIO_DEVICE_ID}"]
        else:
            bus_arg = f",bus=ide.{ide_bus}" if vm.system.machine == "q35" else ""
            ide_bus += 1
            argv += ["-device", f"ide-cd{bus_arg},id={virtio.VIRTIO_DEVICE_ID}"]

    # Display
    gl_device, cpu_device = _DISPLAY_DEVICE.get(arch, _DISPLAY_DEVICE["x86_64"])
    device = gl_device if options.gl else cpu_device
    blob = ",blob=on" if options.gl else ""
    argv += [
        "-device",
        f"{device},xres={vm.display.width},yres={vm.display.height}{blob}",
    ]
    if options.display in ("dbus", "gtk", "sdl"):
        display_arg = f"{options.display},gl=on" if options.gl else options.display
        if options.gl and options.gl_render_node and options.display == "dbus":
            # Pin QEMU's virgl context to the GPU GTK scans the frames out on;
            # a cross-GPU DMA-BUF import shows up as a garbled console.
            display_arg += f",rendernode={_escape_option(options.gl_render_node)}"
        argv += ["-display", display_arg]
    else:
        argv += ["-display", "none"]

    # Audio
    if vm.audio.enabled:
        audiodev = f"{options.audio_backend},id=snd0"
        if options.audio_backend == "pa" and options.audio_server:
            audiodev += f",server={_escape_option(options.audio_server)}"
        argv += ["-audiodev", audiodev]
        if vm.audio.model == "virtio":
            argv += ["-device", "virtio-sound-pci,audiodev=snd0"]
        else:
            codec = "hda-duplex" if vm.audio.microphone else "hda-output"
            argv += ["-device", "ich9-intel-hda", "-device", f"{codec},audiodev=snd0"]

    # Network
    if vm.nics:
        for index, nic in enumerate(vm.nics):
            netdev_id = f"n{index}"
            if nic.mode == "user":
                hostfwd = "".join(f",hostfwd={rule.to_qemu()}" for rule in nic.hostfwd)
                argv += ["-netdev", f"user,id={netdev_id}{hostfwd}"]
            elif nic.mode == "bridge" and nic.bridge:
                # QEMU runs its setuid bridge helper to create the TAP device.
                argv += ["-netdev", f"bridge,id={netdev_id},br={_escape_option(nic.bridge)}"]
            else:  # mode none: no backend
                continue
            mac = f",mac={nic.mac}" if nic.mac else ""
            argv += ["-device", f"{nic.model},netdev={netdev_id}{mac}"]
    else:
        argv += ["-nic", "none"]

    # Input and entropy
    argv += ["-device", "qemu-xhci", "-device", "usb-tablet"]
    for usb_device in vm.usb_devices:
        usb_arg = (
            f"usb-host,id=usb-{usb_device.id},"
            f"vendorid=0x{usb_device.vendor_id},productid=0x{usb_device.product_id}"
        )
        if usb_device.bus and usb_device.address:
            usb_arg += f",hostbus={usb_device.bus},hostaddr={usb_device.address}"
        argv += ["-device", usb_arg]
    if vm.extras.rng:
        argv += [
            "-object",
            "rng-random,filename=/dev/urandom,id=rng0",
            "-device",
            "virtio-rng-pci,rng=rng0",
        ]
    if vm.extras.balloon:
        argv += ["-device", "virtio-balloon-pci"]

    # TPM (swtpm on the other end of the chardev)
    if vm.system.tpm:
        tpm_socket = paths.tpm_socket or (paths.runtime_dir / "swtpm.sock")
        argv += [
            "-chardev",
            f"socket,id=chrtpm,path={_escape_option(tpm_socket)}",
            "-tpmdev",
            "emulator,id=tpm0,chardev=chrtpm",
        ]
        tpm_device = "tpm-crb" if arch == "x86_64" else "tpm-tis-device"
        argv += ["-device", f"{tpm_device},tpmdev=tpm0"]

    # Shared directories (virtiofsd on the other end of each chardev)
    for share_id, tag, sock_path in paths.share_sockets:
        chardev_id = f"charvfs-{share_id}"
        argv += [
            "-chardev",
            f"socket,id={chardev_id},path={_escape_option(sock_path)}",
            "-device",
            f"vhost-user-fs-pci,chardev={chardev_id},tag={_escape_option(tag)}",
        ]

    # Control and I/O channels
    if paths.qga_socket is not None:
        # QEMU guest agent: lets us read the guest IP, trim disks and request a
        # clean guest-initiated shutdown. Harmless when the guest has no agent.
        argv += [
            "-device",
            "virtio-serial-pci",
            "-chardev",
            f"socket,id=qga0,path={_escape_option(paths.qga_socket)},server=on,wait=off",
            "-device",
            "virtserialport,chardev=qga0,name=org.qemu.guest_agent.0",
        ]
    argv += [
        "-chardev",
        f"socket,id=qmp,path={_escape_option(paths.runtime_dir / 'qmp.sock')},server=on,wait=off",
        "-mon",
        "chardev=qmp,mode=control",
    ]
    if options.serial == "stdio":
        argv += ["-serial", "stdio"]
    else:
        serial_sock = _escape_option(paths.runtime_dir / "serial.sock")
        argv += [
            "-chardev",
            f"socket,id=serial0,path={serial_sock},server=on,wait=off",
            "-serial",
            "chardev:serial0",
        ]
    argv += [
        "-pidfile",
        str(paths.runtime_dir / "qemu.pid"),
        "-D",
        str(paths.log_path),
    ]

    if options.incoming:
        argv += ["-incoming", options.incoming]

    argv += list(options.extra_args)
    return argv
