# Runciter — Project Plan

A clean, modern virtual machine manager for Linux, built on
**Python + GTK4/libadwaita**, driving **QEMU directly** (no libvirt).

> Product name: **Runciter** · Python package / binary: `runciter` ·
> app ID: `io.github.rramirezacosta.runciter` · 0.1 target: Flatpak on
> `org.gnome.Platform` 51 (x86_64 + aarch64). Decisions recorded in §12.
>
> **Status (2026-12-22):** the implementation is complete through Phase 6.
> This document is the original plan and is kept for its decisions and
> rationale; the README, `docs/DEV_NOTES.md` and `docs/UI_POLISH.md` describe
> the current state, and `docs/QA.md` is the release checklist.

---

## 1. Vision

Make local VMs on Linux feel effortless and visually clear:

- **One window** for the VM library and the selected VM's overview.
- **One button** to run a VM; the console opens in a clean, focused window.
- **Beautiful defaults**: sensible hardware presets, UEFI/virtio by default,
  guided ISO install, no XML, no libvirt, no root.
- **A custom design system** (typography, spacing, radius, color, icons,
  motion) layered on GTK4 + libadwaita, so the app has its own identity rather
  than looking like a stock GNOME utility.

### Non-goals for 0.1

- Still out of scope: macOS guests, live migration, remote viewers (VNC), a
  headless daemon/CLI split, and full SPICE feature parity.
- These were originally listed here as non-goals and have since shipped:
  audio (PipeWire), USB passthrough, shared folders (virtiofs), bridge/TAP
  networking, guest-agent integration, encrypted disks (LUKS), cross-arch
  guests (TCG), image import/export, hibernate-to-disk and the headless CLI.
- The goal remains excellence at the core loop: **create VM → install OS → use
  it → stop it**.

---

## 2. Why this stack

| Concern | Choice | Rationale |
|---|---|---|
| Language | Python 3.12+ | Fastest iteration for a UI/design-heavy app; GTK does rendering and QEMU does virtualization. |
| UI | GTK4 + libadwaita via PyGObject | Native integration (a11y, IME, portals, DND, notifications), mature bindings, good CSS/custom-widget story. |
| Console | QEMU D-Bus display via **libmks** (GObject, PyGObject) | Zero-copy dma-buf into `GdkTexture` with damage tracking; input, cursor, clipboard included. |
| Console fallback | CPU `Scanout`/`Update` from the same D-Bus display (→ `GdkTexture` region updates) | Works for BIOS/UEFI screens, installers and non-GL guests. If libmks proves unworkable, implement the D-Bus display client directly with `Gio` + `Gdk.DmabufTextureBuilder`. |
| VM control | QMP over Unix socket (`python-qemu-qmp` / `qemu.qmp`) | Official QEMU protocol, typed events, pause/stop/stats/snapshots. |
| Packaging | Flatpak for 0.1 (bundling QEMU, edk2 firmware, libmks, swtpm); AppImage as portable secondary target in 0.2 | Flatpak gives sandboxing, portals, runtime/delta updates and Flathub distribution. AppImage gives a single-file, no-sandbox, install-free download later; both share one pinned set of source builds, and 0.1 keeps its staging install relocatable so AppImage lands without rework. |
| Config | TOML per VM (`vm.toml`) + JSON runtime state | Human-readable, diffable, no database dependency. |

**Explicitly not VNC**: VNC is a CPU protocol end-to-end. QEMU's D-Bus display
gives dma-buf scanout for GL guests and CPU scanout as fallback, plus input and
clipboard on one transport (see §6.3).

---

## 3. Architecture

Single-user desktop app. **Engine and UI are separate packages with a hard
rule: `core/` never imports GTK.** The engine runs its asyncio loop on a
dedicated thread and publishes events to the UI through a thread-safe queue
drained by `GLib.idle_add`. This boundary makes the engine testable headlessly
and lets it become a separate daemon (`vmnd`) later without a rewrite.

```
┌──────────────────────────── UI (GTK main thread) ────────────────────────────┐
│ app.py (GtkApplication, actions, accelerators, single-instance)              │
│ ui/main_window.py   ui/wizard.py   ui/console_window.py   ui/settings.py     │
│ ui/widgets/*        resources/style.css, icons, fonts                        │
│ display/mks_view.py (wraps libmks widget)                                    │
└───────────────▲──────────────────────────────────────────────┬───────────────┘
                │ events (queue → GLib.idle_add)                │ commands (async)
┌───────────────┴──────────────── ENGINE (asyncio thread, no GTK) ──────────────┐
│ manager.py  — registry of VmInstance, lifecycle orchestration                │
│ instance.py — state machine, owns QEMU process + QMP client + transports     │
│ qemu_args.py— pure function: VmConfig → argv (golden-tested)                 │
│ qmp.py      — async QMP client (connect, capabilities, cmd, events)          │
│ display.py  — brings up QEMU D-Bus display transport (private bus)           │
│ storage.py  — qemu-img create/resize/info, ISO inspection, snapshots         │
│ network.py  — user-mode NIC + hostfwd rules; bridge (later)                  │
│ stats.py    — 1 Hz sampling: QMP stats + /proc/<pid> RSS → ring buffers      │
│ events.py   — typed events: StateChanged, StatsTick, ConsoleOutput, Error    │
└───────────────▲───────────────────────────────────────────────────────────────┘
                │
      models.py / store.py  — VmConfig, validation, TOML I/O, migrations
```

### 3.1 Engine concurrency model

- One asyncio event loop on a daemon thread started by `app.py`.
- UI submits commands via `asyncio.run_coroutine_threadsafe`; results come back
  through callbacks marshalled with `GLib.idle_add`.
- QMP read loop is a long-lived task per VM; QMP events (`STOP`, `RESET`,
  `SHUTDOWN`, `GUEST_PANICKED`, `BLOCK_IO_ERROR`, …) drive state transitions.
- All QMP commands have timeouts; every subprocess is reaped; no operation may
  block the GTK main thread.
- Engine emits immutable dataclass events; UI rebuilds only affected widgets.

### 3.2 VM state machine

```
STOPPED ──start()──▶ STARTING ──QMP RUNNING──▶ RUNNING ◀──resume()── PAUSED
   ▲                    │                        │           │
   │                    │ error                  │ stop()    │ pause()
   │                    ▼                        ▼           │
   └──── STOPPING ◀── ERROR ◀── fatal      STOPPING ─────────┘
```

