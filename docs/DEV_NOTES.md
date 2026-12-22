# Development notes

Findings and deviations from Phases 1–2 (2026-12-18). Phase 0 spike results
live in `phase0/FINDINGS.md`.

## Environment

- Python 3.15 on the host, PyGObject from the system, GTK 4.24 / libadwaita
  1.10. The project venv is created with `--system-site-packages` so `gi`
  comes from the host.
- `qemu-qmp` and `tomli-w` are the only runtime dependencies (installed from
  PyPI). `qemu.qmp` negotiates QMP capabilities itself on connect; do not send
  `qmp_capabilities` manually.
- The console needs libmks 1.0 (git master) + libdex 1.2 and must call
  `Mks.init()` and `Dex.init()` before use (see `ui/console_window.py`).

## Deviations from the plan

- Per-VM runtime dir is `$XDG_RUNTIME_DIR/runciter/<uuid>/` instead of
  `$XDG_RUNTIME_DIR/<app-id>/<uuid>/`: QMP/serial unix socket paths are limited
  to 108 bytes and long `XDG_RUNTIME_DIR` values (tests, Flatpak) overflowed.
- `vm.toml` has no `size` field for disks; the qcow2 header is the source of
  truth (`storage.qcow2_virtual_size`, `qemu-img info`).
- The settings window is an `Adw.PreferencesDialog` with one page per
  category (General, System, Drives, Network, Display, Snapshots, Logs) and
  instant apply. Fields that need the VM stopped are disabled while it runs,
  with a banner explaining why. Disk bus/boot order/format stay CLI-managed and
  are shown read-only under "Advanced".

## Phase 6 (polish & packaging)

- **Tray**: `ui/tray.py` implements StatusNotifierItem + a minimal
  `com.canonical.dbusmenu` menu. It activates only when an
  `org.kde.StatusNotifierWatcher` owns its name; with a tray, closing the main
  window hides it, without one the quit confirmation runs. GNOME Shell needs
  an AppIndicator extension to host it, so the default path on this host is
  the confirmation dialog.
- **Notifications**: `GNotification` on guest shutdown and VM errors.
  A guest-initiated poweroff is now reported as `STOPPED (guest shut down)`
  instead of an error; only non-zero exits count as crashes.
