#!/usr/bin/env python3
"""Spike S2: QEMU D-Bus display + libmks via PyGObject.

Boots a Linux ISO in QEMU with the D-Bus display backend on a *private* D-Bus
bus, connects to it with libmks and shows the guest screen in a GTK4 window.
Keyboard/mouse input is forwarded to the guest, frames are counted for an fps
estimate, and the window can be captured to PNG for verification.

Usage:
    python3 main.py                       # GL display, Alpine ISO
    python3 main.py --no-gl               # CPU scanout fallback
    python3 main.py --screenshot-after 20 --screenshot shots/s2.png
    python3 main.py --type "root\\n"        # send text to the guest after boot
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PHASE0 = Path(os.environ.get("RUNCITER_PHASE0_DIR", "/tmp/opencode/runciter-phase0"))
SYSROOT = PHASE0 / "sysroot"
MKS_INSTALL = PHASE0 / "mks-install"
QEMU = PHASE0 / "install/bin/qemu-system-x86_64"
ISO = PHASE0 / "iso/alpine-virt-3.25.1-x86_64.iso"

# libmks (built from git) + libdex live outside the system prefix.
# GI_TYPELIB_PATH is read lazily, but LD_LIBRARY_PATH is only honoured at
# process start, so re-exec ourselves with the environment in place.
_MKS_LIB = str(MKS_INSTALL / "lib64")
_SYSROOT_LIB = str(SYSROOT / "usr/lib64")
if _MKS_LIB not in os.environ.get("LD_LIBRARY_PATH", "").split(":"):
    env = dict(os.environ)
    env["LD_LIBRARY_PATH"] = ":".join(filter(None, [_MKS_LIB, _SYSROOT_LIB, env.get("LD_LIBRARY_PATH", "")]))
    env["GI_TYPELIB_PATH"] = ":".join(filter(None, [
        str(MKS_INSTALL / "lib64/girepository-1.0"),
        str(SYSROOT / "usr/lib64/girepository-1.0"),
        env.get("GI_TYPELIB_PATH", ""),
    ]))
    os.execvpe(sys.executable, [sys.executable, *sys.argv], env)

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Mks", "1")

from gi.repository import Adw, Gdk, Gio, GLib, Graphene, Gtk, Mks  # noqa: E402

# libmks/libdex require their init functions (register resources and types)
# before use; GTK is initialized by Adw.Application activation.
try:
    gi.require_version("Dex", "1")
    from gi.repository import Dex  # noqa: E402

    Dex.init()
except (ValueError, ImportError):
    pass
Mks.init()

# The QEMU D-Bus keyboard takes legacy QEMU "key numbers", which coincide
# with Linux evdev keycodes for the common keys (letters, digits, enter,
# space, ...). GDK hardware keycodes are evdev + 8.
EVDEV_OFFSET = 8


def start_private_bus() -> tuple[subprocess.Popen[bytes], str]:
    """Start a private session bus; return (process, address)."""
    proc = subprocess.Popen(
        ["dbus-daemon", "--session", "--nofork", "--print-address=1"],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert proc.stdout is not None
    address = proc.stdout.readline().strip()
    if not address:
        raise RuntimeError("dbus-daemon did not print an address")
    return proc, address


class SpikeApp(Adw.Application):
    def __init__(self, args: argparse.Namespace) -> None:
        super().__init__(application_id="io.github.rramirezacosta.runciter.SpikeS2")
        self.cli = args
        self.bus_proc: subprocess.Popen[bytes] | None = None
        self.qemu_proc: subprocess.Popen[bytes] | None = None
        self.bus_address = ""
        self.session: Mks.Session | None = None
        self.screen: Mks.Screen | None = None
        self.keyboard: Mks.Keyboard | None = None
        self.mouse: Mks.Mouse | None = None
        self.paintable = None
        self.frames = 0
        self.frames_at_mark = 0
        self.mark_time = time.monotonic()
        self.fps = 0.0
        self.window: Gtk.Window | None = None
        self.view: Gtk.Widget | None = None
        self.status_label: Gtk.Label | None = None
        self.guest_size = (0, 0)
        self._connecting = False

    # -- lifecycle -------------------------------------------------------

    def do_activate(self) -> None:  # noqa: N802
        self.bus_proc, self.bus_address = start_private_bus()
        print(f"S2: private bus at {self.bus_address}", flush=True)
        self._spawn_qemu()
        self._build_window()
        GLib.timeout_add(250, self._try_connect)
        GLib.timeout_add_seconds(1, self._update_fps)
        if self.cli.screenshot_after:
            GLib.timeout_add_seconds(self.cli.screenshot_after, self._screenshot)
        for item in self.cli.send:
            seconds, _, text = item.partition(":")
            text = text.replace("\\n", "\n").replace("\\t", "\t")
            GLib.timeout_add_seconds(int(seconds), self._send_text, text)
        if self.cli.exit_after:
            GLib.timeout_add_seconds(self.cli.exit_after, self.quit)

    def _spawn_qemu(self) -> None:
        if self.cli.disk:
            disk = Path(self.cli.disk)
            if not disk.exists():
                subprocess.check_call(
                    [str(PHASE0 / "install/bin/qemu-img"), "create", "-f", "qcow2", str(disk), "2G"]
                )
        else:
            disk = None

        qemu_args = [
            str(QEMU),
            "-machine",
            "q35,accel=kvm",
            "-cpu",
            "host",
            "-smp",
            "2",
            "-m",
            "1024",
            "-monitor",
            "none",
            "-serial",
            f"file:{HERE}/serial.log",
            "-nic",
            "user,model=virtio-net-pci",
        ]
        if ISO.exists():
            qemu_args += ["-drive", f"file={ISO},media=cdrom,readonly=on,if=none,id=cd0"]
            qemu_args += ["-device", "ide-cd,drive=cd0"]
        if disk is not None:
            qemu_args += ["-drive", f"file={disk},if=virtio,format=qcow2"]

        if self.cli.no_gl:
            qemu_args += ["-device", "virtio-vga", "-display", "dbus"]
        else:
            qemu_args += ["-device", "virtio-vga-gl", "-display", "dbus,gl=on"]

        env = dict(os.environ)
        env["DBUS_SESSION_BUS_ADDRESS"] = self.bus_address
        print("S2: qemu", " ".join(qemu_args[1:]), flush=True)
        self.qemu_proc = subprocess.Popen(qemu_args, env=env)

    def _build_window(self) -> None:
        win = Adw.ApplicationWindow(application=self)
        win.set_default_size(1024, 768)
        win.set_title("Runciter S2 console spike")

        header = Adw.HeaderBar()
        self.status_label = Gtk.Label(
            label="waiting for QEMU display…" + (" (CPU scanout)" if self.cli.no_gl else " (GL)")
        )
        self.status_label.add_css_class("dim-label")
        header.set_title_widget(self.status_label)

        self.stack = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.stack.add_css_class("view")
        self.stack.set_hexpand(True)
        self.stack.set_vexpand(True)

        placeholder = Gtk.Label(label="Waiting for guest screen…")
        placeholder.add_css_class("dim-label")
        self.stack.append(placeholder)

        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(header)
        toolbar.set_content(self.stack)

        win.set_content(toolbar)
        win.connect("close-request", lambda *_: self._request_quit())
        win.present()
        self.window = win

    # -- libmks connection ----------------------------------------------

    def _try_connect(self) -> bool:
        if self.session is not None:
            return GLib.SOURCE_REMOVE
        if self._connecting:
            return GLib.SOURCE_CONTINUE
        try:
            conn = Gio.DBusConnection.new_for_address_sync(
                self.bus_address,
                Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
                | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
                None,
                None,
            )
        except GLib.Error as exc:
            print(f"S2: bus connect failed ({exc.message}); retrying", flush=True)
            return GLib.SOURCE_CONTINUE
        self._connecting = True
        if hasattr(Mks, "DBusTransport"):
            transport = Mks.DBusTransport.new(conn, "org.qemu")
            Mks.Session.new_async(transport, None, self._on_session)
        else:
            Mks.Session.new_for_connection(
                conn, GLib.PRIORITY_DEFAULT, None, self._on_session, None
            )
        return GLib.SOURCE_CONTINUE

    def _on_session(self, source: object, result, _user_data=None) -> None:
        try:
            if hasattr(Mks, "DBusTransport"):
                session = Mks.Session.new_finish(result)
            else:
                session = Mks.Session.new_for_connection_finish(result)
        except GLib.Error as exc:
            print(f"S2: session connect failed ({exc.message}); retrying", flush=True)
            self._connecting = False
            return
        self._connecting = False
        if hasattr(session, "dup_primary_screen"):
            screen = session.dup_primary_screen()
        else:
            screen = session.ref_screen()
        if screen is None:
            print("S2: no screen exposed by QEMU display; retrying", flush=True)
            return

        self.session = session
        self.screen = screen
        self.keyboard = screen.get_keyboard()
        self.mouse = screen.get_mouse()
        self.guest_size = (screen.get_width(), screen.get_height())
        devices = session.list_devices() if hasattr(session, "list_devices") else None
        print(
            f"S2: session {session.get_name()!r} uuid={session.get_uuid()} "
            f"screen {screen.get_number()} kind={screen.get_kind()} "
            f"size={self.guest_size[0]}x{self.guest_size[1]} "
            f"devices={devices.get_n_items() if devices is not None else '?'}",
            flush=True,
        )

        if hasattr(screen, "attach_sync"):
            self._attach_done(screen.attach_sync(None))
        elif self.cli.mode == "paintable":
            screen.attach_async(Gdk.Display.get_default(), None, self._on_attached, None)
        else:
            # Mks.Display attaches the screen itself when it becomes mapped.
            self._attach_done(None)

    def _on_attached(self, screen, result, _user_data=None) -> None:
        try:
            paintable = screen.attach_finish(result)
        except GLib.Error as exc:
            print(f"S2: attach failed ({exc.message})", flush=True)
            return
        self._attach_done(paintable)

    def _attach_done(self, paintable) -> None:
        if paintable is not None:
            self.paintable = paintable
            self.paintable.connect("invalidate-contents", self._on_frame)
            self.paintable.connect("invalidate-size", self._on_size)

        assert self.stack is not None
        while (child := self.stack.get_first_child()) is not None:
            self.stack.remove(child)

        if self.cli.mode == "display":
            view = Mks.Display.new()
            view.set_screen(self.screen)
            view.set_auto_resize(False)
            view.set_hexpand(True)
            view.set_vexpand(True)
        else:
            view = Gtk.Picture.new_for_paintable(self.paintable)
            view.set_hexpand(True)
            view.set_vexpand(True)
            view.set_can_shrink(True)
        self.view = view
        self.stack.append(view)
        self._install_input()

        if self.status_label is not None:
            self.status_label.set_label(
                f"connected · {self.guest_size[0]}×{self.guest_size[1]} · "
                + ("CPU scanout" if self.cli.no_gl else "GL/dma-buf")
            )

    def _on_frame(self, *_args) -> None:
        self.frames += 1

    def _on_size(self, paintable, *_args) -> None:
        self.guest_size = (paintable.get_intrinsic_width(), paintable.get_intrinsic_height())

    # -- input -----------------------------------------------------------

    def _install_input(self) -> None:
        assert self.window is not None
        key = Gtk.EventControllerKey()
        key.connect("key-pressed", self._on_key_pressed)
        key.connect("key-released", self._on_key_released)
        self.window.add_controller(key)

        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self._on_motion)
        if self.view is not None:
            self.view.add_controller(motion)

        click = Gtk.GestureClick()
        click.connect("pressed", self._on_click)
        if self.view is not None:
            self.view.add_controller(click)

    def _on_key_pressed(self, _c: Gtk.EventControllerKey, keyval: int, keycode: int, _state) -> bool:
        if self.keyboard is None:
            return False
        qcode = self._qcode_for_keyval(keyval)
        if qcode is None:
            return False
        self._kbd_press(qcode)
        return False

    def _on_key_released(self, _c: Gtk.EventControllerKey, keyval: int, keycode: int, _state) -> bool:
        if self.keyboard is None:
            return False
        qcode = self._qcode_for_keyval(keyval)
        if qcode is None:
            return False
        self._kbd_release(qcode)
        return False

    def _on_motion(self, _c: Gtk.EventControllerMotion, x: float, y: float) -> None:
        if self.mouse is None or self.view is None:
            return
        w = max(self.view.get_width(), 1)
        h = max(self.view.get_height(), 1)
        gw, gh = self.guest_size
        if gw <= 0 or gh <= 0:
            return
        last = getattr(self, "_last_motion", None)
        try:
            if self.mouse.get_is_absolute():
                if hasattr(self.mouse, "move_to_sync"):
                    self.mouse.move_to_sync(x / w * gw, y / h * gh, None)
                else:
                    self.mouse.move_to_async(x / w * gw, y / h * gh, None, self._mouse_done, "move_to")
            elif last is not None:
                dx, dy = (x - last[0]) / w * gw, (y - last[1]) / h * gh
                if hasattr(self.mouse, "move_by_sync"):
                    self.mouse.move_by_sync(dx, dy, None)
                else:
                    self.mouse.move_by_async(dx, dy, None, self._mouse_done, "move_by")
        except GLib.Error:
            pass
        self._last_motion = (x, y)

    def _mouse_done(self, source, result, kind: str) -> None:
        try:
            getattr(source, f"{kind}_finish")(result)
        except GLib.Error:
            pass

    def _on_click(self, _g: Gtk.GestureClick, n_press: int, x: float, y: float) -> None:
        if self.mouse is None:
            return
        button = Mks.MouseButton.LEFT
        try:
            self.mouse.press_sync(button, None)
            self.mouse.release_sync(button, None)
        except GLib.Error as exc:
            print(f"S2: mouse click failed: {exc.message}", flush=True)

    def _send_text(self, text: str) -> bool:
        """Send text through the guest keyboard (US layout)."""
        print(f"S2: sending {text!r}", flush=True)
        if self.keyboard is None:
            print("S2: no keyboard device; cannot send text", flush=True)
            return GLib.SOURCE_REMOVE
        for ch in text:
            if ch == "\n":
                keyval = Gdk.KEY_Return
            elif ch == "\t":
                keyval = Gdk.KEY_Tab
            else:
                keyval = Gdk.unicode_to_keyval(ord(ch.lower() if ch.isupper() else ch))
            shifted = ch.isupper()
            qcode = self._qcode_for_keyval(keyval)
            if self.cli.verbose:
                print(f"S2: send {ch!r} keyval={keyval:#x} qcode={qcode}", flush=True)
            if qcode is None:
                print(f"S2: no qcode for {ch!r}", flush=True)
                continue
            if shifted:
                self._kbd_press(self._qcode_for_keyval(Gdk.KEY_Shift_L))
            self._kbd_press(qcode)
            self._kbd_release(qcode)
            if shifted:
                self._kbd_release(self._qcode_for_keyval(Gdk.KEY_Shift_L))
        return GLib.SOURCE_REMOVE

    def _qcode_for_keyval(self, keyval: int) -> int | None:
        if self.window is None:
            return None
        display = self.window.get_display()
        if display is None:
            return None
        found, keys = display.map_keyval(keyval)
        if not found or not keys:
            return None
        return max(1, keys[0].keycode - EVDEV_OFFSET)

    def _kbd_press(self, qcode: int) -> None:
        if hasattr(self.keyboard, "press_sync"):
            self.keyboard.press_sync(qcode, None)
        else:
            self.keyboard.press_async(qcode, None, self._kbd_done, "press")

    def _kbd_release(self, qcode: int) -> None:
        if hasattr(self.keyboard, "release_sync"):
            self.keyboard.release_sync(qcode, None)
        else:
            self.keyboard.release_async(qcode, None, self._kbd_done, "release")

    def _kbd_done(self, source, result, kind: str) -> None:
        try:
            getattr(source, f"{kind}_finish")(result)
        except GLib.Error as exc:
            print(f"S2: keyboard {kind} failed: {exc.message}", flush=True)

    # -- fps / screenshot ------------------------------------------------

    def _update_fps(self) -> bool:
        now = time.monotonic()
        delta = now - self.mark_time
        if delta >= 1.0:
            self.fps = (self.frames - self.frames_at_mark) / delta
            self.frames_at_mark = self.frames
            self.mark_time = now
            if self.cli.verbose and self.fps:
                print(f"S2: fps={self.fps:.1f} frames={self.frames}", flush=True)
        return GLib.SOURCE_CONTINUE

    def _screenshot(self) -> bool:
        assert self.window is not None
        out = Path(self.cli.screenshot or (HERE / "shots" / "s2.png")).expanduser().resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        if self.view is not None:
            print(
                f"S2: view allocation {self.view.get_width()}x{self.view.get_height()} "
                f"mapped={self.view.get_mapped()}",
                flush=True,
            )
        if self.cli.capture in ("paintable", "both") and self.paintable is not None:
            pw = self.paintable.get_intrinsic_width() or 640
            ph = self.paintable.get_intrinsic_height() or 480
            image = self.paintable.get_current_image()
            if isinstance(image, Gdk.Texture) and not isinstance(image, Gdk.DmabufTexture):
                pout_img = out.with_name(out.stem + "-image" + out.suffix)
                try:
                    image.save_to_png(str(pout_img))
                    print(f"S2: saved paintable image {pout_img} ({type(image).__name__})", flush=True)
                except GLib.Error as exc:
                    print(f"S2: image save failed: {exc.message}", flush=True)
            elif image is not None:
                print(f"S2: paintable image is {type(image).__name__}; not directly savable", flush=True)
            snapshot = Gtk.Snapshot.new()
            self.paintable.snapshot(snapshot, pw, ph)
            node = snapshot.to_node()
            if node is not None:
                renderer = self.window.get_native().get_renderer()
                texture = renderer.render_texture(node, Graphene.Rect().init(0, 0, pw, ph))
                pout = out.with_name(out.stem + "-paintable" + out.suffix)
                texture.save_to_png(str(pout))
                print(f"S2: captured paintable {pout} ({pw}x{ph})", flush=True)
            else:
                print("S2: paintable snapshot produced no node", flush=True)
        if self.cli.capture in ("window", "both"):
            width, height = self.window.get_width(), self.window.get_height()
            paintable = Gtk.WidgetPaintable.new(self.window)
            snapshot = Gtk.Snapshot.new()
            paintable.snapshot(snapshot, width, height)
            node = snapshot.to_node()
            if node is None:
                print("S2: window snapshot produced no node", flush=True)
            else:
                renderer = self.window.get_native().get_renderer()
                texture = renderer.render_texture(node, Graphene.Rect().init(0, 0, width, height))
                texture.save_to_png(str(out))
                print(
                    f"S2: captured window {out} ({width}x{height}) "
                    f"frames={self.frames} fps~{self.fps:.1f}",
                    flush=True,
                )
        if self.cli.exit_after_screenshot:
            self.quit()
        return GLib.SOURCE_REMOVE

    # -- shutdown --------------------------------------------------------

    def _request_quit(self) -> bool:
        self.quit()
        return False

    def do_shutdown(self) -> None:  # noqa: N802
        if self.qemu_proc is not None and self.qemu_proc.poll() is None:
            self.qemu_proc.terminate()
            try:
                self.qemu_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.qemu_proc.kill()
                self.qemu_proc.wait()
        if self.bus_proc is not None and self.bus_proc.poll() is None:
            self.bus_proc.terminate()
            try:
                self.bus_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.bus_proc.kill()
                self.bus_proc.wait()
        Adw.Application.do_shutdown(self)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Runciter S2 libmks console spike")
    parser.add_argument("--no-gl", action="store_true", help="CPU scanout (no GL)")
    parser.add_argument(
        "--mode",
        choices=("paintable", "display"),
        default="paintable",
        help="render via Gtk.Picture+Mks.Screen paintable or the Mks.Display widget",
    )
    parser.add_argument("--disk", help="qcow2 disk to attach (created if missing)")
    parser.add_argument("--screenshot", metavar="PATH")
    parser.add_argument("--screenshot-after", type=int, default=0, metavar="SECONDS")
    parser.add_argument(
        "--capture",
        choices=("window", "paintable", "both"),
        default="window",
        help="what to capture for the screenshot",
    )
    parser.add_argument("--exit-after-screenshot", action="store_true")
    parser.add_argument("--exit-after", type=int, default=0, metavar="SECONDS")
    parser.add_argument(
        "--send",
        action="append",
        default=[],
        metavar="SECONDS:TEXT",
        help="send TEXT (\\n etc. allowed) to the guest at SECONDS; repeatable",
    )
    parser.add_argument("--verbose", action="store_true")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    app = SpikeApp(args)
    return app.run([sys.argv[0]])


if __name__ == "__main__":
    raise SystemExit(main())