- `stop()`: QMP `system_powerdown` → wait (configurable, default 10 s) →
  `quit` → wait 3 s → SIGTERM → wait 2 s → SIGKILL. Never skip the graceful
  path silently; log each step.
- On app start, reconcile `state.json` with reality: live PID + responding QMP
  ⇒ re-attach; stale socket/PID ⇒ mark `STOPPED (unexpected exit)` and surface
  last log lines. (Re-attaching to a still-running QEMU from a previous session
  is best-effort for v1. Closing the main window keeps VMs running when a
  StatusNotifierItem tray host is available; without a tray host, quitting
  prompts and stops running VMs gracefully.)
- `Pause`, `Reset`, `Power cycle` map to `stop`/`cont`/`system_reset`.

---

## 4. Data model & on-disk layout

### 4.1 Paths (XDG; Flatpak maps these under `~/.var/app/io.github.rramirezacosta.runciter/`)

| Purpose | Path |
|---|---|
| Global settings | `$XDG_CONFIG_HOME/<app-id>/settings.toml` |
| VM directory | `$XDG_DATA_HOME/<app-id>/vms/<uuid>/` |
| VM config | `…/vms/<uuid>/vm.toml` |
| Default disks | `…/vms/<uuid>/disks/` (user may choose another path) |
| Per-VM NVRAM | `…/vms/<uuid>/nvram.fd` (copy of the edk2 VARS template: OVMF or AAVMF) |
| QEMU log | `…/vms/<uuid>/logs/qemu.log` (rotation: keep last 1 MB) |
| Runtime | `$XDG_RUNTIME_DIR/runciter/<uuid>/` (`qmp.sock`, `serial.sock`, `pid`; short base name keeps unix socket paths under the 108-byte limit) |
| Runtime state | `…/state.json` (pid, started_at, exit_code, last_error) |
| Cache | `$XDG_CACHE_HOME/<app-id>/` (last console thumbnail, icons) |

Writes are atomic (`tmp` + `rename`). `schema_version` is present from day one;
migrations run on load and a `.bak` is kept before rewriting.

### 4.2 `vm.toml` (illustrative)

```toml
schema_version = 1
id = "6f1c2a9e-…"            # uuid4
name = "Fedora Workstation"
os_hint = "fedora"            # drives icon + preset metadata; free-form
notes = ""
created = "2026-12-17T12:00:00Z"
modified = "2026-12-17T12:05:00Z"

[system]
arch = "x86_64"               # host-matching: "x86_64" | "aarch64"
machine = "q35"               # q35 on x86_64; "virt" on aarch64
firmware = "uefi"             # "bios" | "uefi" (BIOS: x86_64 only)
secure_boot = false           # requires uefi + bundled OVMF vars
tpm = false                   # swtpm-backed TPM 2.0 (Windows 11)

[cpu]
count = 4
model = "host"                # "host" | "max" | explicit model

[memory]
mb = 8192

[display]
gl = "auto"                   # "auto" | "on" | "off"
width = 1920
height = 1080

[power]
shutdown_timeout_s = 10

[[disks]]
id = "d0"
path = "disks/disk0.qcow2"    # relative to VM dir, or absolute
format = "qcow2"
bus = "virtio"                # virtio | nvme | sata
boot_index = 1

[[media]]
id = "cd0"
type = "cdrom"                # cdrom | floppy
path = "/home/me/Downloads/Fedora-Workstation.iso"  # any host path
attached = true

[[nics]]
id = "n0"
mode = "user"                 # user (slirp) | none  (bridge: later)
model = "virtio-net-pci"
mac = "52:54:00:…"

[[nics.hostfwd]]
proto = "tcp"
host_port = 2222
guest_port = 22

[extras]
rng = true                    # virtio-rng from host
balloon = false               # optional; stats read /proc RSS otherwise
```

**Architecture defaults.** Each Flatpak build targets its own host
architecture and bundles the matching QEMU and firmware:

| Host arch | QEMU binary | Machine | Firmware | Display device |
|---|---|---|---|---|
| x86_64 | `qemu-system-x86_64` | `q35` | OVMF (`OVMF_CODE.fd` + VARS) | `virtio-vga-gl` |
| aarch64 | `qemu-system-aarch64` | `virt` | edk2-aarch64 / AAVMF | `virtio-gpu-gl-pci` |

0.1 runs native-architecture guests with KVM. Cross-architecture guests via
TCG (e.g., aarch64 guest on x86_64) are backlog, not 0.1.

Snapshot metadata lives in `snapshots.json` next to `vm.toml` (name, tag,
created, size on disk); the snapshot data itself is inside the qcow2. 0.1
supports stopped-state internal snapshots only.

### 4.3 Generated QEMU command (shape; exact flags verified in Spike S2)

```
qemu-system-x86_64
  -name <name>,process=<slug>
  -machine q35,accel=kvm            # fallback accel=tcg when /dev/kvm unavailable
  -cpu host
  -smp cpus=4
  -m 8192
  -drive if=pflash,format=raw,readonly=on,file=<OVMF_CODE.fd>     # UEFI only
  -drive if=pflash,format=raw,file=<vm>/nvram.fd                  # UEFI only
  -drive if=none,id=d0,format=qcow2,discard=unmap,file=<disk>
  -device virtio-blk-pci,drive=d0,bootindex=1
  -drive if=none,id=cd0,media=cdrom,readonly=on,file=<iso>
  -device ide-cd,drive=cd0
  -device virtio-vga-gl,xres=1920,yres=1080   # or virtio-vga when gl=off
  -display dbus,gl=on,addr=<private-bus-address>
  -device virtio-net-pci,netdev=n0,mac=…
  -netdev user,id=n0,hostfwd=tcp:127.0.0.1:2222-:22
  -device qemu-xhci -device usb-tablet
  -device virtio-rng-pci
  -chardev socket,id=qmp,path=<runtime>/qmp.sock,server=on,wait=off
  -mon chardev=qmp,mode=control
  -chardev socket,id=serial0,path=<runtime>/serial.sock,server=on,wait=off
  -serial chardev:serial0
  -pidfile <runtime>/pid
  -D <vm>/logs/qemu.log
```

Notes:
- `accel=kvm` requires `/dev/kvm`; when missing, show a clear banner and offer
  TCG (slow) explicitly rather than silently.