- **Flatpak**: the manifest also builds libslirp, virglrenderer (plus PyYAML
  for virgl's build), VTE and libmks; QEMU is configured with `--enable-slirp
  --enable-virglrenderer`. Verified inside the sandbox: KVM boot with user
  networking, `-display dbus,gl=on` starts with the GL scanout device, a
  libmks client attaches and receives frames (320 in 20 s), and a UEFI guest
  boots with the edk2 firmware QEMU itself builds (`/app/share/qemu/
  edk2-x86_64-code.fd` + `edk2-i386-vars.fd`).
- **AppStream**: screenshots added under `data/screenshots/` and referenced
  from the metainfo (`appstreamcli validate` passes apart from the expected
  "URL not found yet" warnings until the repo is pushed).
- **CI**: `.github/workflows/ci.yml` runs lint/format/mypy/pytest on pushes
  and PRs; `.github/workflows/release.yml` runs the flatpak-builder job on the
  GNOME 51 container on published releases (or manual dispatch).
- **Secure Boot**: with `secure_boot = true` the engine enrolls Microsoft
  certificates into the per-VM OVMF variable store on first start
  (`core/secureboot.py` writes PK/KEK/db into the authenticated EFI variable
  store and fixes the firmware-volume checksum; certs live in
  `resources/secure-boot/` with a README documenting their sources). Verified:
  OVMF boots the unsigned UEFI shell with an empty store but rejects it with
  "Access Denied -- rejected probably by Secure Boot" once enrolled, and the
  Flatpak VM's nvram.fd contains PK/KEK/db afterwards.
- **vTPM**: `vm.system.tpm` now really works: the engine starts `swtpm
  socket --tpm2` next to QEMU (persistent state in `<vm>/tpm/`, socket in the
  runtime dir), QEMU gets `-tpmdev emulator` + `tpm-crb` (`tpm-tis-device` on
  aarch64), and swtpm is stopped with the VM. libtpms/swtpm are Flatpak
  modules (0.10.2). Verified on the host and inside the Flatpak: the VM boots
  with the TPM device and the state file is created.
- **QA**: `docs/QA.md` is the manual 0.1 checklist.
- Remaining before a real 0.1 release: swtpm (Windows preset), the aarch64
  build, and publishing the OSTree repo/Flathub PR.

## Phase 3/4 polish

- **Console** (`ui/console_window.py`): input grab with Ctrl+Alt release
  (click to re-grab; any forwarded keys are released in the guest so no
  modifier sticks), a transient hint overlay, clipboard sharing through
  `Mks.ClipboardRedirector` (toggle, only when libmks exposes it), a "Fit"
  toggle driving the display's `auto-resize`, and a restart flow on the error
  page when the VM stops or crashes. Guests whose drivers ignore host-side
  resizes (Haiku reads the display size only at boot) can't enable Fit: the
  toggle snaps back and points at the VM's display settings, where the boot
  resolution is configured.
- **Wizard** (`ui/wizard.py`): ISO drag-and-drop, a QEMU command preview on
  the summary page built with the same `qemu_args` code as the engine, and an
  optional "Start the VM after creating it" that opens the console when the
  VM reaches RUNNING.
- Verified with in-app probes on the host and inside the Flatpak (console
  attaches, clipboard redirector is created, grab starts active).

## Testing the UI

- Unit/integration: `pytest` (85 tests). The CLI tests boot a real QEMU with
  KVM when available (TCG otherwise), the QMP tests use TCG, the engine tests
  cover pause/resume, guest-shutdown vs crash classification and re-attaching
  after an app exit, and the UI tests drive the real GTK app on the Broadway
  backend (`gtk4-broadwayd`, no compositor needed).
- Visual review: `tools/capture_window.py out.png [--vm NAME] [--delay N]`
  renders the window offscreen (the session denies compositor screenshots).
  Captures taken in the same main-loop tick as a VM selection can come back
  empty; keep the default delay and select with `--vm` in a prior tick.
- The console window is verified by starting a VM through the UI engine and
  checking that libmks attaches (guest size, keyboard/mouse devices).

## Hibernate to disk (2026-12-22)

- State is QEMU's migration stream: `migrate {"uri": "file:…"}` writes
  `<vm>/hibernate/state.bin.partial` (renamed to `state.bin` on success), and
  restore starts QEMU with `-incoming defer` and issues `migrate-incoming`.
  QEMU 11.1.3 supports the `file:` transport; `exec:cat` is the fallback for
  older builds and is direction-dependent (`>` to save, `<` to load).
- `<vm>/hibernate/manifest.json` records a fingerprint of the hardware-relevant
  `vm.toml` fields, the QEMU version, accel/GL/display, whether the guest was
  paused, and dev/inode/size/mtime stamps for disks, NVRAM, firmware, attached
  media and LUKS key files. Restore refuses when disks/NVRAM/media changed
  (always) or when the config/QEMU version changed (unless `--force`).
- `VmState.HIBERNATED` is durable: `start` is refused until the user restores
  or discards, snapshots and settings edits are locked, and the CLI
  `hibernate save|restore|discard|status` drives the same engine.
- GL/virgl VMs cannot hibernate: QEMU rejects the migration with "virgl is not
  yet migratable" (S4 in `phase0/FINDINGS.md`). The UI refuses with an
  explanation; virtiofs shares, USB passthrough and vTPM are blocked too.
- The state file is guest RAM and can contain secrets: the directory is 0700,
  the file 0600, and the UI warns before saving.

## GL console on multi-GPU hosts (2026-12-22)

- Garbled GL console frames (vertical stripes, mangled glyphs) on a hybrid
  AMD host were a cross-GPU DMA-BUF import: QEMU's virgl context picked the
  iGPU (`renderD129`) while GTK/the compositor rendered on the dGPU
  (`renderD128`), so the scanout carried the exporter's tiling modifiers into
  a different GPU. Verified by capturing the Mks paintable offscreen: CPU
  scanout was pixel-perfect, GL was corrupted, and `-display
  dbus,gl=on,rendernode=/dev/dri/renderD128` made GL match the CPU path.
- `host.gl_render_node()` reads the render node GTK has open from
  `/proc/self/fd` (falling back to the GPU of a connected connector for CLI
  use), and `qemu_args` appends it as `rendernode=` to the D-Bus display when
  GL is on. `blob=on` was not the trigger (corruption reproduces without it).
