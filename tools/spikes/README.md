# Phase 0 spikes

Throwaway prototypes that de-risk the console, the design language and the
packaging before Phase 1. Results are written up in `docs/phase0/FINDINGS.md`.
These are not part of the app build.

## S1 - design prototype (`s1_design/`)

Static GTK4/libadwaita mock of the main window with the Runciter tokens.

```sh
cd tools/spikes/s1_design
python3 main.py                             # interactive
python3 main.py --scheme dark               # dark palette
python3 main.py --vm ubuntu --screenshot /tmp/s1.png
```

Needs GTK 4.16+, libadwaita 1.6+, PyGObject and the Inter font. Screenshots are
rendered offscreen (no compositor screenshot permission needed).

## S2 - console spike (`s2_console/`)

QEMU D-Bus display + libmks via PyGObject in a GTK4 window.

Requires a QEMU built with `--enable-dbus-display` (the distro QEMU may not
have it), libmks 1.0 (git master; 0.1.5 has a CPU-scanout alpha bug) and
libdex, plus the Alpine ISO. The spike expects them under
`$RUNCITER_PHASE0_DIR` (default `/tmp/opencode/runciter-phase0`):

```
install/bin/qemu-system-x86_64   # QEMU with D-Bus display
mks-install/lib64/              # libmks master + typelib
sysroot/usr/lib64/              # libdex + GI typelib of the system libs
iso/alpine-virt-*.iso
```

```sh
cd tools/spikes/s2_console
python3 main.py                                   # GL console
python3 main.py --no-gl                           # CPU scanout fallback
python3 main.py --send '20:root\n' --screenshot-after 24 \
    --screenshot shots/login.png --capture paintable
```

## S3 - Flatpak build (`build-aux/flatpak/`)

See `build-aux/flatpak/README.md`.

## S4 - hibernate-to-disk (`s4_hibernate/`)

QEMU migration-to-file round-trip (save VM state to a file, restore with
`-incoming defer` + `migrate-incoming`). Uses the app's `qemu_args` and
`QmpClient` directly, needs `qemu-system-x86_64`, `qemu-img` and (for the D-Bus
display variants) `dbus-daemon`:

```sh
.venv/bin/python tools/spikes/s4_hibernate/main.py            # all scenarios
.venv/bin/python tools/spikes/s4_hibernate/main.py --tcg      # no KVM
.venv/bin/python tools/spikes/s4_hibernate/main.py --only gl-dbus
```

The script writes `s4_hibernate/RESULTS.md`; the conclusions are in
`docs/phase0/FINDINGS.md`.
