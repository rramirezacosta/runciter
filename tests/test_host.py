from pathlib import Path

from runciter.core import host


def test_host_arch_is_known() -> None:
    assert host.host_arch() in ("x86_64", "aarch64")


def test_find_firmware_prefers_ovmf(tmp_path: Path) -> None:
    (tmp_path / "OVMF_CODE.fd").write_bytes(b"code")
    (tmp_path / "OVMF_VARS.fd").write_bytes(b"vars")
    firmware = host.find_firmware("x86_64", search=[tmp_path])
    assert firmware is not None
    assert firmware.code.name == "OVMF_CODE.fd"
    assert firmware.vars_template is not None
    assert firmware.vars_template.name == "OVMF_VARS.fd"
    assert firmware.needs_pflash


def test_find_firmware_qemu_style_names(tmp_path: Path) -> None:
    (tmp_path / "edk2-x86_64-code.fd").write_bytes(b"code")
    (tmp_path / "edk2-i386-vars.fd").write_bytes(b"vars")
    firmware = host.find_firmware("x86_64", search=[tmp_path])
    assert firmware is not None
    assert firmware.code.name == "edk2-x86_64-code.fd"
    assert firmware.vars_template is not None
    assert firmware.vars_template.name == "edk2-i386-vars.fd"


def test_find_firmware_secure_boot_prefers_secboot(tmp_path: Path) -> None:
    (tmp_path / "OVMF_CODE.fd").write_bytes(b"code")
    (tmp_path / "OVMF_CODE.secboot.fd").write_bytes(b"secboot")
    (tmp_path / "OVMF_VARS.fd").write_bytes(b"vars")
    firmware = host.find_firmware("x86_64", secure_boot=True, search=[tmp_path])
    assert firmware is not None
    assert firmware.code.name == "OVMF_CODE.secboot.fd"


def test_find_firmware_missing(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setitem(host._FIRMWARE_DIRS, "x86_64", ())
    assert host.find_firmware("x86_64", search=[tmp_path]) is None


def test_find_qemu_binary_override(tmp_path: Path) -> None:
    binary = tmp_path / "qemu-system-x86_64"
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o755)
    assert host.find_qemu_binary("x86_64", qemu_dir=tmp_path) == str(binary)


def test_find_virtiofsd_override(tmp_path: Path, monkeypatch) -> None:
    binary = tmp_path / "virtiofsd"
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o755)
    monkeypatch.setenv("RUNCITER_VIRTIOFSD", str(binary))
    assert host.find_virtiofsd() == str(binary)
    monkeypatch.setenv("RUNCITER_VIRTIOFSD", str(tmp_path / "missing-virtiofsd"))
    assert host.find_virtiofsd() is None


def test_host_resources_are_positive() -> None:
    assert host.host_cpu_count() >= 1
    assert host.host_memory_mb() >= 512


def test_bridge_helpers(tmp_path: Path) -> None:
    net = tmp_path / "net"
    (net / "virbr0" / "bridge").mkdir(parents=True)
    (net / "eth0").mkdir()
    (net / "docker0" / "bridge").mkdir(parents=True)
    assert host.list_bridge_interfaces(net) == ["docker0", "virbr0"]
    assert host.list_bridge_interfaces(tmp_path / "missing") == []

    conf = tmp_path / "bridge.conf"
    assert not host.bridge_allowed("virbr0", conf)  # missing file denies
    conf.write_text("allow virbr0\n", encoding="utf-8")
    assert host.bridge_allowed("virbr0", conf)
    assert not host.bridge_allowed("docker0", conf)
    conf.write_text("allow all\n# comment\n", encoding="utf-8")
    assert host.bridge_allowed("docker0", conf)


