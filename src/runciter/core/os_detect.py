"""OS badge metadata and automatic OS detection from ISOs and VM names.

Pure Python (no GTK): shared by the CLI, wizard, sidebar, detail pane and
settings dialog so every surface agrees on OS ids, labels and detection.
"""

from __future__ import annotations

import functools
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class OsBadge:
    id: str
    label: str
    keywords: tuple[str, ...]
    has_svg: bool = True


# Ordered in preference for UI pickers; detection checks specific distros first.
OS_BADGES: tuple[OsBadge, ...] = (
    OsBadge("fedora", "Fedora", ("fedora", "fc40", "fc41", "fc42", "fc43")),
    OsBadge("ubuntu", "Ubuntu", ("ubuntu", "kubuntu", "xubuntu", "lubuntu")),
    # Before Arch: "omarchy" contains "arch", so Arch's keyword would shadow it.
    OsBadge("omarchy", "Omarchy", ("omarchy",)),
    OsBadge("arch", "Arch Linux", ("archlinux", "arch", "endeavouros", "cachyos")),
    OsBadge("debian", "Debian", ("debian", "deb12", "deb13")),
    OsBadge("alpine", "Alpine Linux", ("alpine",)),
    OsBadge("nixos", "NixOS", ("nixos", "nix")),
    OsBadge("opensuse", "openSUSE", ("opensuse", "tumbleweed", "leap", "suse")),
    OsBadge("mint", "Linux Mint", ("linuxmint", "mint")),
    OsBadge("manjaro", "Manjaro", ("manjaro",)),
    OsBadge("kali", "Kali Linux", ("kali",)),
    OsBadge("rhel", "RHEL / Rocky / Alma", ("rhel", "rocky", "almalinux", "alma", "centos")),
    OsBadge("windows", "Windows", ("windows", "win11", "win10", "w11", "cccoma_x64fre")),
    OsBadge("freebsd", "FreeBSD", ("freebsd", "openbsd", "netbsd", "bsd")),
    OsBadge("haiku", "Haiku", ("haiku", "haikuos", "haiku-os")),
    OsBadge("popos", "Pop!_OS", ("pop_os", "popos"), has_svg=False),
    OsBadge("elementary", "elementary OS", ("elementary", "elementaryos"), has_svg=False),
    OsBadge("zorin", "Zorin OS", ("zorin",), has_svg=False),
    OsBadge("gentoo", "Gentoo", ("gentoo",), has_svg=False),
    OsBadge("void", "Void Linux", ("voidlinux", "void"), has_svg=False),
    OsBadge(
        "raspbian",
        "Raspberry Pi OS",
        ("raspbian", "raspios", "raspberrypi", "raspberry pi"),
        has_svg=False,
    ),
    OsBadge("android", "Android", ("android", "lineageos", "lineage"), has_svg=False),
    OsBadge("macos", "macOS", ("macos", "mac os", "osx", "os x", "darwin"), has_svg=False),
    OsBadge(
        "chromeos",
        "ChromeOS",
        ("chromeos", "chromiumos", "chrome os", "chromium os"),
        has_svg=False,
    ),
    OsBadge(
        "solaris",
        "Solaris / illumos",
        ("solaris", "illumos", "openindiana", "omnios"),
        has_svg=False,
    ),
    OsBadge("linux", "Linux", ("linux",)),
    OsBadge("generic", "Generic", (), has_svg=False),
)

BADGES_BY_ID: dict[str, OsBadge] = {badge.id: badge for badge in OS_BADGES}

# Specific badges checked before the catch-all "linux" / "generic".
_SPECIFIC_BADGES: tuple[OsBadge, ...] = tuple(
    b for b in OS_BADGES if b.id not in ("linux", "generic")
)

_TOKEN_SPLIT = re.compile(r"[^a-z0-9]+")


def _tokens(text: str) -> list[str]:
    return [token for token in _TOKEN_SPLIT.split(text.lower()) if token]


def _matches_text(text: str, keywords: tuple[str, ...]) -> bool:
    """Match keywords on word boundaries.

    Single-word keywords must equal a whole token, so "arch" matches
    "Arch Dev Box" but not "Archiver". Multi-word keywords are compared as a
    phrase over normalized separators, so "cccoma_x64fre" still matches the
    Windows volume label "CCCOMA_X64FRE_EN-US_DV9".
    """
    tokens = _tokens(text)
    token_set = set(tokens)
    joined = f" {' '.join(tokens)} "
    for kw in keywords:
        kw_tokens = _tokens(kw)
        if not kw_tokens:
            continue
        if len(kw_tokens) == 1:
            if kw_tokens[0] in token_set:
                return True
        elif f" {' '.join(kw_tokens)} " in joined:
            return True
    return False


def _match_specific(text: str | None) -> str | None:
    if not text:
        return None
    for badge in _SPECIFIC_BADGES:
        if _matches_text(text, badge.keywords):
            return badge.id
    return None


def detect_os_hint(
    *,
    iso_path: str | None = None,
    volume_label: str | None = None,
    name: str = "",
    fallback: str = "generic",
) -> str:
    """Detect the most specific OS badge id from ISO metadata and VM name."""
    iso_name = Path(iso_path).name if iso_path else None
    for source in (volume_label, iso_name, name):
        matched = _match_specific(source)
        if matched is not None:
            return matched
    if fallback in BADGES_BY_ID:
        return fallback
    return "generic"


@functools.lru_cache(maxsize=512)
def resolve_badge(os_hint: str, name: str = "") -> OsBadge:
    """Resolve the display badge for a VM's stored `os_hint` and `name`.

    If `os_hint` is already a specific distro/OS (e.g. 'fedora', 'windows'),
    it wins. If `os_hint` is 'linux' or 'generic', falls back to keyword
    matching on `name` so existing VMs get accurate badges automatically.
    """
    hint = (os_hint or "generic").lower().strip()
    if hint in BADGES_BY_ID and hint not in ("linux", "generic"):
        return BADGES_BY_ID[hint]
    matched = _match_specific(name)
    if matched is not None:
        return BADGES_BY_ID[matched]
    return BADGES_BY_ID.get(hint, BADGES_BY_ID["generic"])


def guest_os_badge(osinfo: Mapping[str, str]) -> OsBadge | None:
    """Most specific badge for the OS identity reported by the guest agent.

    `guest-get-osinfo` returns os-release data on Linux (id, name,
    pretty-name), and similar identity strings on other guests. The id is
    checked first because it is the most authoritative field.
    """
    for key in ("id", "pretty-name", "name"):
        matched = _match_specific(osinfo.get(key, ""))
        if matched is not None:
            return BADGES_BY_ID[matched]
    return None


def guest_os_version(osinfo: Mapping[str, str]) -> str:
    """Short version string (e.g. '42' or '24.04') from guest osinfo."""
    return (osinfo.get("version-id") or osinfo.get("version") or "").strip()


# Guests whose display drivers only read the host resolution at boot, so the
# console cannot change their resolution while they run. Haiku's virtio-gpu
# and framebuffer drivers ignore host-side display changes (the guest has to
# set a mode itself), which makes the console's "fit" toggle a no-op.
GUESTS_WITHOUT_LIVE_RESIZE: frozenset[str] = frozenset({"haiku"})


def supports_live_resize(os_hint: str, name: str = "") -> bool:
    """Whether the guest can follow host window resizes at runtime."""
    return resolve_badge(os_hint, name).id not in GUESTS_WITHOUT_LIVE_RESIZE