- Private D-Bus per VM: options to verify in S2 are
  `-display dbus,gl=on,addr=…` or a per-VM `dbus-daemon --session` (or
  `Gio.TestDBus`) whose address is handed to QEMU. Each VM must be isolated so
  multiple consoles never collide.
- GL (`virtio-vga-gl` + `gl=on`) requires a DRM render node; `gl="auto"`
  probes for one and falls back to `virtio-vga`.

---

## 5. UI / UX Specification

### 5.1 Design language ("Visual clarity, Linux plumbing")

- **Typography**: Inter (bundled, OFL) — the closest freely licensable match to
  SF Pro. Scale: 28/22/17/15/13/11 px with tuned weights and tracking.
- **Icons**: custom SVG set drawn in a consistent SF-Symbols-like line style
  (plus a few guest-OS glyphs for Linux distros, Windows, generic ISO). Bundled
  as symbolic + full-color variants for dark/light.
- **Tokens**: one CSS file driven by `@define-color` / CSS custom properties:
  - Spacing: 4 / 8 / 12 / 16 / 24 / 32
  - Radius: 8 (controls) / 12 (cards) / 16 (windows/sheets)
  - Surfaces: `window`, `sidebar`, `card`, `card-hover`, `separator`, `overlay`
  - Accent: default indigo; per-VM color tag from a fixed 8-color palette
  - Shadows: two soft elevations (card, window)
  - Light + dark palettes; `AdwStyleManager` color scheme pinned to the app
    preference (`system | light | dark`), independent of system accent.
- **Motion**: libadwaita spring animations for transitions; status-dot pulse
  while starting; 150–250 ms hover/press transitions; honor
  `gtk-enable-animations=false`.
- **What we accept**: no backdrop blur/vibrancy — use flat or slightly
  translucent surfaces. No SF Symbols. Prefer symbolic window controls in the
  headerbar (native-feeling); revisit only as an explicit design decision.

### 5.2 Screens

**1. Main window — VM library + overview**

```
┌─────────────────┬──────────────────────────────────────────────────────────┐
│ [Search…]       │  ┌────┐  Fedora Workstation                    [ Edit ]  │
│                 │  │icon│  ● Running · 2 vCPU · 8 GB · UEFI                  │
│ ● Fedora Wkstn  │  └────┘                                                   │
│ ○ Ubuntu 24.04  │  [ ■ Stop ]  [ ⏸ Pause ]  [ ⏵ Open Console ]             │
│ ○ Windows 11    │                                                           │
│ ○ Alpine Test   │  ┌── CPU ───────────┐  ┌── Memory ────────┐              │
│                 │  │ 34%  ▁▂▃▅▃▂▁    │  │ 3.1 / 8 GB ▁▂▃▂  │              │
│                 │  └─────────────────┘  └──────────────────┘              │
│                 │  ┌── Storage ───────┐  ┌── Network ───────┐              │
│                 │  │ disk0  12/64 GB  │  │ User · ssh 2222  │              │
│                 │  └─────────────────┘  └──────────────────┘              │
│ [+ New VM]      │  Snapshots · Last screen thumbnail · Logs                 │
└─────────────────┴──────────────────────────────────────────────────────────┘
```

- Sidebar (`AdwOverlaySplitView` on narrow widths): search, VM rows with
  icon/name/status dot/context menu (Start, Pause, Stop, Restart, Show in
  Files, Duplicate, Delete), primary "New VM" button at bottom. Running VMs
  sorted to top; optional "active first" grouping.
- Detail pane: hero header (icon, name, OS/arch/status badges), primary action
  cluster whose main button reflects state (Run / Stop / Resume / Open
  Console), live stat cards (1 Hz sparklines, idle when stopped), storage and
  network summaries, snapshot list, last-frame thumbnail when
  stopped, recent QEMU log lines, and an Edit button opening Settings.
- Empty state: illustration + "Create your first VM" CTA + "Open an existing
  disk" link (v2 import).
- Every state change is reflected in <100 ms via engine events; buttons enter
  pending states during async ops (e.g., "Stopping…").

**2. New VM wizard** (3 steps in a sheet-style `AdwDialog`/wizard)

1. **OS & Installer** — cards for Linux, Windows 11 (experimental), Other; ISO
   picker via file dialog (portal, falling back to the in-process GTK chooser)
   or drop an ISO onto the window; any host path is reachable because the
   Flatpak has `--filesystem=host`. Inspect the ISO for a volume label to
   suggest name/os hint. "Install later" option (blank disk).
2. **Hardware** — name, RAM slider (1 GB–half host RAM), vCPU stepper, disk
   size + location, collapsible "Advanced" (machine/firmware/GL; arch locked to
   host). Presets: *Linux* (UEFI, virtio, 4 GB, 2 vCPU, 32 GB),
   *Windows 11* (experimental: UEFI + Secure Boot + vTPM via bundled swtpm,
   8 GB, 4 vCPU, 64 GB, virtio-win driver hint), *Generic*.
3. **Summary** — human-readable summary + collapsible exact QEMU argv preview
   ("Expert view"), then **Create & Run** (spinner on "Creating disk…",
   progress from qemu-img output where available).

**3. Console window**

- Toolbar: VM name + status pill, actions (Pause, Reset, Fullscreen, Devices
  menu → ISO/Network quick view, Snapshots, Stop), input-capture indicator.
- Console view: aspect-fit, letterboxed, HiDPI-aware, resize-to-fit option,
  black background. Keyboard/mouse captured while focused; **Ctrl+Alt**
  releases input (shown as a transient hint the first time). Clipboard sharing
  toggle (host→guest, guest→host if provided by libmks).
- Pointer: absolute pointer via D-Bus display/libmks and `usb-tablet` fallback.
  Relative-pointer/game mode is a later enhancement.
- Graceful handling of guest shutdown, QEMU crash (show log tail + Restart),
  pause overlay, non-GL CPU scanout (identical UX).
- Window opens on first frame; title reflects state; closing the console
  window never stops the VM.

**4. Settings window** (macOS System Settings-like; instant apply)

- Categories: General, System, Drives, Network, Display, Sharing, Snapshots,
  Logs. Centered grouped-card pages, segmented or sidebar navigation.
- Editable only while stopped; when running, a non-intrusive banner explains
  "Shut down to edit" and controls are disabled (live-editable fields, if any,
  are flagged in the model).
