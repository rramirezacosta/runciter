from pathlib import Path

from runciter.core import presets
from runciter.core.host import Firmware
from runciter.core.qemu_args import (
    LaunchOptions,
    RuntimePaths,
    accel_for,
    build_argv,
    effective_gl,
    slugify,
)


def make_vm(**kwargs):
    return presets.build_vm("Fedora Workstation", preset_id="linux", **kwargs)


def make_paths(tmp_path: Path) -> RuntimePaths:
    return RuntimePaths(
        vm_dir=tmp_path,
        runtime_dir=tmp_path / "run",
        log_path=tmp_path / "logs" / "qemu.log",
        nvram_path=tmp_path / "nvram.fd",
        disk_paths=(tmp_path / "disks" / "disk0.qcow2",),
        media_paths=(Path("/isos/linux.iso"),),
    )


def argv_text(argv: list[str]) -> str:
    return " ".join(argv)


def test_slugify() -> None:
    assert slugify("Fedora Workstation 43!") == "fedora-workstation-43"
    assert slugify("  ") == "vm"


def test_effective_gl() -> None:
    vm = make_vm()
    vm.display.gl = "auto"
    assert effective_gl(vm, True) is True
    assert effective_gl(vm, False) is False
    vm.display.gl = "on"
    assert effective_gl(vm, False) is True
    vm.display.gl = "off"
    assert effective_gl(vm, True) is False


def test_basic_x86_64_uefi_argv(tmp_path: Path) -> None:
    vm = make_vm(iso_path="/isos/linux.iso")
    firmware = Firmware(code=Path("/fw/OVMF_CODE.fd"), vars_template=Path("/fw/OVMF_VARS.fd"))
    options = LaunchOptions(
        qemu_binary="/usr/bin/qemu-system-x86_64",
        accel="kvm",
        display="dbus",
        gl=True,
        firmware=firmware,
    )
    argv = build_argv(vm, make_paths(tmp_path), options)
    text = argv_text(argv)
    assert argv[0] == "/usr/bin/qemu-system-x86_64"
    assert "-machine q35,accel=kvm" in text
    assert "-cpu host" in text
    assert "-smp 2" in text
    assert "-m 4096" in text
    assert "if=pflash,format=raw,readonly=on,file=/fw/OVMF_CODE.fd" in text
    assert f"if=pflash,format=raw,file={tmp_path / 'nvram.fd'}" in text
    assert "virtio-blk-pci,drive=d0,bootindex=1" in text
    assert "ide-cd,drive=cd0" in text
    assert "virtio-vga-gl,xres=1920,yres=1080" in text
    assert "-display dbus,gl=on" in text
    assert "hostfwd=tcp:127.0.0.1:2222-:22" in text
    assert "virtio-net-pci,netdev=n0,mac=" in text
    assert "usb-tablet" in text
    assert "virtio-rng-pci,rng=rng0" in text
    assert "chardev=socket,id=qmp" in text or "socket,id=qmp,path=" in text
    assert "mode=control" in text
    assert str(tmp_path / "run" / "qmp.sock") in text
    assert str(tmp_path / "run" / "qemu.pid") in text
    assert str(tmp_path / "logs" / "qemu.log") in text


def test_cpu_scanout_and_headless(tmp_path: Path) -> None:
    vm = make_vm()
    vm.display.gl = "off"
    options = LaunchOptions(accel="tcg", display="none", gl=False)
    argv = build_argv(vm, make_paths(tmp_path), options)
    text = argv_text(argv)
    assert "virtio-vga,xres=1920,yres=1080" in text
    assert "-display none" in text
    assert "-cpu max" in text
    assert "-machine q35,accel=tcg" in text


def test_gl_false_drops_gl_device(tmp_path: Path) -> None:
    vm = make_vm()
    options = LaunchOptions(display="dbus", gl=False)
    argv = build_argv(vm, make_paths(tmp_path), options)
    text = argv_text(argv)
    assert "-display dbus" in text and "dbus,gl=on" not in text
    assert "virtio-vga-gl" not in text


def test_no_nics_adds_nic_none(tmp_path: Path) -> None:
    vm = make_vm()
    vm.nics = []
    argv = build_argv(vm, make_paths(tmp_path), LaunchOptions())
    assert "-nic none" in argv_text(argv)


