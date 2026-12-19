import pytest

from runciter.core import presets


def test_presets_exist() -> None:
    assert set(presets.PRESETS) == {"linux", "freebsd", "windows11", "generic"}


def test_linux_preset_defaults() -> None:
    vm = presets.build_vm("L", preset_id="linux")
    assert vm.system.firmware == "uefi"
    assert vm.cpu.count == 2
    assert vm.memory.mb == 4096
    assert vm.disks[0].path == "disks/disk0.qcow2"
    assert vm.disks[0].bus == "virtio"
    assert vm.media == []
    assert vm.nics and vm.nics[0].model == "virtio-net-pci"
    assert vm.nics[0].hostfwd[0].guest_port == 22


def test_windows_preset_is_experimental_with_tpm() -> None:
    preset = presets.get_preset("windows11")
    assert preset.experimental
    vm = presets.build_vm("W", preset_id="windows11")
    assert vm.system.secure_boot and vm.system.tpm
    assert vm.memory.mb == 8192 and vm.cpu.count == 4
    assert vm.disks[0].bus == "nvme"
    assert vm.nics and vm.nics[0].model == "e1000e"


def test_freebsd_preset_defaults() -> None:
    from runciter.core import qemu_args

    vm = presets.build_vm("FreeBSD 14", preset_id="freebsd")
    assert vm.os_hint == "freebsd"
    assert vm.system.firmware == "uefi"
    assert not vm.system.secure_boot and not vm.system.tpm
    assert vm.cpu.count == 2 and vm.memory.mb == 4096
    assert vm.disks[0].bus == "virtio"
    assert vm.nics and vm.nics[0].model == "virtio-net-pci"
    assert vm.display.gl == "off"
    assert qemu_args.effective_gl(vm, gl_supported=True) is False


def test_iso_is_attached() -> None:
    vm = presets.build_vm("L", iso_path="/isos/alpine.iso")
    assert vm.media[0].path == "/isos/alpine.iso"
    assert vm.media[0].attached


def test_overrides() -> None:
    vm = presets.build_vm("L", cpus=6, memory_mb=12288)
    assert vm.cpu.count == 6
    assert vm.memory.mb == 12288


def test_unknown_preset() -> None:
    with pytest.raises(KeyError):
        presets.get_preset("amiga")


def test_disk_size_for() -> None:
    assert presets.disk_size_for("linux") == 32
    assert presets.disk_size_for("linux", 8) == 8
