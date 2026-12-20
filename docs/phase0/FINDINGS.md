# Phase 0 spike findings

Environment: Fedora 45, GNOME Wayland session, AMD Radeon RX 7600 + Cezanne
iGPU, Python 3.15.2, PyGObject 3.58.1, GTK 4.24.2, libadwaita 1.10.0.
Spikes are in `tools/spikes/`; scratch builds live outside the repo.

## S1 — static GTK4 design prototype

Status: **done** (`tools/spikes/s1_design/`).

- A single-file prototype renders the main window (sidebar VM list + detail
  overview) from a token dictionary (`tokens.py`) substituted into
  `style.css.in`, so light and dark share one stylesheet.
- Custom Cairo widgets (sparkline, meter bar, console preview) work fine as
  `Gtk.DrawingArea` subclasses; Adwaita symbolic icons cover the toolbar.
- Inter (and Inter Display) is installed locally and picks up via fontconfig;
  the prototype sets `font-family: "Inter"` in CSS rather than overriding
  `gtk-font-name`.
- `Adw.OverlaySplitView` with a sidebar width fraction of ~0.23 and an
  `Adw.Clamp`-ed detail pane gives a clean, balanced layout at 1240x820; the dark
  palette is a straight token swap.
- Screenshots are captured without the compositor by rendering the widget
  tree offscreen: `Gtk.WidgetPaintable` + `Gtk.Snapshot` +
  `Gsk.Renderer.render_texture()` + `GdkTexture.save_to_png()`. This is the
  screenshot harness for the project (the GNOME Shell Screenshot D-Bus API is
  denied in this session).
- Useful GTK4 details found: `Gtk.Picture.new_for_filename()`, no
  `set_content_width()` on Picture (use `set_size_request`),
  `Adw.OverlaySplitView` has no navigation-gesture setter in 1.10.

## S2 — QEMU D-Bus display + libmks via PyGObject

Status: **done** (`tools/spikes/s2_console/`), console pipeline proven.

### Setup

- Host QEMU 11.1.3 has no D-Bus display backend, so QEMU was rebuilt from the
  11.1.3 tarball with `--enable-dbus-display --enable-opengl
  --enable-virglrenderer --enable-kvm --enable-slirp` (no GTK/SDL/SPICE/VNC).
- The Fedora libmks 0.1.5 RPM was extracted into a user sysroot for a first
  test; libmks **git master (1.0.alpha)** was then built from source and used,
  because 0.1.5 has two blocking bugs (see below).

### Working recipe (in the spike)

1. Start a private `dbus-daemon --session` per VM and pass its address to
   QEMU via `DBUS_SESSION_BUS_ADDRESS` (isolation is by bus, not by name).
2. QEMU registers `org.qemu` on that bus; `-display dbus,gl=on` (GL) or
   `-display dbus` (CPU scanout) plus `-device virtio-vga-gl` / `virtio-vga`.
3. In Python: `Gtk.init()`, `Dex.init()`, `Mks.init()` (all three are
   required), then a `Gio.DBusConnection` for the private address,
   `Mks.DBusTransport.new(conn, "org.qemu")`, `Mks.Session.new_async(...)`,
   `session.dup_primary_screen()`, and
   `screen.attach_async(Gdk.Display.get_default(), ...)` which finishes with a
   `GdkPaintable` that is shown in a `Gtk.Picture`.
4. Input: `screen.get_keyboard()` / `get_mouse()`. The D-Bus keyboard takes
   QEMU key numbers (evdev keycodes for the common keys); GDK hardware
   keycodes are evdev+8, so map through `Gdk.Display.map_keyval()` and
   subtract 8.

### Verified

- CPU scanout renders the Alpine guest console correctly and keyboard input
  reaches the guest (typed `root` + Enter at the login prompt and got a shell).
- Early boot peaks at ~90 fps of paintable updates; a mostly idle text console
  settles at ~5 fps (the guest only redraws when its console changes). A
  GL-heavy guest (e.g. glxgears) is still needed to measure the 30 fps
  criterion; the transport itself is clearly not the limiter.
- Frame updates arrive as `invalidate-contents` on the paintable, which is the
  right hook for our own console widget.

### Problems found (important for the plan)

- Fedora's libmks 0.1.5: CPU-scanout textures have alpha=0 (the console is
  invisible in GTK), and its dmabuf path aborted on this host. Master fixes
  the CPU path; pin a master commit (or a future release) in the Flatpak.
- libmks master needs GTK >= 4.20, libdex >= 1.2, VTE and GStreamer at build
  time - heavier deps than 0.1.5 (GTK only).
- In GL mode, frames flow without errors, but the offscreen capture of the
  dmabuf content was garbled; on-screen verification needs a human (the
  session denies screenshots). CPU scanout is the reliable 0.1 fallback.
- Offscreen window capture fails when the window contains the Mks paintable;
  capturing the paintable itself works, so the console screenshot harness
  uses the paintable.

## S3 — Flatpak build

Status: **done** (`build-aux/flatpak/`).

- `org.gnome.Sdk//51` was installed from Flathub; the GNOME runtime 51 is
  present system-wide.
- SDK 51 already ships GTK 4.24, libdex 1.2.1, GStreamer 1.28, pixman,
  epoxy, gbm, EGL, liburing, meson/ninja/gcc/python3 (3.14) and pip.
  Not shipped: virglrenderer, libslirp, VTE.
- QEMU is built as a module with the D-Bus display, KVM, OpenGL, no GTK/SDL/
  SPICE/VNC/PipeWire, and (for the spike) no slirp/virglrenderer/FDT. The FDT
  dependency is not needed for x86_64-softmmu but the dtc subproject has to
  be disabled explicitly (`--disable-fdt`), and QEMU's configure now creates
  its build dir at `./build` when run from the source root (`ninja -C build`).
- The app module installs the Python package into `/app/share/runciter` and
  generates a `/app/bin/runciter` launcher (no pip build step yet).
- Result: `flatpak-builder` produced and installed
  `io.github.rramirezacosta.runciter` (x86_64). The GUI skeleton launches
  (stays up in the live session), `runciter --version` works, and the bundled
  QEMU boots Alpine Linux with KVM inside the sandbox:
  `/dev/kvm` and `/dev/dri/*` are exposed by `--device=kvm --device=dri`,
  the host home directory is visible via `--filesystem=host`, and firmware is
  found under `/app/share/qemu` (no `-L` needed inside the Flatpak).
- Still to add to the release manifest: virglrenderer, libslirp, libmks
  (needs VTE), edk2 firmware, swtpm, Python runtime deps, and the aarch64
  build.

