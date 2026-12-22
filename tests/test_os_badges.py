from importlib import resources
from pathlib import Path

from runciter.core.os_detect import (
    OS_BADGES,
    detect_os_hint,
    guest_os_badge,
    guest_os_version,
    resolve_badge,
    supports_live_resize,
)


def test_detect_os_hint_from_iso_and_volume() -> None:
    assert detect_os_hint(volume_label="FEDORA-WS-LIVE-42") == "fedora"
    assert detect_os_hint(iso_path="/downloads/ubuntu-24.04-desktop-amd64.iso") == "ubuntu"
    assert detect_os_hint(iso_path="/downloads/alpine-virt-3.21.0-x86_64.iso") == "alpine"
    assert detect_os_hint(iso_path="/downloads/debian-13-netinst.iso") == "debian"
    assert detect_os_hint(volume_label="CCCOMA_X64FRE_EN-US_DV9") == "windows"
    assert detect_os_hint(iso_path="/downloads/Rocky-9.4-x86_64-minimal.iso") == "rhel"
    assert detect_os_hint(iso_path="/downloads/haiku-r1beta5-x86_64-anyboot.iso") == "haiku"
    assert detect_os_hint(volume_label="HaikuOS") == "haiku"
    assert detect_os_hint(iso_path="/downloads/omarchy-3.0-x86_64.iso") == "omarchy"
    assert detect_os_hint(iso_path="/downloads/archlinux-2026.12-x86_64.iso") == "arch"
    assert detect_os_hint(name="Arch Dev Box", fallback="linux") == "arch"
    assert detect_os_hint(name="My Custom Box", fallback="linux") == "linux"
    assert detect_os_hint(name="Mystery VM", fallback="generic") == "generic"


def test_extended_badges_detect_from_names_and_isos() -> None:
    assert detect_os_hint(iso_path="/isos/pop-os_22.04_amd64.iso") == "popos"
    assert detect_os_hint(iso_path="/isos/elementaryos-7.1.iso") == "elementary"
    assert detect_os_hint(name="Zorin Work") == "zorin"
    assert detect_os_hint(iso_path="/isos/gentoo-install-amd64.iso") == "gentoo"
    assert detect_os_hint(name="Void Dev") == "void"
    assert detect_os_hint(iso_path="/isos/2024-11-19-raspios-bookworm-arm64.img") == "raspbian"
    assert detect_os_hint(name="Android Emulator") == "android"
    assert detect_os_hint(name="macOS Sonoma") == "macos"
    assert detect_os_hint(iso_path="/isos/ChromeOS_Flex.iso") == "chromeos"
    assert detect_os_hint(iso_path="/isos/OpenIndiana-hipster.iso") == "solaris"


def test_resolve_badge_prefers_explicit_hint_and_falls_back_to_name() -> None:
    assert resolve_badge("fedora", "Work VM").id == "fedora"
    assert resolve_badge("linux", "Fedora Workstation").id == "fedora"
    assert resolve_badge("generic", "Alpine Test").id == "alpine"
    assert resolve_badge("generic", "HaikuOS").id == "haiku"
    assert resolve_badge("haiku", "Whatever").id == "haiku"
    assert resolve_badge("generic", "Omarchy Dev").id == "omarchy"
    assert resolve_badge("omarchy", "Whatever").id == "omarchy"
    assert resolve_badge("linux", "My Server").id == "linux"
    assert resolve_badge("generic", "Scratch").id == "generic"


def test_name_matching_uses_word_boundaries() -> None:
    # These used to match on substrings: "Archiver" -> Arch, "Almanac" -> RHEL,
    # "Leapfrog" -> openSUSE, "Kaliope" -> Kali, "Windowsill" -> Windows.
    for name in ("Archiver", "Almanac", "Leapfrog Dev", "Kaliope", "Windowsill"):
        assert resolve_badge("generic", name).id == "generic", name


def test_phrase_keywords_still_match_normalized_volume_labels() -> None:
    # "cccoma_x64fre" spans two tokens once the volume label is normalized.
    assert detect_os_hint(volume_label="CCCOMA_X64FRE_EN-US_DV9") == "windows"


def test_guest_osinfo_maps_to_badge_and_version() -> None:
    fedora = {
        "id": "fedora",
        "name": "Fedora Linux",
        "pretty-name": "Fedora Linux 42 (Workstation Edition)",
        "version-id": "42",
    }
    fedora_badge = guest_os_badge(fedora)
    assert fedora_badge is not None
    assert fedora_badge.id == "fedora"
    assert guest_os_version(fedora) == "42"

    opensuse = {"id": "opensuse-tumbleweed", "name": "openSUSE Tumbleweed"}
    opensuse_badge = guest_os_badge(opensuse)
    assert opensuse_badge is not None
    assert opensuse_badge.id == "opensuse"

    windows = {
        "id": "microsoft-windows",
        "name": "Microsoft Windows",
        "pretty-name": "Microsoft Windows 11 Pro",
        "version-id": "23H2",
    }
    windows_badge = guest_os_badge(windows)
    assert windows_badge is not None
    assert windows_badge.id == "windows"
    assert guest_os_version(windows) == "23H2"

    # Unknown distros keep their current badge instead of guessing.
    assert guest_os_badge({"id": "plan9", "name": "Plan 9"}) is None
    pop_badge = guest_os_badge({"id": "pop", "pretty-name": "Pop!_OS 22.04 LTS"})
    assert pop_badge is not None
    assert pop_badge.id == "popos"
    assert guest_os_version({"version": "1.2"}) == "1.2"
    assert guest_os_version({}) == ""


def test_live_resize_capability() -> None:
    assert supports_live_resize("haiku") is False
    assert supports_live_resize("generic", "HaikuOS") is False
    assert supports_live_resize("fedora") is True
    assert supports_live_resize("generic", "Mystery VM") is True


def test_every_badge_has_svg_and_css_gradient() -> None:
    from runciter.ui.theme import render_css

    css = render_css(False)
    for badge in OS_BADGES:
        assert f".tile-{badge.id}" in css, f"missing CSS rule .tile-{badge.id}"
        if badge.has_svg:
            svg_file = Path(
                str(
                    resources.files("runciter.resources").joinpath("icons", "os", f"{badge.id}.svg")
                )
            )
            assert svg_file.is_file(), f"missing SVG for {badge.id}"
            assert "<svg" in svg_file.read_text(encoding="utf-8")