- Drives: add disk / attach ISO / detach / delete disk (destructive confirm),
  grow qcow2 disk, per-disk usage bar.
- Network: mode (User, None), host port-forwarding table (add/remove rows with
  validation: port range, duplicates), MAC regenerate.
- Snapshots: list with create (name), restore, delete of qcow2 internal
  snapshots. In 0.1 this is only available while the VM is stopped; the page
  shows a banner explaining why when running.
- Logs: tail of `qemu.log` with copy button.

**5. App-level chrome**

- Header bar: title, search toggle (Ctrl+F), primary "New VM" action, app menu
  (About, Keyboard Shortcuts, Logs folder, Quit).
- Shortcuts: `Ctrl+N` new, `Ctrl+R` run/stop selected, `Ctrl+O` open console,
  `Ctrl+F` search, `Delete` delete (with confirm), `F11` fullscreen console,
  `Ctrl+Alt` release input.
- Tray & background (0.1 scope): StatusNotifierItem via Gio D-Bus while VMs
  are running, so closing the main window keeps them alive in the background;
  notifications on guest shutdown/crash via `GNotification`. Tray menu:
  Show Runciter, running VMs (open console), Stop All, Quit. If the session has
  no StatusNotifierItem host, closing/quitting shows a confirmation and
  gracefully stops running VMs.
- Accessibility: labels/roles on custom widgets, logical focus order, not
  relying on color alone, tested with Orca basics.
- Window sizing: min 920×600; sidebar collapses on narrow widths; settings min
  760×560.

### 5.3 Custom widgets to build (and keep)

1. `VmRow` (sidebar) and `VmHeader` (hero)
2. `StatsCard` + `Sparkline` (custom `snapshot()` drawing, ring buffer input)
3. `UsageBar` / `SegmentedControl` (pill toggle, e.g., User / Bridged)
4. `SettingGroup`/`SettingRow` cards (thin styling wrapper)
5. `ConsoleView` (libmks display + key/mouse/scale handling)
6. `WizardPage` scaffold, `StatusPill`, `IconTile`

Everything else uses stock GTK4/libadwaita widgets with app CSS.

---

## 6. Console: the critical path

### 6.1 Primary: libmks (QEMU D-Bus display)

- QEMU is launched with `-display dbus,gl=on,addr=…` and `virtio-vga-gl`.
- libmks (`MksDisplay`, `MksKeyboard`, `MksMouse`, clipboard classes) is loaded
  via PyGObject (`Mks 1` typelib) — verify availability in Spike S2.
- libmks imports `ScanoutDMABUF` dma-bufs straight into `GdkTexture` (with
  damage regions) and handles the CPU `Scanout`/`Update` path for non-GL
  guests, cursors, and input injection.
- Known state (Dec 2026): libmks is 1.0.alpha; used by the GTK4 rewrite of
  Boxes (beta). High-refresh sync/damage improvements (Hergert's DMABUF3 +
  frame-rate patches for QEMU/libmks) are not upstream in QEMU yet. We target
  60 fps 2D desktop as the acceptance bar and vendor/patch only if needed.

### 6.2 Fallback: own D-Bus display client

If PyGObject + libmks integration is blocked (typelib issues, API gaps), write
a minimal D-Bus display client in Python:

- `Gio.DBusConnection` to the VM's private bus; implement
  `org.qemu.Display1.Listener` (`Scanout`, `Update`, `ScanoutDMABUF`,
  `UpdateDMABUF`, `CursorDefine`, `Disable`) and call Console `Register`.
- Build textures with `Gdk.DmabufTextureBuilder` (GTK ≥ 4.14, available in
  gtk4-rs and PyGObject) and `Gdk.MemoryTexture`/region updates for CPU frames.
- Inject keyboard/mouse via `org.qemu.Display1.Keyboard` / `Mouse` and read
  clipboard via the Clipboard interface.

Scoped as ~600–900 LOC; only pursued if libmks fails S2.

### 6.3 Explicit fallbacks and degradation

- No render node / `gl="off"`: `virtio-vga` → 2D path → CPU scanout (fine for
  desktops, not for video/3D).
- `/dev/kvm` absent (e.g., nested VM without virtualization): clear banner,
  offer TCG.
- No dma-buf support on the platform (old driver): libmks still works via CPU
  path.
- Never spawn an external viewer dependency in 0.1 (can be added as a debug
  option).

---

## 7. Packaging & distribution

**0.1 ships as Flatpak only.** AppImage is the portable secondary target for
**0.2**. Both share one set of pinned builds (QEMU, edk2 firmware, libmks,
swtpm), and the 0.1 Flatpak build installs those into a relocatable staging
tree so the AppImage build can reuse them unchanged.

- **Flatpak — 0.1.** Sandboxed, portal-integrated, runtime-managed, delta
  updates, Flathub distribution.
- **AppImage — 0.2 (portable secondary).** Single-file download, no sandbox,
  no installation, works on distros without Flatpak.

### 7.1 Flatpak (0.1)

Runtime: `org.gnome.Platform` `51` (GNOME 51; `org.gnome.Sdk//51` for the
build), on **x86_64 and aarch64**. Pin once and test runtime upgrades. Bundled
modules:

- **QEMU** built as a Flatpak module, prefix `/app`, per host architecture:
  - x86_64 build: `x86_64-softmmu` + `qemu-img`.
  - aarch64 build: `aarch64-softmmu` + `qemu-img`.
  - GL/GBM enabled, PipeWire disabled for 0.1, no SDL/GTK/SPICE to keep it
    small; KVM + virgl/GBM for dma-buf; keep the install relocatable.
- **edk2 firmware** + VARS template: OVMF for x86_64, edk2-aarch64/AAVMF for
  aarch64.
- **libmks** built from source (LGPL-2.1+, dynamically linked).
- **swtpm** bundled for the experimental Windows 11 preset (vTPM 2.0).
- Pure-Python deps (`qemu-qmp`, `tomli-w`, …) vendored into `/app`.

Sandbox permissions (finish args):

- `--share=network`, `--socket=wayland`, `--socket=fallback-x11`,
  `--device=dri`, `--device=kvm` (fall back to `--device=all` on older Flatpak
  if required), **`--filesystem=host`** — decided: disks and ISOs may live at
  any host path, so no managed-storage restriction. File dialogs use the portal
  when available (GTK falls back to its in-process chooser otherwise).
  Session-bus access as needed for tray/notifications. Audio
  (`--socket=pipewire`) deferred.

