import pytest

from runciter.core import presets
from runciter.core.models import (
    DiskConfig,
    HostFwd,
    NicConfig,
    SharedDirConfig,
    UsbDeviceConfig,
    ValidationError,
    VmConfig,
)


def make_vm() -> VmConfig:
    return presets.build_vm("Test VM", preset_id="linux", iso_path="/isos/linux.iso")


def test_new_vm_is_valid() -> None:
    vm = make_vm()
    vm.validate()


def test_roundtrip_dict() -> None:
    vm = make_vm()
    clone = VmConfig.from_dict(vm.to_dict())
    assert clone.to_dict() == vm.to_dict()
    clone.validate()


def test_empty_name_rejected() -> None:
    vm = make_vm()
    vm.name = "   "
    with pytest.raises(ValidationError) as info:
        vm.validate()
    assert any("name" in problem for problem in info.value.problems)


def test_machine_must_match_arch() -> None:
    vm = make_vm()
    vm.system.arch = "aarch64"
    vm.system.machine = "q35"
    with pytest.raises(ValidationError):
        vm.validate()
    vm.system.machine = "virt"
    vm.validate()


def test_secure_boot_requires_uefi() -> None:
    vm = make_vm()
    vm.system.firmware = "bios"
    vm.system.secure_boot = True
    with pytest.raises(ValidationError) as info:
        vm.validate()
    assert any("secure_boot" in problem for problem in info.value.problems)


def test_duplicate_disk_ids_rejected() -> None:
    vm = make_vm()
    vm.disks.append(DiskConfig(id="d0", path="disks/other.qcow2"))
    with pytest.raises(ValidationError) as info:
        vm.validate()
    assert any("unique" in problem for problem in info.value.problems)


def test_invalid_nic_mac_rejected() -> None:
    vm = make_vm()
    vm.nics[0].mac = "52:54:00:zz:cd:ef"
    with pytest.raises(ValidationError) as info:
        vm.validate()
    assert any("mac" in problem for problem in info.value.problems)

    vm.nics[0].mac = "52:54:00:ab:cd:ef"
    vm.validate()

    vm.nics[0].mac = ""
    vm.validate()


def test_duplicate_media_ids_rejected() -> None:
    from runciter.core.models import MediaConfig

    vm = make_vm()
    vm.media.append(MediaConfig(id=vm.media[0].id, path="/isos/other.iso"))
    with pytest.raises(ValidationError) as info:
        vm.validate()
    assert any("media ids" in problem for problem in info.value.problems)


def test_os_version_roundtrip() -> None:
    vm = make_vm()
    assert vm.os_version == ""
    assert "os_version" not in vm.to_dict()

    vm.os_version = "42"
    data = vm.to_dict()
    assert data["os_version"] == "42"
    assert VmConfig.from_dict(data).os_version == "42"


def test_color_tag_roundtrip_and_validation() -> None:
    vm = make_vm()
    assert vm.color_tag == ""
    assert "color_tag" not in vm.to_dict()

    vm.color_tag = "teal"
    vm.validate()
    data = vm.to_dict()
    assert data["color_tag"] == "teal"
    assert VmConfig.from_dict(data).color_tag == "teal"

    vm.color_tag = "neon-pink"
    with pytest.raises(ValidationError) as info:
        vm.validate()
    assert any("color_tag" in problem for problem in info.value.problems)


def test_no_disks_rejected() -> None:
    vm = make_vm()
    vm.disks = []
    with pytest.raises(ValidationError):
        vm.validate()


def test_hostfwd_duplicate_ports() -> None:
    vm = make_vm()
    vm.nics = [NicConfig(id="n0", hostfwd=[HostFwd(host_port=2222), HostFwd(host_port=2222)])]
    with pytest.raises(ValidationError) as info:
        vm.validate()
    assert any("duplicate host port" in problem for problem in info.value.problems)


def test_bad_uuid_rejected() -> None:
    vm = make_vm()
    vm.id = "not-a-uuid"
    with pytest.raises(ValidationError):
        vm.validate()


def test_unknown_schema_version_rejected() -> None:
    vm = make_vm()
    vm.schema_version = 99
    with pytest.raises(ValidationError):
        vm.validate()


def test_shared_dir_roundtrip_and_validation() -> None:
    vm = make_vm()
    vm.shares.append(
        SharedDirConfig(id="s0", path="/tmp/shared", tag="shared", read_only=True, enabled=True)
    )
    vm.validate()
    clone = VmConfig.from_dict(vm.to_dict())
    assert clone.shares == vm.shares
    clone.validate()


def test_shared_dir_invalid_and_duplicate_tags_rejected() -> None:
    vm = make_vm()
    vm.shares = [SharedDirConfig(id="s0", path="/tmp/a", tag="bad tag!")]
    with pytest.raises(ValidationError) as info:
        vm.validate()
    assert any("tag" in problem for problem in info.value.problems)

    vm.shares = [SharedDirConfig(id="s0", path="/tmp/a", tag="a" * 37)]
    with pytest.raises(ValidationError) as info:
        vm.validate()
    assert any("36 bytes" in problem for problem in info.value.problems)

    vm.shares = [
        SharedDirConfig(id="s0", path="/tmp/a", tag="docs"),
        SharedDirConfig(id="s1", path="/tmp/b", tag="docs"),
    ]
    with pytest.raises(ValidationError) as info:
        vm.validate()
    assert any("share tags must be unique" in problem for problem in info.value.problems)


def test_memory_backend_roundtrip() -> None:
    vm = make_vm()
    assert "hugepages" not in vm.memory.to_dict()
    assert "prealloc" not in vm.memory.to_dict()

    vm.memory.prealloc = True
    vm.memory.hugepages = True
    vm.validate()
    clone = VmConfig.from_dict(vm.to_dict())
    assert clone.memory.prealloc is True
    assert clone.memory.hugepages is True


