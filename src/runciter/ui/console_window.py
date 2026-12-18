"""Console window: the guest screen via libmks (QEMU D-Bus display).

libmks is optional at import time so the app still runs where it is not
installed; the window then shows an explanation instead of the console.

Input: Mks.Display handles keyboard and pointer forwarding (default ungrab
shortcut: Ctrl+Alt+G). Clipboard sharing goes through Mks.ClipboardRedirector
when libmks supports it.
"""

from __future__ import annotations

import contextlib
import logging
from typing import TYPE_CHECKING

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Graphene", "1.0")

from gi.repository import Adw, Gdk, Gio, GLib, Graphene, Gtk  # noqa: E402

from runciter.core.events import StateChanged, VmState  # noqa: E402
from runciter.core.models import VmConfig  # noqa: E402
from runciter.ui.widgets import icon, icon_button  # noqa: E402

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from runciter.app import RunciterApp

_MKS_ERROR: str | None = None
try:
    gi.require_version("Mks", "1")

    from gi.repository import Mks

    try:
        gi.require_version("Dex", "1")
        from gi.repository import Dex

        Dex.init()
    except (ValueError, ImportError):
        pass
    Mks.init()
except (ValueError, ImportError) as _exc:  # pragma: no cover - depends on host
    Mks = None  # type: ignore[assignment]
    _MKS_ERROR = str(_exc)

GRAB_HINT = "Press Ctrl+Alt+G to release input"

# QEMU QNum (AT Set 1) keycodes for the Send Key menu.
_SEND_KEY_COMBOS: dict[str, tuple[str, tuple[int, ...]]] = {
    "ctrl-alt-del": ("Ctrl+Alt+Delete", (29, 56, 211)),
    "ctrl-alt-bs": ("Ctrl+Alt+Backspace", (29, 56, 14)),
    "ctrl-alt-f1": ("Ctrl+Alt+F1", (29, 56, 59)),
    "ctrl-alt-f2": ("Ctrl+Alt+F2", (29, 56, 60)),
    "ctrl-alt-f3": ("Ctrl+Alt+F3", (29, 56, 61)),
    "print-screen": ("Print Screen", (183,)),
}


def _first_line(exc: BaseException) -> str:
    text = str(exc).strip() or type(exc).__name__
    return text.splitlines()[0]