### 7.2 AppImage (0.2, portable secondary)

> Deferred to 0.2 by decision. The 0.1 Flatpak build must not bake in paths
> that would block this; see the relocatable staging-tree note in §7.3.
> Delivery: plain `.AppImage` release downloads (no AppImageUpdate/zsync in
> 0.2). Build base: Debian 12 container (or Ubuntu 22.04).

A self-contained AppDir: Python runtime + app + PyGObject + GTK4/libadwaita +
libmks + QEMU + qemu-img + edk2 firmware (OVMF / AAVMF) + swtpm + typelibs,
schemas, firmware, icons, fonts. Runs as a normal user with no sandbox, so
`/dev/kvm`, `/dev/dri/*`, arbitrary disk and ISO paths, and the host session
D-Bus work directly — KVM access follows the host's normal `/dev/kvm` permissions (usually
`kvm` group / udev ACL), with an in-app hint if unavailable.

Key constraints and how we handle them:

- **glibc baseline.** Build the entire AppDir in an old, still-supported base
  (Debian 12 bookworm, glibc 2.36; or Ubuntu 22.04). QEMU, libmks and the
  Python app must all be compiled in that environment — no Fedora-built
  binaries. Use `appimage-builder` (apt-based) or a Debian container with a
  build script + `appimagetool`; both are reproducible in CI.
- **Bundle GTK, not drivers.** Bundle GTK4, libadwaita, GLib, Pango, Cairo,
  GdkPixbuf, typelibs, GI repository, GSettings schemas, Python + stdlib +
  site-packages, fontconfig config + bundled Inter. **Exclude** `libGL*`,
  `libEGL*`, `libgbm`, `libdrm`, Mesa/Vulkan drivers and (unless needed)
  `libstdc++`/`libgcc_s`, so the host GPU stack is used for GTK's GL renderer
  and QEMU's dma-buf/EGL path.
- **Environment.** `AppRun` sets `LD_LIBRARY_PATH` (AppDir libs with host
  fallback), `GI_TYPELIB_PATH`, `XDG_DATA_DIRS`, `GSETTINGS_SCHEMA_DIR`,
  `PYTHONHOME`/`PYTHONPATH`, `PATH` (bundled `qemu-system-<arch>`, `qemu-img`,
  `dbus-daemon`). The engine explicitly passes `-L $APPDIR/usr/share/qemu` and
  firmware paths; never rely on compile-time prefixes.
- **Private D-Bus for the QEMU display.** Bundle `dbus-daemon` and start a
  per-VM private session bus from the bundled binary — same mechanism as the
  Flatpak build, different path.
- **Desktop integration.** Ship `.desktop`, icons, AppStream metainfo and MIME
  XML in the AppDir; optional `AppImageLauncher`/`appimaged` support for menu
  integration. No portal dependency: `GtkFileDialog` falls back to the
  in-process chooser; notifications and tray use the host session bus directly.
- **FUSE caveat.** Type-2 AppImages need FUSE 2 at runtime, which many modern
  distros no longer install by default. Document `APPIMAGE_EXTRACT_AND_RUN=1`
  as the fallback (and use it in desktop-integration hints); also publish the
  raw AppDir tarball as a last resort.
- **Updates (decided: plain release downloads).** Each release publishes the
  `.AppImage` as a release asset; no `AppImageUpdate`/zsync metadata in 0.2.
  Size (~100–200 MB) is larger than Flatpak's shared runtime, acceptable for a
  VM manager.
- **CI (from 0.2):** build in the Debian 12 container, produce the `.AppImage`,
  run the smoke test (app starts, creates a TCG VM, bundled QEMU runs, stops
  cleanly) on Fedora + Debian/Ubuntu runners.

### 7.3 Shared build inputs & release engineering

- One pinned version set (QEMU, libmks, edk2 firmware, swtpm, runtime) consumed
  by both `build-aux/flatpak/` and (from 0.2) `build-aux/appimage/`; a version
  bump touches both. Flatpak module builds must install into a relocatable
  staging tree — no absolute `/app` paths baked into firmware lookup; the
  engine passes `-L` and firmware paths explicitly.
- `flatpak-builder` manifest in `build-aux/flatpak/`, pinned module commits,
  shared-modules for QEMU build deps; builds for x86_64 and aarch64.
- AppImage build script/container, `AppRun`, exclusion list and desktop files
  in `build-aux/appimage/` (created in 0.2).
- CI (GitHub Actions or GitLab CI): lint/type/test on Python; build the Flatpak
  for x86_64 and aarch64; smoke-test app startup under `xvfb`; publish
  `.flatpak` bundles to a self-hosted OSTree repo for nightlies; Flathub
  submission when ready (screenshots via AppStream metainfo, `.desktop`,
  icons, release notes). From 0.2, the same workflow builds the AppImage and
  attaches it to the release.
- Versioning: `0.x.y` SemVer; config `schema_version` independent of app
  version.

---

## 8. Testing strategy

- **Unit (fast, no display, ~most of the suite)**
  - `qemu_args`: golden-argv tests per preset (Linux BIOS/UEFI, Windows 11
    with TPM/Secure Boot, GL on/off, port forwards, multiple disks); escaping
    and path edge cases.
  - `models`/`store`: validation rules, TOML round-trip, schema migration,
    atomic write, corrupt-file recovery.
  - State machine: scripted fake QMP transport covering every transition,
    timeouts, QEMU crash, early exit, shutdown races.
  - Stats parsing and sparkline downsampling; hostfwd parser/validator.
- **Integration (Linux, CI-friendly)**
  - Launch real QEMU (TCG allowed) with a tiny direct-kernel test payload or
    Alpine ISO, drive QMP: start → query-status → pause → cont → quit;
    verify serial log, QMP events, pid/socket cleanup.
  - Snapshot create/restore/delete on a qcow2 in TCG mode.
  - Display integration can be tested headless where possible (D-Bus display
    listener receives a scanout); GUI needs a real/headless compositor.
- **Package smoke**
  - Flatpak builds (x86_64 and aarch64) start under `xvfb`, launch a TCG VM
    using the bundled QEMU/QMP, and stop cleanly.
  - From 0.2: the AppImage gets the same smoke test plus `ldd`/AppDir
    inspection for leaked GPU/driver libs and missing typelibs.