def test_aarch64_uses_virt_machine_and_gpu(tmp_path: Path) -> None:
    vm = presets.build_vm("Arm", preset_id="linux", arch="aarch64")
    argv = build_argv(vm, make_paths(tmp_path), LaunchOptions(gl=True))
    text = argv_text(argv)
    assert "-machine virt,accel=kvm,gic-version=max" in text
    assert "virtio-gpu-gl-pci" in text


def test_shared_dirs_add_memfd_and_vhost_user_fs(tmp_path: Path) -> None:
    vm = make_vm()
    sock0 = tmp_path / "run" / "vfs-s0.sock"
    sock1 = tmp_path / "run" / "vfs-s1.sock"
    paths = RuntimePaths(
        vm_dir=tmp_path,
        runtime_dir=tmp_path / "run",
        log_path=tmp_path / "logs" / "qemu.log",
        nvram_path=tmp_path / "nvram.fd",
        disk_paths=(tmp_path / "disks" / "disk0.qcow2",),
        share_sockets=(("s0", "projects", sock0), ("s1", "docs", sock1)),
    )
    argv = build_argv(vm, paths, LaunchOptions(accel="kvm", display="none", gl=False))
    text = argv_text(argv)
    assert "-machine q35,accel=kvm,memory-backend=mem" in text
    assert "-object memory-backend-memfd,id=mem,size=4096M,share=on" in text
    assert f"-chardev socket,id=charvfs-s0,path={sock0}" in text
    assert "-device vhost-user-fs-pci,chardev=charvfs-s0,tag=projects" in text
    assert f"-chardev socket,id=charvfs-s1,path={sock1}" in text
    assert "-device vhost-user-fs-pci,chardev=charvfs-s1,tag=docs" in text


def test_no_shares_omits_memfd(tmp_path: Path) -> None:
    vm = make_vm()
    argv = build_argv(vm, make_paths(tmp_path), LaunchOptions(accel="kvm", display="none"))
    text = argv_text(argv)
    assert "memory-backend-memfd" not in text
    assert "vhost-user-fs-pci" not in text


def test_tpm_device_args(tmp_path: Path) -> None:
    vm = presets.build_vm("Windows 11", preset_id="windows11")
    paths = make_paths(tmp_path)
    argv = build_argv(vm, paths, LaunchOptions(display="none"))
    text = argv_text(argv)
    assert f"-chardev socket,id=chrtpm,path={tmp_path / 'run' / 'swtpm.sock'}" in text
    assert "-tpmdev emulator,id=tpm0,chardev=chrtpm" in text
    assert "-device tpm-crb,tpmdev=tpm0" in text


def test_tpm_socket_override(tmp_path: Path) -> None:
    vm = presets.build_vm("Windows 11", preset_id="windows11")
    custom = tmp_path / "custom-tpm.sock"
    paths = RuntimePaths(
        vm_dir=tmp_path,
        runtime_dir=tmp_path / "run",
        log_path=tmp_path / "qemu.log",
        nvram_path=tmp_path / "nvram.fd",
        tpm_socket=custom,
    )
    argv = build_argv(vm, paths, LaunchOptions())
    assert f"path={custom}" in argv_text(argv)


def test_no_tpm_by_default(tmp_path: Path) -> None:
    vm = presets.build_vm("Linux", preset_id="linux")
    argv = build_argv(vm, make_paths(tmp_path), LaunchOptions())
    assert "chrtpm" not in argv_text(argv)


def test_accel_for() -> None:
    assert accel_for("kvm") == "kvm"
    assert accel_for("tcg") == "tcg"
    assert accel_for() in ("kvm", "tcg")


def test_qemu_data_dir_adds_dash_l(tmp_path: Path) -> None:
    vm = make_vm()
    data_dir = tmp_path / "share" / "qemu"
    argv = build_argv(vm, make_paths(tmp_path), LaunchOptions(qemu_data_dir=data_dir))
    assert argv[1:3] == ["-L", str(data_dir)]


