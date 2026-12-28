"""Host capability probes and firmware/QEMU discovery."""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

ARCH_ALIASES = {
    "x86_64": "x86_64",
    "amd64": "x86_64",
    "aarch64": "aarch64",
    "arm64": "aarch64",
}

QEMU_BINARIES = {"x86_64": "qemu-system-x86_64", "aarch64": "qemu-system-aarch64"}


def host_arch() -> str:
    """The native guest architecture for this host."""
    return ARCH_ALIASES.get(platform.machine().lower(), "x86_64")


def is_native_arch(arch: str) -> bool:
    """True when `arch` matches this host (so KVM can accelerate it)."""
    return arch == host_arch()


def host_cpu_count() -> int:
    """Number of logical CPUs on this host."""
    return max(1, os.cpu_count() or 1)


def host_memory_mb() -> int:
    """Total physical memory on this host in MiB."""
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
        if pages > 0 and page_size > 0:
            return max(512, int(pages * page_size // (1024 * 1024)))
    except (ValueError, OSError, AttributeError):
        pass
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                kb = int(line.split()[1])
                return max(512, kb // 1024)
    except (OSError, ValueError, IndexError):
        pass
    return 8192


def kvm_available() -> bool:
    kvm = Path("/dev/kvm")
    return kvm.exists() and os.access(kvm, os.R_OK | os.W_OK)


def gl_available() -> bool:
    """True when a DRM render node we can open exists (needed for GL scanout)."""
    nodes = sorted(Path("/dev/dri").glob("renderD*"))
    return any(os.access(node, os.R_OK | os.W_OK) for node in nodes)


def process_render_node(pid: int, proc: Path = Path("/proc")) -> str | None:
    """The DRM render node `pid` has open, if any (most-opened node wins)."""
    try:
        entries = list((proc / str(pid) / "fd").iterdir())
    except OSError:
        return None
    counts: dict[str, int] = {}
    for entry in entries:
        try:
            target = os.readlink(entry)
        except OSError:
            continue
        name = Path(target).name
        if target.startswith("/dev/dri/") and name.startswith("renderD"):
            counts[name] = counts.get(name, 0) + 1
    if not counts:
        return None
    best = max(sorted(counts), key=lambda name: counts[name])
    return f"/dev/dri/{best}"


def display_render_node(sysfs: Path = Path("/sys/class/drm")) -> str | None:
    """Render node of the GPU driving a connected display connector."""
    try:
        entries = sorted(sysfs.iterdir())
    except OSError:
        return None
    connected: set[str] = set()
    for entry in entries:
        match = re.match(r"card(\d+)-", entry.name)
        if match is None:
            continue
        try:
            status = (entry / "status").read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if status == "connected":
            connected.add(f"card{match.group(1)}")
    nodes = sorted(sysfs.glob("renderD*"))
    for card in sorted(connected):
        device = (sysfs / card / "device").resolve()
        for node in nodes:
            if (node / "device").resolve() == device:
                return f"/dev/dri/{node.name}"
    return None


def gl_render_node() -> str | None:
    """Render node QEMU should use for GL so its DMA-BUFs match GTK's GPU.

    QEMU and GTK can end up on different GPUs (common on hybrid laptops with
    an iGPU + dGPU). Importing a DMA-BUF across GPUs yields garbled console
    frames because the buffer carries the exporting GPU's tiling modifiers.
    GTK opens the render node of the GPU it renders with, so prefer that one,
    falling back to the GPU driving a connected display when no GL context
    exists yet (pure CLI use).
    """
    node = process_render_node(os.getpid())
    if node is not None and Path(node).exists():
        return node
    return display_render_node()


def _io_uring_disabled() -> int | None:
    """Value of `/proc/sys/kernel/io_uring_disabled`, or None when not readable."""
    try:
        raw = Path("/proc/sys/kernel/io_uring_disabled").read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        return int(raw.strip())
    except ValueError:
        return None


def io_uring_available() -> bool:
    """True when the kernel can service unprivileged io_uring requests.

    io_uring needs Linux >= 5.1. Since 6.6 the kernel exposes
    `/proc/sys/kernel/io_uring_disabled`: 0 = enabled, 1 = disabled for
    unprivileged processes, 2 = disabled entirely.
    """
    match = re.match(r"^(\d+)\.(\d+)", platform.release())
    if match is None:
        return False
    if (int(match.group(1)), int(match.group(2))) < (5, 1):
        return False
    return _io_uring_disabled() in (None, 0)


def preferred_disk_aio() -> str:
    """Best QEMU disk aio mode for this host ("io_uring" or "threads")."""
    override = os.environ.get("RUNCITER_DISK_AIO", "").strip()
    if override in ("threads", "native", "io_uring"):
        return override
    return "io_uring" if io_uring_available() else "threads"


def parse_hugepages_free_mb(meminfo: str) -> int:
    """Free hugepage memory in MiB from `/proc/meminfo` contents."""
    values: dict[str, int] = {}
    for raw in meminfo.splitlines():
        key, sep, rest = raw.partition(":")
        if not sep or key not in ("HugePages_Free", "Hugepagesize"):
            continue
        parts = rest.split()
        if parts:
            try:
                values[key] = int(parts[0])
            except ValueError:
                continue
    return values.get("HugePages_Free", 0) * values.get("Hugepagesize", 0) // 1024


def hugepages_free_mb() -> int:
    """Free hugepage memory on this host in MiB (0 when none is reserved)."""
    try:
        meminfo = Path("/proc/meminfo").read_text(encoding="utf-8")
    except OSError:
        return 0
    return parse_hugepages_free_mb(meminfo)


@dataclass(frozen=True, slots=True)
class Firmware:
    """edk2 firmware split for QEMU pflash: code + a VARS template."""

    code: Path
    vars_template: Path | None = None
    secure_boot: bool = False

    @property
    def needs_pflash(self) -> bool:
        return self.vars_template is not None


def find_qemu_binary(arch: str, *, qemu_dir: str | os.PathLike[str] | None = None) -> str | None:
    """Locate a QEMU system binary (env override, explicit dir, then PATH)."""
    name = QEMU_BINARIES.get(arch)
    if name is None:
        return None
    override_dir = qemu_dir or os.environ.get("RUNCITER_QEMU_DIR")
    if override_dir:
        candidate = Path(override_dir) / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return shutil.which(name)


def find_qemu_img(*, qemu_dir: str | os.PathLike[str] | None = None) -> str | None:
    override_dir = qemu_dir or os.environ.get("RUNCITER_QEMU_DIR")
    if override_dir:
        candidate = Path(override_dir) / "qemu-img"
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return shutil.which("qemu-img")


_VIRTIOFSD_PATHS = (
    "/app/libexec/virtiofsd",
    "/app/bin/virtiofsd",
    "/usr/libexec/virtiofsd",
    "/usr/lib/virtiofsd",
    "/usr/lib/qemu/virtiofsd",
)


def find_virtiofsd(*, binary: str | os.PathLike[str] | None = None) -> str | None:
    """Locate the `virtiofsd` binary (explicit arg, env override, standard paths, PATH)."""
    override = binary or os.environ.get("RUNCITER_VIRTIOFSD")
    if override:
        candidate = Path(override)
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
        found = shutil.which(str(override))
        if found:
            return found
        return None
    for raw in _VIRTIOFSD_PATHS:
        candidate = Path(raw)
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return shutil.which("virtiofsd")


_QEMU_BRIDGE_HELPERS = (
    "/app/libexec/qemu-bridge-helper",
    "/usr/libexec/qemu-bridge-helper",
    "/usr/lib/qemu/qemu-bridge-helper",
    "/usr/local/libexec/qemu-bridge-helper",
)


def find_qemu_bridge_helper() -> str | None:
    """Locate QEMU's setuid bridge helper (needed for bridged networking)."""
    override = os.environ.get("RUNCITER_QEMU_BRIDGE_HELPER", "").strip()
    if override:
        candidate = Path(override)
        return str(candidate) if candidate.is_file() and os.access(candidate, os.X_OK) else None
    for raw in _QEMU_BRIDGE_HELPERS:
        candidate = Path(raw)
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def list_bridge_interfaces(sysfs: Path = Path("/sys/class/net")) -> list[str]:
    """Names of the host's bridge interfaces."""
    bridges: list[str] = []
    try:
        entries = sorted(sysfs.iterdir())
    except OSError:
        return bridges
    for entry in entries:
        if (entry / "bridge").is_dir():
            bridges.append(entry.name)
    return bridges


def _eval_bridge_conf(
    bridge: str, conf: Path, visited: set[Path], decision: bool
) -> bool:
    try:
        resolved = conf.resolve()
    except OSError:
        return decision
    if resolved in visited or len(visited) >= 32:
        return decision
    visited.add(resolved)
    try:
        lines = resolved.read_text(encoding="utf-8").splitlines()
    except OSError:
        return decision
    for raw in lines:
        fields = raw.split("#", 1)[0].split()
        if len(fields) != 2:
            continue
        directive, target = fields
        if directive == "allow" and target in ("all", bridge):
            decision = True
        elif directive == "deny" and target in ("all", bridge):
            decision = False
        elif directive == "include":
            inc_path = Path(target)
            if not inc_path.is_absolute():
                inc_path = resolved.parent / inc_path
            decision = _eval_bridge_conf(bridge, inc_path, visited, decision)
    return decision


def bridge_allowed(bridge: str, conf: Path = Path("/etc/qemu/bridge.conf")) -> bool:
    """True when qemu-bridge-helper's config allows `bridge` (handling allow/deny/include)."""
    return _eval_bridge_conf(bridge, conf, set(), False)


_DISPLAY_CACHE: dict[str, frozenset[str]] = {}
_AUDIO_CACHE: dict[str, frozenset[str]] = {}


def qemu_displays(binary: str | None) -> frozenset[str]:
    """Return the set of display backends supported by `binary` (`-display help`)."""
    if not binary:
        return frozenset()
    cached = _DISPLAY_CACHE.get(binary)
    if cached is not None:
        return cached
    try:
        result = subprocess.run(
            [binary, "-display", "help"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return frozenset()
    parsed = parse_display_help(result.stdout)
    if result.returncode == 0 and parsed:
        _DISPLAY_CACHE[binary] = parsed
    return parsed


def parse_display_help(output: str) -> frozenset[str]:
    """Parse `qemu-system-* -display help` output into backend names."""
    backends: set[str] = set()
    in_list = False
    for raw in output.splitlines():
        line = raw.strip()
        if not in_list:
            if line.lower().startswith("available display backend"):
                in_list = True
            continue
        if not line:
            break
        backends.add(line)
    return frozenset(backends)


def dbus_display_available(arch: str | None = None) -> bool:
    """True when the host QEMU binary supports `-display dbus`."""
    binary = find_qemu_binary(arch or host_arch())
    return "dbus" in qemu_displays(binary)


def qemu_audio_backends(binary: str | None) -> frozenset[str]:
    """Return the set of audio backends supported by `binary` (`-audiodev help`)."""
    if not binary:
        return frozenset()
    cached = _AUDIO_CACHE.get(binary)
    if cached is not None:
        return cached
    try:
        result = subprocess.run(
            [binary, "-audiodev", "help"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return frozenset()
    parsed = parse_audio_help(result.stdout)
    if result.returncode == 0 and parsed:
        _AUDIO_CACHE[binary] = parsed
    return parsed


def parse_audio_help(output: str) -> frozenset[str]:
    """Parse `qemu-system-* -audiodev help` output into driver names."""
    drivers: set[str] = set()
    in_list = False
    for raw in output.splitlines():
        line = raw.strip()
        if not in_list:
            if line.lower().startswith("available audio driver"):
                in_list = True
            continue
        if not line:
            break
        drivers.add(line)
    return frozenset(drivers)


def _pipewire_socket_available() -> bool:
    if os.environ.get("PIPEWIRE_REMOTE", "").strip():
        return True
    runtime = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if not runtime:
        return False
    return (Path(runtime) / "pipewire-0").exists()


def pulse_server_address() -> str | None:
    """Return the PulseAudio server address for QEMU `-audiodev pa,server=...`.

    QEMU's `pa` driver stats `$XDG_RUNTIME_DIR/pulse/pid` when `server` is
    omitted, which fails inside Flatpak (`--socket=pulseaudio`) and on
    PipeWire-Pulse hosts that expose only the `pulse/native` socket.
    """
    server = os.environ.get("PULSE_SERVER", "").strip()
    if server:
        return server
    runtime = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if not runtime:
        return None
    socket_path = Path(runtime) / "pulse" / "native"
    if socket_path.exists():
        return f"unix:{socket_path}"
    return None


def _pulse_socket_available() -> bool:
    return pulse_server_address() is not None


def preferred_audio_backend(binary: str | None) -> str:
    """Choose the best usable QEMU `-audiodev` backend for the current session.

    Inside Flatpak, prefer PulseAudio (`--socket=pulseaudio`, served by PipeWire
    or PulseAudio on the host). Outside Flatpak, prefer native PipeWire when its
    runtime socket is present, then PulseAudio, falling back to `none` when no
    audio server is reachable (e.g. headless/CI environments).
    """
    supported = qemu_audio_backends(binary)
    if not supported:
        return "none"
    in_flatpak = bool(os.environ.get("FLATPAK_ID", "").strip())
    order = ("pa", "pipewire") if in_flatpak else ("pipewire", "pa")
    for backend in order:
        if backend not in supported:
            continue
        if backend == "pipewire" and _pipewire_socket_available():
            return "pipewire"
        if backend == "pa" and _pulse_socket_available():
            return "pa"
    return "none"


_TYPELIB_DIRS = (
    "/app/lib/girepository-1.0",
    "/app/lib64/girepository-1.0",
    "/usr/local/lib64/girepository-1.0",
    "/usr/local/lib/girepository-1.0",
    "/usr/lib64/girepository-1.0",
    "/usr/lib/girepository-1.0",
    "/usr/lib/x86_64-linux-gnu/girepository-1.0",
    "/usr/lib/aarch64-linux-gnu/girepository-1.0",
)


def libmks_available() -> bool:
    """True when `libmks >= 1.0` (with `Mks.DBusTransport`) is installed.

    libmks 0.1.x lacks DRM format modifiers for DMA-BUF scanouts (garbled video
    on tiled GPUs) and uploads CPU scanouts with alpha=0, so we require 1.0+.
    """
    search_dirs: list[Path] = []
    env_dirs = os.environ.get("GI_TYPELIB_PATH", "")
    if env_dirs:
        search_dirs.extend(Path(p) for p in env_dirs.split(os.pathsep) if p)
    search_dirs.extend(Path(p) for p in _TYPELIB_DIRS)
    if not any((directory / "Mks-1.typelib").is_file() for directory in search_dirs):
        return False
    try:
        import gi

        gi.require_version("Mks", "1")
        from gi.repository import Mks
    except (ImportError, ValueError):
        return False
    return hasattr(Mks, "DBusTransport")


# Candidate (code, vars, is_secure_boot) tuples, in preference order per architecture.
_FIRMWARE_CANDIDATES: dict[str, list[tuple[tuple[str, ...], tuple[str, ...], bool]]] = {
    "x86_64": [
        (("OVMF_CODE_4M.secboot.fd",), ("OVMF_VARS_4M.fd",), True),
        (("OVMF_CODE.secboot.fd",), ("OVMF_VARS.fd",), True),
        (("edk2-x86_64-secure-code.fd",), ("edk2-i386-vars.fd",), True),
        (("OVMF_CODE_4M.fd",), ("OVMF_VARS_4M.fd",), False),
        (("OVMF_CODE.fd",), ("OVMF_VARS.fd",), False),
        (("edk2-x86_64-code.fd",), ("edk2-i386-vars.fd",), False),
    ],
    "aarch64": [
        (("AAVMF_CODE.fd",), ("AAVMF_VARS.fd",), False),
        (("QEMU_EFI.fd",), (), False),
        (("edk2-aarch64-code.fd",), ("edk2-arm-vars.fd",), False),
    ],
}

_FIRMWARE_DIRS = {
    "x86_64": (
        "/app/share/qemu",
        "/app/share/edk2/ovmf",
        "/usr/share/edk2/ovmf",
        "/usr/share/OVMF",
        "/usr/share/qemu",
        "/usr/share/edk2/x64",
    ),
    "aarch64": (
        "/app/share/qemu",
        "/app/share/edk2/aarch64",
        "/usr/share/edk2/aarch64",
        "/usr/share/AAVMF",
        "/usr/share/qemu",
    ),
}


def find_firmware(
    arch: str,
    *,
    secure_boot: bool = False,
    search: list[str | os.PathLike[str]] | None = None,
) -> Firmware | None:
    """Find edk2 CODE + VARS files for UEFI boot.

    Search order: explicit `search`, `$RUNCITER_FIRMWARE_DIR`, then the standard
    host and Flatpak locations for the architecture.
    """
    search_dirs: list[Path] = [Path(p) for p in (search or [])]
    override = os.environ.get("RUNCITER_FIRMWARE_DIR")
    if override:
        search_dirs.insert(0, Path(override))
    search_dirs.extend(Path(p) for p in _FIRMWARE_DIRS.get(arch, ()))

    candidates = _FIRMWARE_CANDIDATES.get(arch, [])
    if secure_boot:
        secboot_candidates = [c for c in candidates if c[2]]
        if secboot_candidates:
            # Prefer Secure Boot firmware across all search dirs before any fallback.
            candidates = secboot_candidates
    else:
        # Non-secure-boot first when Secure Boot is not requested.
        candidates = [c for c in candidates if not c[2]] + [c for c in candidates if c[2]]

    existing_dirs: list[Path] = []
    seen: set[Path] = set()
    for directory in search_dirs:
        if directory in seen or not directory.is_dir():
            continue
        seen.add(directory)
        existing_dirs.append(directory)

    # Search directories in priority order (explicit `search` and env override
    # always beat system directories) for each preference tier.
    tiers = (
        [candidates]
        if secure_boot
        else [[c for c in candidates if not c[2]], [c for c in candidates if c[2]]]
    )
    for tier in tiers:
        for directory in existing_dirs:
            for code_names, vars_names, is_secboot in tier:
                code = next((directory / n for n in code_names if (directory / n).is_file()), None)
                if code is None:
                    continue
                vars_template = next(
                    (directory / n for n in vars_names if (directory / n).is_file()), None
                )
                return Firmware(code=code, vars_template=vars_template, secure_boot=is_secboot)
    return None


def prewarm_probes() -> bool:
    """Warm the QEMU probe caches off the UI thread; returns D-Bus display support."""
    binary = find_qemu_binary(host_arch())
    qemu_displays(binary)
    qemu_audio_backends(binary)
    return "dbus" in qemu_displays(binary)


def host_summary() -> dict[str, object]:
    """Small dict of facts the UI shows during onboarding."""
    arch = host_arch()
    qemu = find_qemu_binary(arch)
    return {
        "arch": arch,
        "kvm": kvm_available(),
        "gl": gl_available(),
        "qemu": qemu,
        "qemu_img": find_qemu_img(),
        "virtiofsd": find_virtiofsd(),
        "dbus_display": "dbus" in qemu_displays(qemu),
        "libmks": libmks_available(),
        "firmware": find_firmware(arch),
    }