def test_io_uring_available_by_kernel(monkeypatch) -> None:
    monkeypatch.setattr(host.platform, "release", lambda: "6.8.0-arch1-1")
    monkeypatch.setattr(host, "_io_uring_disabled", lambda: None)
    assert host.io_uring_available()
    monkeypatch.setattr(host, "_io_uring_disabled", lambda: 0)
    assert host.io_uring_available()
    monkeypatch.setattr(host, "_io_uring_disabled", lambda: 1)
    assert not host.io_uring_available()
    monkeypatch.setattr(host, "_io_uring_disabled", lambda: 2)
    assert not host.io_uring_available()

    # io_uring does not exist before Linux 5.1
    monkeypatch.setattr(host.platform, "release", lambda: "4.19.0-1")
    monkeypatch.setattr(host, "_io_uring_disabled", lambda: None)
    assert not host.io_uring_available()

    # Unparsable kernel version -> conservative fallback
    monkeypatch.setattr(host.platform, "release", lambda: "unknown")
    assert not host.io_uring_available()


def test_parse_hugepages_free_mb() -> None:
    meminfo = (
        "MemTotal:       32000000 kB\n"
        "HugePages_Total:    2048\n"
        "HugePages_Free:     1024\n"
        "Hugepagesize:       2048 kB\n"
    )
    assert host.parse_hugepages_free_mb(meminfo) == 2048
    assert host.parse_hugepages_free_mb("MemTotal: 1 kB\n") == 0


def test_preferred_disk_aio(monkeypatch) -> None:
    monkeypatch.delenv("RUNCITER_DISK_AIO", raising=False)
    monkeypatch.setattr(host, "io_uring_available", lambda: True)
    assert host.preferred_disk_aio() == "io_uring"
    monkeypatch.setattr(host, "io_uring_available", lambda: False)
    assert host.preferred_disk_aio() == "threads"

    # Explicit override wins, invalid values are ignored.
    monkeypatch.setenv("RUNCITER_DISK_AIO", "native")
    assert host.preferred_disk_aio() == "native"
    monkeypatch.setenv("RUNCITER_DISK_AIO", "bogus")
    assert host.preferred_disk_aio() == "threads"


def test_format_memory() -> None:
    from runciter.ui.widgets.vm_row import format_memory

    assert format_memory(512) == "512 MB"
    assert format_memory(1536) == "1.5 GB"
    assert format_memory(4096) == "4 GB"


def test_parse_display_help() -> None:
    sample = (
        "Available display backend types:\n"
        "none\n"
        "gtk\n"
        "sdl\n"
        "dbus\n"
        "\n"
        "Some display backends support suboptions...\n"
    )
    assert host.parse_display_help(sample) == frozenset({"none", "gtk", "sdl", "dbus"})


def test_parse_audio_help() -> None:
    sample = "Available audio drivers:\nnone\nalsa\npa\npipewire\n\n"
    assert host.parse_audio_help(sample) == frozenset({"none", "alsa", "pa", "pipewire"})


def test_preferred_audio_backend(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        host,
        "qemu_audio_backends",
        lambda _bin: frozenset({"none", "pa", "pipewire"}),
    )
    monkeypatch.delenv("FLATPAK_ID", raising=False)
    monkeypatch.delenv("PIPEWIRE_REMOTE", raising=False)
    monkeypatch.delenv("PULSE_SERVER", raising=False)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))

    # No audio sockets present -> safe fallback to none
    assert host.preferred_audio_backend("/usr/bin/qemu") == "none"

    # PulseAudio socket only -> pa
    (tmp_path / "pulse").mkdir()
    (tmp_path / "pulse" / "native").write_text("")
    assert host.preferred_audio_backend("/usr/bin/qemu") == "pa"

    # PipeWire socket present -> prefers pipewire outside Flatpak
    (tmp_path / "pipewire-0").write_text("")
    assert host.preferred_audio_backend("/usr/bin/qemu") == "pipewire"

    # Inside Flatpak -> prefers pa (--socket=pulseaudio)
    monkeypatch.setenv("FLATPAK_ID", "io.github.rramirezacosta.runciter")
    assert host.preferred_audio_backend("/usr/bin/qemu") == "pa"
    assert host.pulse_server_address() == f"unix:{tmp_path / 'pulse' / 'native'}"

    # Explicit PULSE_SERVER env var takes precedence
    monkeypatch.setenv("PULSE_SERVER", "unix:/run/user/1000/pulse/custom")
    assert host.pulse_server_address() == "unix:/run/user/1000/pulse/custom"