def test_sata_disks_and_cdrom_use_distinct_ide_buses(tmp_path: Path) -> None:
    from runciter.core.models import DiskConfig

    vm = make_vm(iso_path="/isos/linux.iso")
    vm.disks[0].bus = "sata"
    vm.disks.append(DiskConfig(id="d1", path="disks/disk1.qcow2", bus="sata", boot_index=0))
    paths = RuntimePaths(
        vm_dir=tmp_path,
        runtime_dir=tmp_path / "run",
        log_path=tmp_path / "logs" / "qemu.log",
        nvram_path=tmp_path / "nvram.fd",
        disk_paths=(tmp_path / "disks" / "disk0.qcow2", tmp_path / "disks" / "disk1.qcow2"),
        media_paths=(Path("/isos/linux.iso"),),
    )
    text = argv_text(build_argv(vm, paths, LaunchOptions()))
    assert "-device ide-hd,drive=d0,bus=ide.0,bootindex=1" in text
    assert "-device ide-hd,drive=d1,bus=ide.1" in text
    assert "-device ide-cd,drive=cd0,bus=ide.2" in text


def test_aarch64_sata_disk_falls_back_to_scsi(tmp_path: Path) -> None:
    """aarch64 'virt' has no IDE controller, so SATA disks ride a virtio-scsi bus."""
    vm = presets.build_vm("Arm", preset_id="linux", arch="aarch64")
    vm.disks[0].bus = "sata"
    text = argv_text(build_argv(vm, make_paths(tmp_path), LaunchOptions()))
    assert "virtio-scsi-pci,id=scsi-disk" in text
    assert "scsi-hd,drive=d0,bootindex=1,bus=scsi-disk.0" in text
    assert "ide-hd" not in text


def test_commas_in_paths_and_names_are_escaped(tmp_path: Path) -> None:
    weird_disk = tmp_path / "disks" / "we,ird.qcow2"
    weird_iso = Path("/isos/we,ird.iso")
    vm = make_vm(iso_path=str(weird_iso))
    vm.name = "Odd, name"
    paths = RuntimePaths(
        vm_dir=tmp_path,
        runtime_dir=tmp_path / "run",
        log_path=tmp_path / "logs" / "qemu.log",
        nvram_path=tmp_path / "nvram.fd",
        disk_paths=(weird_disk,),
        media_paths=(weird_iso,),
    )
    argv = build_argv(vm, paths, LaunchOptions())
    assert argv[argv.index("-name") + 1] == "guest=Odd,, name,process=odd-name"
    text = argv_text(argv)
    assert f"file={weird_disk}".replace(",", ",,") in text
    assert f"file={weird_iso}".replace(",", ",,") in text


def test_windows_unattend_and_virtio_cdroms(tmp_path: Path) -> None:
    from runciter.core import unattend, virtio

    for arch, expected_dev in (("x86_64", "ide-cd"), ("aarch64", "scsi-cd")):
        vm = presets.build_vm("Win11", preset_id="windows11", arch=arch, iso_path="/isos/win11.iso")
        virtio.attach_virtio_iso(vm, Path("/isos/virtio-win.iso"))
        unattend.attach_unattend_iso(vm, tmp_path / "unattend.iso")
        paths = RuntimePaths(
            vm_dir=tmp_path,
            runtime_dir=tmp_path / "run",
            log_path=tmp_path / "logs" / "qemu.log",
            nvram_path=tmp_path / "nvram.fd",
            disk_paths=(tmp_path / "disks" / "disk0.qcow2",),
            media_paths=(
                Path("/isos/win11.iso"),
                Path("/isos/virtio-win.iso"),
                tmp_path / "unattend.iso",
            ),
        )
        text = argv_text(build_argv(vm, paths, LaunchOptions()))
        assert f"{expected_dev},drive=cd0" in text
        assert f"id={virtio.VIRTIO_DEVICE_ID}" in text
        assert f"id={unattend.UNATTEND_DEVICE_ID}" in text