- **UI**
  - Design-token/CSS regression via screenshots in the visual spike and on
    release candidates (manual or scripted under a compositor).
  - Manual QA checklist per release (create/install/boot/console input/
    clipboard/pause/reset/stop/force-quit/reattach/snapshot/delete).
- **Coverage target**: ≥ 80 % on `core/`; all bug fixes add a failing test
  where feasible.

---

## 9. Milestones & timeline

Estimates assume one developer working full-time; adjust proportionally.
Total to 0.1: **~9–12 weeks**.

| Phase | Duration | Scope | Exit criteria |
|---|---|---|---|
| **0. Spikes** | 1–2 wk | **S1** static GTK4 design prototype (main window, tokens, dark/light, fonts/icons). **S2** libmks in Python + QEMU D-Bus display: boot Linux ISO with `virtio-vga-gl`, see frames, type, mouse, clipboard; verify private-bus isolation for 2 VMs; measure 1080p fps; verify CPU-scanout fallback. **S3** Flatpak build of QEMU + libmks + OVMF + skeleton app; KVM + dma-buf work in sandbox. | S1 achieves a clean, cohesive custom GTK4 design; S2 shows ≥ 30 fps GL guest, fallback works, or triggers own-client decision; S3 boots a VM from the Flatpak. |
| **1. Core engine + CLI** | 1–2 wk | Models, store, `qemu_args`, QMP client, state machine, launcher, serial/log, stats, events; `python -m runciter.cli` (create/start/stop/status/snapshot) using TCG/KVM. Unit tests. | Create + install + boot + stop a VM entirely from CLI. |
| **2. Main window shell** | 1–2 wk | GtkApplication, actions/accelerators, main window layout, sidebar list, detail overview, stat cards, empty state, create/delete/duplicate/rename, lifecycle buttons wired to engine with pending/error states. | Manage VM lifecycle from the GUI; state changes reflect live. |
| **3. New VM wizard** | 1 wk | 3-step wizard, presets, ISO picker (portal) + drag-drop, disk creation, argv preview, Create & Run. | Create a VM in < 1 minute and land in the console on first boot. |
| **4. Console window** | 1–2 wk | libmks integration, aspect fit, HiDPI, input capture/release, clipboard, toolbar actions, pause/fullscreen, crash/shutdown UX. | Install a distro end-to-end using only the mouse/keyboard in the console. |
| **5. Settings, drives, network, snapshots** | 1–2 wk | Settings window with categories, instant apply, stopped-only editing; disk add/grow/remove; ISO attach; hostfwd table; GL/firmware/Secure Boot/vTPM options; stopped-state snapshots create/restore/delete (disabled while running). | Every field in `vm.toml` editable in-app or deliberately marked advanced/CLI; snapshot round-trip works on a stopped VM. |
| **6. Polish, packaging & 0.1** | 1–2 wk | Design pass (motion, spacing, dark/light, empty/error states), first-run KVM onboarding, log viewer, tray (StatusNotifierItem) + notifications, Flatpak refinements for x86_64 + aarch64, AppStream, icons, CI, release notes, QA checklist. | Flatpak 0.1 published (self-hosted repo + Flathub PR) for x86_64 and aarch64; fresh install → create → install → use → stop with no console errors. |

**0.2 (next, ~1–2 weeks):** AppImage target (Debian 12 base container, `AppRun`,
exclude list, FUSE fallback docs, plain release downloads), starting with the
0.2 backlog items below.

### 0.1 "definition of done"

- Fresh Flatpak install opens in < 2 s with an empty state and creates a VM
  from an ISO in under a minute.
- Linux guest installs and runs with GL-enabled zero-copy console; non-GL
  guests display via CPU scanout without user intervention.
- Start / pause / resume / graceful stop / force stop / reset are reliable and
  never lose data silently; unexpected QEMU exits are surfaced with logs.
- Tray/background behavior works as specified: with a StatusNotifierItem host,
  closing the main window keeps VMs running and the tray menu drives them;
  without one, quitting prompts and stops running VMs gracefully; guest
  shutdown/crash notifications work.
- Stopped-state snapshot create/restore/delete works from the UI; the controls
  are disabled with a clear explanation while the VM is running.
- The Windows 11 preset exists (UEFI, Secure Boot, vTPM via bundled swtpm) and
  is visibly labelled experimental; Linux guests are the supported path.
- Config round-trips, migrations exist, atomic writes; crash leaves no
  half-written files.
- No root required. No network connection required. No telemetry.
- UI matches the design tokens in both themes; keyboard-only operation works
  for the main flows; Orca can read primary controls.
- Built and smoke-tested on both x86_64 and aarch64 (native-architecture guests
  with KVM; TCG allowed in CI).

### Backlog after 0.1 (0.2 first, then priority order)

Status markers reflect what already shipped by 2026-12-22.