class ConsoleWindow(Adw.ApplicationWindow):
    """A VM console: Mks.Display + keyboard/mouse forwarding."""

    __gtype_name__ = "RunciterConsoleWindow"

    def __init__(self, app: RunciterApp, vm: VmConfig) -> None:
        super().__init__(application=app)
        self.app = app
        self.vm = vm
        self.store = app.store
        self.bridge = app.bridge
        self.session = None
        self.screen = None
        self.keyboard = None
        self.mouse = None
        self.display_widget: Gtk.Widget | None = None
        self._input_installed = False
        self._hint_source = 0
        self._clipboard_redirector = None

        self.set_title(f"{vm.name} — Console")
        self.set_default_size(1024, 720)
        self._vm_state_label = "Console"
        self.connect("close-request", self._on_close_request)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self.title_widget = Adw.WindowTitle(title=vm.name, subtitle="Console")
        header.set_title_widget(self.title_widget)

        self.stop_button = icon_button(
            "media-playback-stop-symbolic",
            "destructive-icon",
            tooltip="Shut down guest (graceful)",
        )
        self.stop_button.connect("clicked", lambda *_: self._engine("stop"))
        header.pack_end(self.stop_button)

        self.fullscreen_button = icon_button(
            "view-fullscreen-symbolic", tooltip="Toggle fullscreen (F11)"
        )
        self.fullscreen_button.connect("clicked", lambda *_: self._toggle_fullscreen())
        header.pack_end(self.fullscreen_button)

        reset_button = icon_button("view-refresh-symbolic", tooltip="Reset guest")
        reset_button.connect("clicked", lambda *_: self._engine("reset"))
        header.pack_end(reset_button)

        self.pause_button = icon_button("media-playback-pause-symbolic", tooltip="Pause guest")
        self.pause_button.connect("clicked", lambda *_: self._toggle_pause())
        header.pack_end(self.pause_button)

        send_key_btn = Gtk.MenuButton()
        send_key_btn.set_icon_name("input-keyboard-symbolic")
        send_key_btn.add_css_class("icon-button")
        send_key_btn.set_tooltip_text("Send key combination")
        send_key_menu = Gio.Menu()
        key_group = Gio.SimpleActionGroup()
        for combo_id, (combo_label, codes) in _SEND_KEY_COMBOS.items():
            send_key_menu.append(combo_label, f"keys.{combo_id}")
            act = Gio.SimpleAction.new(combo_id, None)
            act.connect("activate", lambda _a, _p, c=codes: self._send_key_combo(c))
            key_group.add_action(act)
        self.insert_action_group("keys", key_group)
        send_key_btn.set_menu_model(send_key_menu)
        header.pack_end(send_key_btn)

        self.fit_button = Gtk.ToggleButton()
        self.fit_button.set_child(icon("zoom-fit-best-symbolic", 16))
        self.fit_button.add_css_class("icon-button")
        self.fit_button.set_tooltip_text("Resize guest resolution to window")
        self.fit_button.connect("toggled", lambda *_: self._apply_fit())
        header.pack_end(self.fit_button)

        self.clipboard_button = Gtk.ToggleButton()
        self.clipboard_button.set_child(icon("edit-paste-symbolic", 16))
        self.clipboard_button.add_css_class("icon-button")
        self.clipboard_button.set_tooltip_text("Share clipboard with guest")
        self.clipboard_button.connect("toggled", lambda *_: self._apply_clipboard())
        header.pack_end(self.clipboard_button)
        toolbar.add_top_bar(header)

        self.stack = Gtk.Stack()
        self.console_box = Gtk.Box()
        self.console_box.add_css_class("console-view")
        self.console_box.set_hexpand(True)
        self.console_box.set_vexpand(True)

        self.hint_label = Gtk.Label()
        self.hint_label.add_css_class("console-hint")
        self.hint_label.set_halign(Gtk.Align.CENTER)
        self.hint_label.set_valign(Gtk.Align.END)
        self.hint_label.set_margin_bottom(24)
        self.hint_revealer = Gtk.Revealer()
        self.hint_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_UP)
        self.hint_revealer.set_child(self.hint_label)
        self.hint_overlay = Gtk.Overlay()
        self.hint_overlay.set_child(self.console_box)
        self.hint_overlay.add_overlay(self.hint_revealer)
        self.stack.add_named(self.hint_overlay, "console-overlay")

        self.error_page = Adw.StatusPage()
        self.error_page.set_icon_name("dialog-warning-symbolic")
        self.stack.add_named(self.error_page, "error")
        self.stack.set_visible_child_name("error")

        toolbar.set_content(self.stack)
        self.set_content(toolbar)

        self.bridge.subscribe(self._on_engine_event)
        if Mks is None:
            self._show_error(
                "Console support is not available",
                f"libmks could not be loaded ({_MKS_ERROR}). Install libmks or use the Flatpak.",
            )
        else:
            self._connect_display()
            self._hint(GRAB_HINT)

    # -- connection -------------------------------------------------------

    def _connect_display(self) -> None:
        state = self.store.read_state(self.vm.id)
        bus_address = state.get("bus_address")
        if not bus_address:
            self._show_error(
                "The VM is not running",
                "Start the VM and the console will connect automatically.",
                restart=True,
            )
            return
        try:
            connection = Gio.DBusConnection.new_for_address_sync(
                bus_address,
                Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
                | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
                None,
                None,
            )
        except GLib.Error as exc:
            self._show_error("Could not reach the VM display", exc.message, restart=True)
            return
        gdk_display = Gdk.Display.get_default()
        if gdk_display is not None and hasattr(gdk_display, "prepare_gl"):
            with contextlib.suppress(GLib.Error):
                gdk_display.prepare_gl()
        Mks.Session.new_for_connection(connection, GLib.PRIORITY_DEFAULT, None, self._on_session)

    def _on_session(self, _source: object, result, _data=None) -> None:
        try:
            session = Mks.Session.new_for_connection_finish(result)
        except GLib.Error as exc:
            self._show_error("Could not connect to the VM display", exc.message, restart=True)
            return
        screen = session.ref_screen()
        if screen is None:
            self._show_error(
                "The VM exposed no screen", "QEMU's display has no primary screen.", restart=True
            )
            return
        self.session = session
        self.screen = screen
        self.keyboard = screen.get_keyboard()
        self.mouse = screen.get_mouse()

        display = Mks.Display.new()
        display.set_screen(screen)
        display.set_auto_resize(self.fit_button.get_active())
        display.set_hexpand(True)
        display.set_vexpand(True)
        self.console_box.append(display)
        self.display_widget = display
        self.stack.set_visible_child_name("console-overlay")
        display.grab_focus()
        self._install_input()
        self._setup_clipboard()

    def _show_error(self, title: str, detail: str, *, restart: bool = False) -> None:
        log.error("Console [%s]: %s — %s", self.vm.name, title, detail)
        self.error_page.set_title(title)
        self.error_page.set_description(detail)
        if restart:
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            box.set_halign(Gtk.Align.CENTER)
            start = Gtk.Button(label="Start Again")
            start.add_css_class("primary-button")
            start.connect("clicked", lambda *_: self._restart())
            close = Gtk.Button(label="Close")
            close.connect("clicked", lambda *_: self.close())
            box.append(start)
            box.append(close)
            self.error_page.set_child(box)
        else:
            self.error_page.set_child(None)
        self.stack.set_visible_child_name("error")

    def _restart(self) -> None:
        manager = self.bridge.manager
        if manager is None:
            return
        self._show_error("Starting the VM…", "The console reconnects when the VM is up.")
        self.bridge.submit(
            manager.start(self.vm.id),
            on_done=lambda _result: self._reconnect(),
            on_error=lambda exc: self._show_error(
                "Could not start the VM", _first_line(exc), restart=True
            ),
        )

    def _reconnect(self) -> None:
        while (child := self.console_box.get_first_child()) is not None:
            self.console_box.remove(child)
        self.session = None
        self.screen = None
        self.keyboard = None
        self.mouse = None
        self.display_widget = None
        self._connect_display()

    # -- clipboard -----------------------------------------------------

    def _setup_clipboard(self) -> None:
        self.clipboard_button.set_active(True)
        self.clipboard_button.set_sensitive(hasattr(Mks, "ClipboardRedirector"))
        self._apply_clipboard()

    def _apply_clipboard(self) -> None:
        if not hasattr(Mks, "ClipboardRedirector") or self.session is None:
            return
        enabled = self.clipboard_button.get_active()
        if self._clipboard_redirector is None and enabled:
            try:
                self._clipboard_redirector = Mks.ClipboardRedirector.new(
                    self.session.dup_clipboard(), Gdk.Display.get_default()
                )
            except (GLib.Error, AttributeError) as exc:
                log.warning("Console [%s]: clipboard unavailable: %s", self.vm.name, exc)
                self.clipboard_button.set_sensitive(False)
                return
        if self._clipboard_redirector is not None:
            self._clipboard_redirector.set_enabled(enabled)

    # -- fit to window ---------------------------------------------------

    def _apply_fit(self) -> None:
        if isinstance(self.display_widget, Mks.Display):
            self.display_widget.set_auto_resize(self.fit_button.get_active())

    # -- input -----------------------------------------------------------

    def _install_input(self) -> None:
        if not self._input_installed:
            key = Gtk.EventControllerKey()
            key.connect("key-pressed", self._on_key_pressed)
            self.add_controller(key)
            self._input_installed = True

    def _sync_subtitle(self) -> None:
        self.title_widget.set_subtitle(self._vm_state_label)

    def _toggle_fullscreen(self) -> None:
        entering = not self.is_fullscreened()
        self.set_fullscreened(entering)
        self.fullscreen_button.set_child(
            icon("view-restore-symbolic" if entering else "view-fullscreen-symbolic", 16)
        )
        if entering:
            self._hint("Fullscreen — press Ctrl+Alt+G then F11 to exit")

    def _send_key_combo(self, codes: tuple[int, ...]) -> None:
        if self.keyboard is None:
            return
        for code in codes:
            self.keyboard.press(code, None, self._input_done, "press")
        for code in reversed(codes):
            self.keyboard.release(code, None, self._input_done, "release")

    def _capture_thumbnail(self) -> None:
        if self.display_widget is None:
            return
        width = self.display_widget.get_width()
        height = self.display_widget.get_height()
        if width <= 0 or height <= 0:
            return
        with contextlib.suppress(Exception):
            native = self.get_native()
            if native is None:
                return
            renderer = native.get_renderer()
            if renderer is None:
                return
            paintable = Gtk.WidgetPaintable.new(self.display_widget)
            snapshot = Gtk.Snapshot.new()
            paintable.snapshot(snapshot, width, height)
            node = snapshot.to_node()
            if node is None:
                return
            texture = renderer.render_texture(node, Graphene.Rect().init(0, 0, width, height))
            out_dir = self.store.paths.cache_dir / "thumbnails"
            out_dir.mkdir(parents=True, exist_ok=True)
            texture.save_to_png(str(out_dir / f"{self.vm.id}.png"))

    def _on_close_request(self, *_args) -> bool:
        self._capture_thumbnail()
        return False

    def _hint(self, text: str) -> None:
        self.hint_label.set_text(text)
        self.hint_revealer.set_reveal_child(True)
        if self._hint_source:
            GLib.source_remove(self._hint_source)
        self._hint_source = GLib.timeout_add_seconds(3, self._hide_hint)

    def _hide_hint(self) -> bool:
        self._hint_source = 0
        self.hint_revealer.set_reveal_child(False)
        return GLib.SOURCE_REMOVE

    def _on_key_pressed(
        self, _c: Gtk.EventControllerKey, keyval: int, _keycode: int, _state
    ) -> bool:
        if keyval == Gdk.KEY_F11:
            self._toggle_fullscreen()
            return True
        return False

    def _input_done(self, source: object, result, kind: str) -> None:
        with contextlib.suppress(GLib.Error):
            getattr(source, f"{kind}_finish")(result)

    # -- VM controls -------------------------------------------------------

    def _toggle_pause(self) -> None:
        manager = self.bridge.manager
        if manager is None:
            return
        instance = manager.instance(self.vm.id)
        if instance.state == VmState.PAUSED:
            self.bridge.submit(manager.resume(self.vm.id))
        else:
            self.bridge.submit(manager.pause(self.vm.id))

    def _engine(self, action: str) -> None:
        manager = self.bridge.manager
        if manager is None:
            return
        coro = {
            "stop": manager.stop(self.vm.id),
            "reset": manager.reset(self.vm.id),
        }.get(action)
        if coro is not None:
            self.bridge.submit(coro)

    def _on_engine_event(self, event: object) -> None:
        if not isinstance(event, StateChanged) or event.vm_id != self.vm.id:
            return
        paused = event.state == VmState.PAUSED
        self.pause_button.set_child(
            icon("media-playback-start-symbolic" if paused else "media-playback-pause-symbolic", 16)
        )
        self.pause_button.set_tooltip_text("Resume guest" if paused else "Pause guest")
        if event.state == VmState.PAUSED:
            self._capture_thumbnail()
            self._vm_state_label = "Paused"
            self._sync_subtitle()
        elif event.state == VmState.RUNNING:
            self._vm_state_label = "Running"
            self._sync_subtitle()
        elif event.state == VmState.STOPPED:
            self._capture_thumbnail()
            self._vm_state_label = "Stopped"
            self._sync_subtitle()
            self._show_error(
                "The VM has stopped",
                "You can start it again or close this window.",
                restart=True,
            )
        elif event.state == VmState.ERROR:
            self._vm_state_label = "Error"
            self._sync_subtitle()
            self._show_error(
                "The VM reported an error",
                event.detail or "Unknown error",
                restart=True,
            )


def open_console(vm: VmConfig) -> int:
    """Entry point used by the CLI (`runciter console VM`)."""
    from runciter.app import RunciterApp

    app = RunciterApp()
    app.console_vm = vm
    return app.run([])