def test_windows_x86_64_kvm_enables_hyperv_single_socket_and_rtc(tmp_path: Path) -> None:
    vm = presets.build_vm("Win11", preset_id="windows11")
    text = argv_text(build_argv(vm, make_paths(tmp_path), LaunchOptions(accel="kvm")))
    assert "-cpu host,hv_relaxed,hv_vapic," in text
    assert "hv_tlbflush,hv_ipi" in text
    assert "-smp 4,sockets=1,cores=4,threads=1" in text
    assert "-rtc base=localtime,driftfix=slew" in text

    # Non-Windows VMs do not get Hyper-V flags or localtime RTC
    linux_text = argv_text(build_argv(make_vm(), make_paths(tmp_path), LaunchOptions(accel="kvm")))
    assert "hv_relaxed" not in linux_text
    assert "-rtc" not in linux_text
    assert "-smp 2,sockets=1,cores=2,threads=1" in linux_text


def test_audio_devices_and_backends(tmp_path: Path) -> None:
    vm = make_vm()
    # Default: HDA output-only (no mic)
    text = argv_text(build_argv(vm, make_paths(tmp_path), LaunchOptions(audio_backend="pipewire")))
    assert "-audiodev pipewire,id=snd0" in text
    assert "-device ich9-intel-hda" in text
    assert "-device hda-output,audiodev=snd0" in text
    assert "hda-duplex" not in text

    # Microphone enabled -> hda-duplex; explicit PA server avoids pidfile check
    vm.audio.microphone = True
    text = argv_text(
        build_argv(
            vm,
            make_paths(tmp_path),
            LaunchOptions(audio_backend="pa", audio_server="unix:/run/user/1000/pulse/native"),
        )
    )
    assert "-audiodev pa,id=snd0,server=unix:/run/user/1000/pulse/native" in text
    assert "-device hda-duplex,audiodev=snd0" in text

    # VirtIO sound model
    vm.audio.model = "virtio"
    text = argv_text(build_argv(vm, make_paths(tmp_path), LaunchOptions(audio_backend="pipewire")))
    assert "-audiodev pipewire,id=snd0" in text
    assert "-device virtio-sound-pci,audiodev=snd0" in text
    assert "ich9-intel-hda" not in text

    # Audio disabled -> no audio flags at all
    vm.audio.enabled = False
    text = argv_text(build_argv(vm, make_paths(tmp_path), LaunchOptions(audio_backend="pipewire")))
    assert "-audiodev" not in text
    assert "snd0" not in text


def test_gl_rendernode_pins_dbus_gl_to_one_gpu(tmp_path: Path) -> None:
    vm = make_vm()

    def display_arg(options: LaunchOptions) -> str:
        argv = build_argv(vm, make_paths(tmp_path), options)
        return argv[argv.index("-display") + 1]

    assert (
        display_arg(LaunchOptions(display="dbus", gl=True, gl_render_node="/dev/dri/renderD128"))
        == "dbus,gl=on,rendernode=/dev/dri/renderD128"
    )
    # Without GL, or without a known node, the display line is unchanged.
    assert (
        display_arg(LaunchOptions(display="dbus", gl=False, gl_render_node="/dev/dri/renderD128"))
        == "dbus"
    )
    assert display_arg(LaunchOptions(display="dbus", gl=True)) == "dbus,gl=on"
    # Only the D-Bus display takes a rendernode; gtk/sdl do not.
    assert (
        display_arg(LaunchOptions(display="gtk", gl=True, gl_render_node="/dev/dri/renderD128"))
        == "gtk,gl=on"
    )


def test_disk_iothread_aio_and_gl_blob_perf_flags(tmp_path: Path) -> None:
    vm = make_vm(cpus=4)
    text = argv_text(build_argv(vm, make_paths(tmp_path), LaunchOptions(gl=True)))
    assert "-object iothread,id=io0" in text
    assert "cache=writeback,aio=threads,discard=unmap" in text
    assert "virtio-blk-pci,drive=d0,bootindex=1,iothread=io0,num-queues=4" in text
    assert "virtio-vga-gl,xres=1920,yres=1080,blob=on" in text

    # Single-vCPU VM omits num-queues; NVMe omits iothread object
    vm_single = make_vm(cpus=1)
    vm_single.disks[0].bus = "nvme"
    nvme_text = argv_text(build_argv(vm_single, make_paths(tmp_path), LaunchOptions(gl=False)))
    assert "-object iothread,id=io0" not in nvme_text
    assert "blob=on" not in nvme_text


