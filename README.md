<div align="center">

<img src="data/icons/hicolor/128x128/apps/io.github.rramirezacosta.runciter.png" alt="Runciter icon" width="112" height="112" />

# Runciter

**A clean, modern virtual machine manager for Linux.**
Built with Python, GTK4 & libadwaita — driving QEMU directly, with no libvirt.

[![CI](https://github.com/rramirezacosta/runciter/actions/workflows/ci.yml/badge.svg)](https://github.com/rramirezacosta/runciter/actions/workflows/ci.yml)
[![License: GPL-3.0-or-later](https://img.shields.io/badge/license-GPL--3.0--or--later-blue.svg)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776ab.svg)](pyproject.toml)
[![GTK4 + libadwaita](https://img.shields.io/badge/UI-GTK4%20%2F%20libadwaita-4a86cf.svg)](https://gnome.pages.gitlab.gnome.org/libadwaita/)
[![Platform](https://img.shields.io/badge/platform-Linux%20(x86__64%20%7C%20aarch64)-lightgrey.svg)](#installation)

[Features](#features) · [Screenshots](#screenshots) · [Installation](#installation) · [CLI](#cli) · [Architecture](#architecture) · [Development](#development)

<br />

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="data/screenshots/main-dark.png" />
  <source media="(prefers-color-scheme: light)" srcset="data/screenshots/main-light.png" />
  <img alt="Runciter main window showing VM library and Fedora Workstation overview" src="data/screenshots/main-light.png" width="900" />
</picture>

</div>

---

## Why Runciter?

Linux has rock-solid virtualization in KVM and QEMU, yet desktop VM managers often force a choice between sprawling enterprise tooling (`libvirt` XML, system daemons, root permissions) and bare shell scripts.

**Runciter** brings a calm, native GTK4 interface to local virtualization while keeping everything transparent under the hood:

- **Direct QEMU, zero libvirt** — Spawns and controls QEMU processes directly over QMP. No background daemon, no root privileges, and every VM lives in its own folder with a human-readable `vm.toml`.
- **Native GTK4 + libadwaita** — Crisp adaptive light & dark themes, live CPU / memory / storage / network cards, hardware summary pills, and real-time QEMU logs.
- **Embedded GL Console** — Native `libmks` display with VirGL 3D acceleration, keyboard & mouse capture, and a fullscreen top-edge HUD (`F11` / `Ctrl+Alt+F`).
- **One-Click OS Presets** — Curated templates for **Linux**, **FreeBSD**, **Windows 11** *(experimental)*, and **Generic ISO**, plus drag-and-drop ISO and disk image import.
- **Windows 11 Ready (Experimental)** — UEFI with Secure Boot, software vTPM 2.0 (`swtpm`), NVMe + `e1000e` defaults, one-click `virtio-win.iso` driver caching, and opt-in unattended install (`autounattend.xml`).
- **Snapshots & Storage** — Create, restore, and delete `qcow2` internal snapshots, attach existing disks, or move disk images across filesystems.
- **Hibernate to Disk** — Save a VM's memory and device state to disk, exit QEMU, and resume exactly where it left off (requires GL off; the saved state is protected like a disk image).
- **Tuned for Speed** — Auto-selects `io_uring` disk I/O when the kernel allows it (override with `RUNCITER_DISK_AIO`), plus optional huge pages / memory preallocation and per-disk cache modes for guests that need more.
- **Guest Agent & USB** — QEMU guest-agent channel for the guest IP, disk trim and clean shutdown, plus USB passthrough with hotplug while the VM runs.
- **Flexible Guests & Images** — Cross-architecture guests via TCG (`aarch64` on `x86_64` and vice versa), importing `qcow2`/`raw`/`vmdk`/`vdi`/`vhd`/`ova` images, and exporting disks to any of those formats.
- **Flexible Networking** — User-mode NAT with port forwarding, or bridged TAP networking through QEMU's bridge helper.
- **Shared Folders (`virtiofs`)** — Share host directories with guests (read-write or read-only) directly from the UI or CLI.
- **First-Class Headless CLI** — Script every VM lifecycle action with `runciter` on the exact same `asyncio` core engine.

---

## Screenshots

### Welcome & Quick-Start

Drop an `.iso`, `.img`, `.qcow2`, or `.raw` image directly onto the window, pick a preset, and inspect host virtualization capabilities (`KVM`, `UEFI`, `3D GL`) at a glance.

<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="data/screenshots/welcome-dark.png" />
    <source media="(prefers-color-scheme: light)" srcset="data/screenshots/welcome-light.png" />
    <img alt="Runciter welcome screen with quick-start templates and host capability badges" src="data/screenshots/welcome-light.png" width="860" />
  </picture>
</div>

### Guided New VM Wizard

Pick an OS template, attach an installer ISO (or create an empty disk for later), and fine-tune CPU, memory, and storage in three focused steps.

<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="data/screenshots/wizard-dark.png" />
    <source media="(prefers-color-scheme: light)" srcset="data/screenshots/wizard-light.png" />
    <img alt="Runciter New Virtual Machine wizard" src="data/screenshots/wizard-light.png" width="860" />
  </picture>
</div>

<details>
<summary><strong>Compare Light &amp; Dark Themes Side-by-Side</strong></summary>
<br />
<table>
  <tr>
    <th>Light Mode</th>
    <th>Dark Mode</th>
  </tr>
  <tr>
    <td><img src="data/screenshots/main-light.png" alt="Runciter main window in light mode" /></td>
    <td><img src="data/screenshots/main-dark.png" alt="Runciter main window in dark mode" /></td>
  </tr>
  <tr>
    <td><img src="data/screenshots/welcome-light.png" alt="Runciter welcome screen in light mode" /></td>
    <td><img src="data/screenshots/welcome-dark.png" alt="Runciter welcome screen in dark mode" /></td>
  </tr>
</table>
</details>

---

## Installation

### Flatpak (Recommended)

Runciter targets `org.gnome.Platform//51` (`x86_64` and `aarch64`) and bundles QEMU, `libmks`, `virglrenderer`, `libslirp`, and `swtpm`.

```sh
flatpak install flathub org.gnome.Sdk//51 org.gnome.Platform//51
make flatpak-install
make flatpak-run
```

To export a single-file `.flatpak` bundle to `dist/`:

```sh
make flatpak-bundle
```

See [`build-aux/flatpak/README.md`](build-aux/flatpak/README.md) for manifest details.

### AppImage

Build a portable AppImage using Podman or Docker (based on Fedora):

```sh
make appimage
make appimage-verify
./dist/Runciter-*-x86_64.AppImage
```

> **Tip:** If FUSE 2 (`libfuse.so.2`) is not installed on your host, launch with `APPIMAGE_EXTRACT_AND_RUN=1 ./dist/Runciter-*.AppImage`.

See [`build-aux/appimage/README.md`](build-aux/appimage/README.md) for container options and verification details.

### From Source

Requires **Python 3.12+**, **GTK 4.16+**, **libadwaita 1.6+**, **PyGObject**, and **QEMU** (`qemu-system-x86_64` / `qemu-img`).

```sh
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/runciter
```

---

## CLI

Runciter ships a full-featured CLI powered by the same core engine as the desktop app — ideal for headless runs, automation, and SSH workflows.

```sh
# Create a Linux VM with an installer ISO and a shared host directory
runciter create "Fedora Workstation" \
  --preset linux \
  --iso ~/Downloads/Fedora-Workstation.iso \
  --cpus 4 --memory 4096 --disk-size 32 \
  --share ~/Projects:projects

# Create a Windows 11 VM with VirtIO drivers and unattended setup
runciter create "Windows 11" \
  --preset windows11 \
  --iso ~/Downloads/Win11.iso \
  --virtio-drivers --unattended --win-user alice

# Run headless or attach the graphical console
runciter start "Fedora Workstation" --headless
runciter console "Fedora Workstation"
runciter stop "Fedora Workstation"

# Manage internal qcow2 snapshots
runciter snapshot create "Fedora Workstation" clean-install
runciter snapshot list "Fedora Workstation"
runciter snapshot restore "Fedora Workstation" clean-install

# Hibernate a running VM and resume it later
runciter hibernate save "Fedora Workstation"
runciter hibernate status "Fedora Workstation"
runciter hibernate restore "Fedora Workstation"

# Manage shared directories & Windows VirtIO drivers
runciter share list "Fedora Workstation"
runciter drivers status
```

Run `runciter --help` for the complete list of subcommands and flags.

---

## Architecture

Runciter enforces a strict separation between its virtualization engine and its user interface:

```text
src/runciter/
├── core/          # Pure Python + asyncio (zero GTK imports, mypy --strict)
│   ├── manager.py     # VM lifecycle & QMP orchestration
│   ├── qemu_args.py   # Deterministic QEMU command-line builder
│   ├── presets.py     # Linux, FreeBSD, Windows 11, and Generic templates
│   ├── storage.py     # qcow2 creation, snapshots, disk move/import
│   ├── virtiofs.py    # Host-to-guest shared directory daemon management
│   ├── secureboot.py  # UEFI Secure Boot & Microsoft CA enrollment
│   └── unattend.py    # Windows autounattend.xml ISO generator
├── ui/            # GTK4 + libadwaita desktop shell & libmks console
└── cli.py         # Headless CLI running directly on runciter.core
```

For deeper implementation details, see [`docs/DEV_NOTES.md`](docs/DEV_NOTES.md) and [`docs/phase0/FINDINGS.md`](docs/phase0/FINDINGS.md).

---

## Development

```sh
make check          # Run ruff lint, format check, mypy (core/), and pytest
make test           # Run pytest suite
make lint           # Run ruff linter
make typecheck      # Run mypy --strict on src/runciter/core
make translations   # Compile gettext po/*.po catalogs
```

App ID: `io.github.rramirezacosta.runciter`

---

## License

Runciter is free software released under the **GNU General Public License v3.0 or later** ([`LICENSE`](LICENSE)).