1. **AppImage target** ✅ (portable secondary; plain release downloads).
2. **Guest-agent integration** ✅ (IP address, graceful shutdown, disk trim; hint/ISO download).
3. **Cross-architecture guests via TCG** ✅ (aarch64 guest on x86_64 and vice versa).
4. **Bridge networking** ✅ (via QEMU's bridge helper; no Polkit helper needed).
5. **Audio (PipeWire)** ✅ and **shared folders (virtiofs)** ✅.
6. **USB passthrough/hotplug** ✅ (`--device=usb` permissions); usbredir ◻.
7. ◻ External/live snapshots via QMP block jobs; snapshot tree UI.
8. **Import existing images; export/compact disks** ✅.
9. ◻ Daemon split (`vmnd` + UI client) with D-Bus API and autostart VMs.
10. ◻ Relative-pointer / game mode, external viewer option for headless runs.
11. **Disk encryption (LUKS)** ✅; ◻ VM templates and AppImageUpdate/zsync.

---

## 10. Risks & mitigations

| Risk | Impact | Likelihood | Mitigation |
|---|---|---|---|
| libmks is alpha; PyGObject binding gaps | Console blocked | Medium | Spike S2 first; fallback own D-Bus client with `Gdk.DmabufTextureBuilder`; pin/vendor libmks; Boxes uses it too, so upstream fixes are likely to land. |
| QEMU dma-buf sync/damage patches not upstream | Tearing/perf at high fps | Medium | Target 60 fps 2D; vendor-patch QEMU+libmks in Flatpak if needed; track upstream. |
| Flatpak sandbox blocks KVM/dri/dbus paths | App unusable in Flatpak | Medium | Spike S3; known finish-args; validate on Fedora + Ubuntu + one immutable distro; CI smoke. |
| Styling fights libadwaita across runtime upgrades | Look drifts | Medium | Pin runtime in manifest; keep token CSS in one file; visual regression screenshots; limit overrides; upgrade as an explicit task. |
| Python asyncio/GLib integration bugs | Frozen UI, races | Medium | Hard engine/UI boundary (no GTK in core); dedicated engine thread; timeouts on every op; tests around state machine. |
| Config/state corruption or data loss | User trust | Low–Medium | Atomic writes, backups pre-migration, state reconciliation; graceful stop chain; destructive actions require confirmation and never touch disks otherwise. |
| ISO/OS presets wrong (e.g., Windows 11 needs TPM/Secure Boot) | Bad first-run | Medium | Seal presets behind tests and real installs during Phase 4/5; ship Linux-first, label Windows support "experimental" until verified; swtpm is bundled so the preset has a working vTPM. |
| aarch64 host gaps (libmks, virgl, swtpm build) | Broken or untested aarch64 build | Medium | CI builds both arches; smoke tests on x86_64 and aarch64 runners; aarch64 release blocked only if the smoke test fails, otherwise known issues documented. |
| Scope creep (audio/USB/sharing/daemon) | Slips 0.1 | High | Explicit non-goals (§1); backlog ordered; no new hard deps without plan update. |
| Single maintainer bandwidth | Burnout | Medium | Phases deliver usable increments; if Phase 6 slips, defer notifications/log viewer/animations to 0.1.x before cutting tray or TPM; keep the core loop stable. |
| (0.2) AppImage glibc baseline / build-env drift | AppImage only runs on too-new distros or breaks on older ones | Medium | Build the whole AppDir in a pinned Debian 12 container; CI smoke on Ubuntu 22.04/24.04, Debian 12/13 and Fedora. |
| (0.2) AppImage accidentally bundles GPU/driver libs | GL/dma-buf breakage, black console on some hosts | Medium | Explicit exclusion list (`libGL*`, `libEGL*`, `libgbm`, `libdrm`, Mesa/Vulkan drivers); inspect AppDir in CI; test on Intel/AMD/NVIDIA hosts. |
| (0.2) FUSE 2 missing on modern distros | AppImage fails to launch | Medium | Document `APPIMAGE_EXTRACT_AND_RUN=1`; ship raw AppDir tarball as fallback; test both launch paths. |
| (0.2) Two packaging targets double maintenance | Slow releases | Medium | One pinned version set and shared QEMU/libmks/edk2/swtpm relocatable staging install consumed by both Flatpak and AppImage builds. |

---

## 11. Repository layout & tooling

```
runciter/
├── PLAN.md
├── README.md
├── pyproject.toml               # project metadata, dev deps, tool config (ruff, mypy, pytest)
├── src/runciter/
│   ├── __init__.py
│   ├── __main__.py              # entry point
│   ├── app.py                   # GtkApplication, actions, accelerators
│   ├── cli.py                   # headless engine CLI (also used in tests)
│   ├── core/                    # NO GTK imports; 100% unit-testable
│   │   ├── models.py
│   │   ├── store.py
│   │   ├── presets.py
│   │   ├── qemu_args.py
│   │   ├── qmp.py
│   │   ├── instance.py
│   │   ├── manager.py
│   │   ├── display.py           # VM private bus + QEMU display transport setup
│   │   ├── storage.py           # qemu-img, ISO inspection, snapshots
│   │   ├── network.py
│   │   ├── stats.py
│   │   ├── host.py              # KVM/GL/host capability probes
│   │   └── events.py
│   ├── ui/
│   │   ├── main_window.py
│   │   ├── wizard.py
│   │   ├── console_window.py
│   │   ├── settings_window.py
│   │   ├── onboarding.py
│   │   ├── widgets/
│   │   └── templates/           # .ui (or .blp) files
│   ├── display/                 # libmks wrapper or own D-Bus display client
│   └── resources/               # style.css, icons, fonts, metainfo.xml, .desktop.in
├── build-aux/flatpak/           # manifest, qemu/libmks/edk2/swtpm modules
├── build-aux/appimage/          # (0.2) Debian 12 base build script, AppRun, exclude list, desktop files
├── tests/                       # unit + integration (pytest)
└── tools/                       # spikes, host probe scripts, screenshot harness
```

Conventions:
- Python 3.12+, `ruff` (lint + format), `mypy` strict-ish on `core/`,
  `pytest` + `pytest-asyncio`.
- `core/models.py` uses `@dataclass(slots=True)` + explicit validation; no
  pydantic dependency (keeps Flatpak dependency surface tiny).
- Runtime deps: PyGObject (from runtime), `qemu-qmp`, `tomli-w`; everything
  else stdlib. Dev-only: pytest, ruff, mypy, blueprint-compiler if `.blp`.
- Engine APIs are typed and documented; UI code contains no QEMU knowledge.

---

## 12. Resolved decisions (2026-12-17)

All decisions that blocked Phase 1 are settled:

| # | Decision | Choice |
|---|---|---|
| 1 | Product name | **Runciter** — window title, `.desktop` name; Python package and binary `runciter` |
| 2 | App ID | `io.github.rramirezacosta.runciter` (Flatpak ID; data under `~/.var/app/io.github.rramirezacosta.runciter/`) |
| 3 | Runtime & architectures | `org.gnome.Platform` **51** on **x86_64 and aarch64**; native-arch KVM guests per host; cross-arch TCG in backlog |
| 4 | Windows 11 in 0.1 | Preset shipped and visibly labelled **experimental** (UEFI + Secure Boot + vTPM via bundled swtpm); Linux guests are the supported path |
| 5 | Snapshots in 0.1 | **Stopped-state internal qcow2 snapshots only** (create/restore/delete while the VM is stopped) |
| 6 | Tray & background | **StatusNotifierItem tray if the session provides one**; closing the window keeps VMs running; without a tray host, quit prompts and stops VMs gracefully; notifications on shutdown/crash |
| 7 | File access (Flatpak) | **`--filesystem=host`** — disks and ISOs may live at any host path; managed storage is only the default; portal/GTK file dialogs for picking |
| 8 | Timeline | Solo, full-time; 0.1 target **~9–12 weeks** |
| 9 | AppImage timing | **Deferred to 0.2**; 0.1 packaging stays relocatable so the 0.2 AppImage reuses the same pinned QEMU/edk2/libmks/swtpm staging install |
| 10 | AppImage updates | **Plain `.AppImage` release downloads** (no AppImageUpdate/zsync in 0.2) |

Defaults recorded without needing a decision:

- AppImage build base: Debian 12 container (glibc 2.36), Ubuntu 22.04 as fallback.
- Windows preset: swtpm bundled; Secure Boot via OVMF/AAVMF variables.
- Default theme follows the system with an in-app light/dark override; default
  accent indigo; window controls remain symbolic/GTK-native (not traffic lights).
- Lowest Flatpak version supporting `--device=kvm` is documented during S3;
  `--device=all` is the fallback for older clients.

No open decisions block Phase 1. New decisions that arise later get appended
here with a date.

---

## 13. Immediate next step

Run **Phase 0**:

- **S1**: static design prototype (main window + tokens) — 2–3 days.
- **S2**: libmks via PyGObject + QEMU D-Bus display in a GTK4 window — the
  go/no-go gate for the console (and for libmks vs. own client) — 3–5 days.
- **S3**: Flatpak build of QEMU + libmks + OVMF + skeleton app — 2–3 days.

Everything in Phases 1–2 is low-risk and can start in parallel once S2 shows
frames on screen. AppImage is deferred to 0.2; the S3 Flatpak build should still
install QEMU/edk2/libmks/swtpm into a relocatable staging tree so the 0.2
AppImage build reuses them unchanged.

### Phase 0 results (2026-12-18)

Phase 0 spikes are done; details in `docs/phase0/FINDINGS.md`.

- **S1 done**: token-driven GTK4 prototype of the main window (light/dark,
  Inter, custom Cairo widgets) with an offscreen screenshot harness.
- **S2 done**: QEMU's D-Bus display + libmks via PyGObject shows the Alpine
  guest console and delivers keyboard input. libmks must come from git master
  (0.1.5 has a CPU-scanout alpha bug); `Mks.init()` and `Dex.init()` are
  required. GL/dma-buf mode carries frames but on-screen verification is
  pending; CPU scanout is the verified fallback. The own-display-client
  fallback is not needed for 0.1.
- **S3 done**: the Flatpak (GNOME 51 runtime) builds QEMU + the app skeleton
  and boots a KVM guest from inside the sandbox. virglrenderer, libslirp,
  libmks (needs VTE), edk2, swtpm and the aarch64 build are still to be added
  to the release manifest.

### Phase 1-2 results (2026-12-18)

Core engine, CLI and the GTK app shell are implemented:

- `src/runciter/core/`: models, store (atomic TOML/JSON), presets, pure
  `qemu_args`, QMP client (`qemu-qmp`), private D-Bus display bus, storage
  (`qemu-img`, ISO labels, snapshots), process sampler, `VmInstance` state
  machine and `VmManager`. No GTK imports below `core/`.
- `src/runciter/cli.py`: `create`, `list`, `info`, `start` (foreground,
  `--headless` streams the guest serial console, `--timeout`), `stop`,
  `status`, `delete`, `snapshot create|list|restore|delete`, `console`.
- `src/runciter/ui/`: app shell with actions/accelerators, token-driven CSS
  (light/dark), main window (sidebar + detail overview with live stat cards),
  New VM wizard, console window (libmks), onboarding and a compact edit
  dialog. `tools/capture_window.py` renders windows offscreen to PNG for
  design review.
- Tests: 39 passing (`pytest`), `ruff` clean, `mypy --strict` clean on
  `core/`.
- Deviation: the per-VM runtime dir is `$XDG_RUNTIME_DIR/runciter/<uuid>`
  instead of `<app-id>` to keep unix socket paths short.

Next: Phase 3 (harden the wizard flow and first-boot-to-console path) and
Phase 4 (console polish: input capture/release, clipboard, crash UX).

### Phase 5 results (2026-12-18)

The settings surface is implemented as `Adw.PreferencesDialog` pages
(General, System, Drives, Network, Display, Snapshots, Logs) with instant
apply and stopped-only locking:

- System: firmware (UEFI/BIOS), Secure Boot, vTPM, vCPUs, memory, CPU model,
  shutdown timeout, rng/balloon, read-only arch/machine.
- Drives: add/grow/remove qcow2 disks, attach/change/detach installer ISO,
  read-only advanced disk details.
- Network: adapter mode, MAC regeneration, port-forward add/remove with
  duplicate checks.
- Display: GL mode and console resolution hint.
- Snapshots: create/restore/delete on internal qcow2 snapshots, disabled
  while running.
- Logs: QEMU log viewer, copy and open-folder actions.

Verified with an in-app probe: saving persists to `vm.toml`, adding a disk
creates the qcow2, a duplicate port forward is rejected, and a snapshot
create/restore/delete round-trip leaves no snapshot behind.

### Phase 6 results (2026-12-18)

Polish, packaging and release engineering are in place (details in
`docs/DEV_NOTES.md`, checklist in `docs/QA.md`):

- StatusNotifierItem tray with a dbusmenu context menu (Show, running VMs,
  Stop All, Quit) and quit-confirmation fallback when no tray host exists;
  closing the window hides to the tray when one is available.
- GNotification on guest shutdown and VM errors; guest poweroff is no longer
  reported as a crash.
- Flatpak manifest extended with libslirp and virglrenderer; QEMU builds with
  slirp and virgl. KVM boot with user networking and the GL D-Bus display were
  verified inside the sandbox.
- AppStream screenshots, a CI workflow (lint/mypy/pytest + flatpak build) and
  the manual QA checklist.

The Flatpak now also contains libmks (with VTE), and UEFI firmware is provided
by QEMU's own edk2 build inside the sandbox; the console stack was smoke-tested
end to end there. vTPM support (swtpm) is wired through the engine and packaged, and Secure Boot
key enrollment (Microsoft PK/KEK/db written into the OVMF variable store) is
implemented and verified. Remaining for an actual 0.1 release: the aarch64
build, a Windows 11 install verification, and publishing the OSTree repo /
Flathub PR.