def test_memory_backend_prealloc_and_hugepages(tmp_path: Path, monkeypatch) -> None:
    from runciter.core import host

    vm = make_vm()
    paths = make_paths(tmp_path)

    text = argv_text(build_argv(vm, paths, LaunchOptions()))
    assert "memory-backend" not in text

    vm.memory.prealloc = True
    text = argv_text(build_argv(vm, paths, LaunchOptions()))
    assert "memory-backend=mem" in text
    assert "memory-backend-memfd,id=mem,size=4096M,prealloc=on" in text

    vm.memory.prealloc = False
    vm.memory.hugepages = True
    monkeypatch.setattr(host, "hugepages_free_mb", lambda: 8192)
    text = argv_text(build_argv(vm, paths, LaunchOptions()))
    assert "hugetlb=on,hugetlbsize=2M" in text

    # No reserved huge pages -> fall back to preallocation instead of failing.
    monkeypatch.setattr(host, "hugepages_free_mb", lambda: 0)
    text = argv_text(build_argv(vm, paths, LaunchOptions()))
    assert "prealloc=on" in text
    assert "hugetlb" not in text


def test_per_disk_cache_mode(tmp_path: Path) -> None:
    vm = make_vm()
    text = argv_text(build_argv(vm, make_paths(tmp_path), LaunchOptions()))
    assert "cache=writeback,aio=threads" in text

    vm.disks[0].cache = "none"
    text = argv_text(build_argv(vm, make_paths(tmp_path), LaunchOptions()))
    assert "cache=none,aio=threads" in text


def test_encrypted_disk_secret(tmp_path: Path) -> None:
    vm = make_vm()
    text = argv_text(build_argv(vm, make_paths(tmp_path), LaunchOptions()))
    assert "encrypt.format=luks" not in text

    vm.disks[0].encrypted = True
    key_path = tmp_path / "keys" / "d0.key"
    text = argv_text(build_argv(vm, make_paths(tmp_path), LaunchOptions()))
    assert f"-object secret,id=luks-d0,file={key_path},format=raw" in text
    assert "encrypt.format=luks,encrypt.key-secret=luks-d0" in text


def test_usb_passthrough_args(tmp_path: Path) -> None:
    from runciter.core.models import UsbDeviceConfig

    vm = make_vm()
    text = argv_text(build_argv(vm, make_paths(tmp_path), LaunchOptions()))
    assert "usb-host" not in text
    assert "qemu-xhci" in text

    vm.usb_devices.append(UsbDeviceConfig(id="usb0", vendor_id="046d", product_id="c52b"))
    text = argv_text(build_argv(vm, make_paths(tmp_path), LaunchOptions()))
    assert "usb-host,id=usb-usb0,vendorid=0x046d,productid=0xc52b" in text

    vm.usb_devices[0].bus = "1"
    vm.usb_devices[0].address = "5"
    text = argv_text(build_argv(vm, make_paths(tmp_path), LaunchOptions()))
    assert "usb-host,id=usb-usb0,vendorid=0x046d,productid=0xc52b,hostbus=1,hostaddr=5" in text


def test_accel_for_cross_arch(monkeypatch) -> None:
    from runciter.core import host

    monkeypatch.setattr(host, "host_arch", lambda: "x86_64")
    monkeypatch.setattr(host, "kvm_available", lambda: True)
    assert accel_for(guest_arch="x86_64") == "kvm"
    # Cross-architecture guests can only run under TCG.
    assert accel_for(guest_arch="aarch64") == "tcg"
    # Explicit requests still win.
    assert accel_for("kvm", guest_arch="aarch64") == "kvm"
    monkeypatch.setattr(host, "kvm_available", lambda: False)
    assert accel_for(guest_arch="x86_64") == "tcg"


def test_bridge_netdev(tmp_path: Path) -> None:
    vm = make_vm()
    nic = vm.nics[0]
    nic.mode = "bridge"
    nic.bridge = "virbr0"
    text = argv_text(build_argv(vm, make_paths(tmp_path), LaunchOptions()))
    assert "-netdev bridge,id=n0,br=virbr0" in text
    assert "hostfwd=" not in text

    nic.mode = "none"
    text = argv_text(build_argv(vm, make_paths(tmp_path), LaunchOptions()))
    assert "bridge,id=n0" not in text