def test_disk_cache_roundtrip_and_validation() -> None:
    vm = make_vm()
    assert "cache" not in vm.disks[0].to_dict()

    vm.disks[0].cache = "none"
    vm.validate()
    assert VmConfig.from_dict(vm.to_dict()).disks[0].cache == "none"

    vm.disks[0].cache = "turbo"
    with pytest.raises(ValidationError) as info:
        vm.validate()
    assert any("cache" in problem for problem in info.value.problems)


def test_encrypted_disk_roundtrip() -> None:
    vm = make_vm()
    assert "encrypted" not in vm.disks[0].to_dict()

    vm.disks[0].encrypted = True
    vm.validate()
    clone = VmConfig.from_dict(vm.to_dict())
    assert clone.disks[0].encrypted is True


def test_bridge_nic_roundtrip_and_validation() -> None:
    vm = make_vm()
    nic = vm.nics[0]
    assert "bridge" not in nic.to_dict()

    nic.mode = "bridge"
    nic.bridge = ""
    with pytest.raises(ValidationError) as info:
        vm.validate()
    assert any("bridge" in problem for problem in info.value.problems)

    nic.bridge = "virbr0"
    vm.validate()
    clone = VmConfig.from_dict(vm.to_dict())
    assert clone.nics[0].mode == "bridge"
    assert clone.nics[0].bridge == "virbr0"

    nic.bridge = "bad name"
    with pytest.raises(ValidationError):
        vm.validate()


def test_usb_device_roundtrip_and_validation() -> None:
    vm = make_vm()
    assert "usb_devices" not in vm.to_dict()

    vm.usb_devices.append(
        UsbDeviceConfig(
            id="usb0", vendor_id="046D", product_id="C52B", label="Receiver", bus="1", address="5"
        )
    )
    vm.validate()
    clone = VmConfig.from_dict(vm.to_dict())
    assert clone.usb_devices[0].vendor_id == "046d"
    assert clone.usb_devices[0].product_id == "c52b"
    assert clone.usb_devices[0].label == "Receiver"

    vm.usb_devices.append(UsbDeviceConfig(id="usb0", vendor_id="046d", product_id="c52b"))
    with pytest.raises(ValidationError) as info:
        vm.validate()
    assert any("unique" in problem for problem in info.value.problems)

    vm.usb_devices = [UsbDeviceConfig(id="usb0", vendor_id="zzzz", product_id="c52b")]
    with pytest.raises(ValidationError) as info:
        vm.validate()
    assert any("vendor_id" in problem for problem in info.value.problems)


def test_audio_config_roundtrip_and_validation() -> None:
    vm = make_vm()
    assert vm.audio.enabled is True
    assert vm.audio.model == "hda"
    assert vm.audio.microphone is False

    # Backward compatibility: missing [audio] section gets defaults
    raw = vm.to_dict()
    del raw["audio"]
    legacy = VmConfig.from_dict(raw)
    assert legacy.audio.enabled is True
    assert legacy.audio.model == "hda"
    assert legacy.audio.microphone is False

    vm.audio.model = "virtio"
    vm.audio.microphone = True
    vm.validate()
    clone = VmConfig.from_dict(vm.to_dict())
    assert clone.audio == vm.audio

    vm.audio.model = "ac97"
    with pytest.raises(ValidationError) as info:
        vm.validate()
    assert any("audio.model" in problem for problem in info.value.problems)


def test_security_validation_rejects_option_injection_and_bad_types() -> None:
    vm = make_vm()
    vm.nics[0].mode = "bridge"
    vm.nics[0].bridge = "br0,helper=sh"
    with pytest.raises(ValidationError):
        vm.validate()

    vm = make_vm()
    vm.nics[0].model = "virtio-net-pci,mac=00:00:00:00:00:00"
    with pytest.raises(ValidationError):
        vm.validate()

    vm = make_vm()
    vm.cpu.model = "host,foo=bar=baz"
    with pytest.raises(ValidationError):
        vm.validate()

    vm = make_vm()
    vm.disks[0].id = "../escape"
    with pytest.raises(ValidationError):
        vm.validate()

    vm = make_vm()
    vm.disks[0].format = "raw"
    vm.disks[0].encrypted = True
    with pytest.raises(ValidationError):
        vm.validate()

    # Same host port on TCP + UDP is valid, but cross-NIC duplicates are rejected.
    vm = make_vm()
    vm.nics[0].hostfwd = [
        HostFwd(proto="tcp", host_port=2222, guest_port=22),
        HostFwd(proto="udp", host_port=2222, guest_port=22),
    ]
    vm.validate()

    vm.nics.append(
        NicConfig(
            id="nic1",
            mode="user",
            hostfwd=[HostFwd(proto="tcp", host_port=2222, guest_port=22)],
        )
    )
    with pytest.raises(ValidationError):
        vm.validate()

    # Shared dir tag cannot start with punctuation or dot.
    vm = make_vm()
    vm.shares.append(SharedDirConfig(id="share0", path="/tmp", tag="-bad"))
    with pytest.raises(ValidationError):
        vm.validate()

    # Bool-as-int and malformed section types fail with ValidationError, not TypeError.
    raw = make_vm().to_dict()
    raw["cpu"]["count"] = True
    with pytest.raises(ValidationError):
        VmConfig.from_dict(raw)

    raw = make_vm().to_dict()
    raw["cpu"] = "not-a-table"
    with pytest.raises(ValidationError):
        VmConfig.from_dict(raw)