def test_guest_agent_channel(tmp_path: Path) -> None:
    vm = make_vm()
    text = argv_text(build_argv(vm, make_paths(tmp_path), LaunchOptions()))
    assert "org.qemu.guest_agent.0" not in text

    qga = tmp_path / "run" / "qga.sock"
    paths = RuntimePaths(
        vm_dir=tmp_path,
        runtime_dir=tmp_path / "run",
        log_path=tmp_path / "logs" / "qemu.log",
        nvram_path=tmp_path / "nvram.fd",
        disk_paths=(tmp_path / "disks" / "disk0.qcow2",),
        qga_socket=qga,
    )
    text = argv_text(build_argv(vm, paths, LaunchOptions()))
    assert "virtio-serial-pci" in text
    assert f"socket,id=qga0,path={qga},server=on,wait=off" in text
    assert "virtserialport,chardev=qga0,name=org.qemu.guest_agent.0" in text


def test_incoming_defer_adds_argument(tmp_path: Path) -> None:
    vm = make_vm()
    argv = build_argv(vm, make_paths(tmp_path), LaunchOptions(incoming="defer"))
    assert argv[-2:] == ["-incoming", "defer"]

    assert "-incoming" not in build_argv(vm, make_paths(tmp_path), LaunchOptions())


def test_secure_boot_enables_smm_and_secure_pflash(tmp_path: Path) -> None:
    vm = make_vm()
    vm.system.firmware = "uefi"
    vm.system.secure_boot = True
    fw = Firmware(
        code=tmp_path / "OVMF_CODE.secboot.fd",
        vars_template=tmp_path / "OVMF_VARS.fd",
        secure_boot=True,
    )
    argv = build_argv(vm, make_paths(tmp_path), LaunchOptions(firmware=fw))
    machine_idx = argv.index("-machine")
    assert argv[machine_idx + 1].startswith("q35,")
    assert ",smm=on" in argv[machine_idx + 1]
    assert "driver=cfi.pflash01,property=secure,value=on" in argv_text(argv)


def test_name_and_paths_escape_qemu_option_delimiters(tmp_path: Path) -> None:
    vm = make_vm()
    vm.name = "My,VM=Test"
    comma_dir = tmp_path / "a,b"
    paths = RuntimePaths(
        vm_dir=comma_dir,
        runtime_dir=comma_dir / "run",
        log_path=comma_dir / "qemu.log",
        nvram_path=comma_dir / "nvram.fd",
        disk_paths=(comma_dir / "disk0.qcow2",),
        media_paths=(),
    )
    argv = build_argv(vm, paths, LaunchOptions())
    name_idx = argv.index("-name")
    assert argv[name_idx + 1] == "guest=My,,VM=Test,process=my-vm-test"
    assert f"path={comma_dir / 'run' / 'qmp.sock'}".replace(",", ",,") in argv_text(argv)


def test_boot_usb_devices_have_deterministic_ids(tmp_path: Path) -> None:
    from runciter.core.models import UsbDeviceConfig

    vm = make_vm()
    vm.usb_devices.append(UsbDeviceConfig(id="usb0", vendor_id="046d", product_id="c52b"))
    argv = build_argv(vm, make_paths(tmp_path), LaunchOptions())
    assert "usb-host,id=usb-usb0,vendorid=0x046d,productid=0xc52b" in argv_text(argv)


def test_q35_sata_overflow_falls_back_to_virtio_scsi(tmp_path: Path) -> None:
    from runciter.core.models import DiskConfig

    vm = make_vm()
    vm.disks = [
        DiskConfig(id=f"disk{i}", path=f"disks/disk{i}.qcow2", bus="sata") for i in range(7)
    ]
    paths = RuntimePaths(
        vm_dir=tmp_path,
        runtime_dir=tmp_path / "run",
        log_path=tmp_path / "qemu.log",
        nvram_path=tmp_path / "nvram.fd",
        disk_paths=tuple(tmp_path / f"disk{i}.qcow2" for i in range(7)),
        media_paths=(),
    )
    argv = build_argv(vm, paths, LaunchOptions())
    text = argv_text(argv)
    assert "virtio-scsi-pci,id=scsi-disk" in text
    assert "scsi-hd,drive=d6,bus=scsi-disk.0" in text
