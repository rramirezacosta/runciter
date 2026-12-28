"""Console D-Bus/MKS session connection, clipboard sync, and input hints."""

from __future__ import annotations

import contextlib
import logging

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

from runciter.i18n import _  # noqa: E402
from runciter.ui.console_view.helpers import Mks, _first_line  # noqa: E402

log = logging.getLogger(__name__)


class ConsoleSessionMixin:
    """Connect/disconnect MKS display, manage clipboard sync, and send keys."""

    def connect_display(self) -> None:
        if self._disposed or Mks is None:
            return
        state = self.store.read_state(self.vm.id)
        bus_address = state.get("bus_address")
        if not bus_address:
            self._show_error(
                _("The VM is not running"),
                _("Start the VM and the console will connect automatically."),
                restart=True,
            )
            return
        self._connect_gen += 1
        Gio.DBusConnection.new_for_address(
            bus_address,
            Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
            | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
            None,
            None,
            self._on_bus_connected,
            self._connect_gen,
        )

    def _on_bus_connected(self, _source: object, result, gen: int) -> None:
        try:
            connection = Gio.DBusConnection.new_for_address_finish(result)
        except GLib.Error as exc:
            if not self._disposed and gen == self._connect_gen:
                self._show_error(_("Could not reach the VM display"), exc.message, restart=True)
            return
        if self._disposed or Mks is None or gen != self._connect_gen:
            with contextlib.suppress(Exception):
                connection.close(None, None)
            return
        self._dbus_connection = connection
        transport = Mks.DBusTransport.new(connection, "org.qemu")
        # Keep the transport alive until the async session setup completes.
        self._transport = transport
        Mks.Session.new_async(transport, None, self._on_session, gen)

    def _on_session(self, _source: object, result, gen: int) -> None:
        if self._disposed or Mks is None or gen != self._connect_gen:
            return
        try:
            session = Mks.Session.new_finish(result)
        except GLib.Error as exc:
            self._show_error(_("Could not connect to the VM display"), exc.message, restart=True)
            return
        screen = session.dup_primary_screen()
        if screen is None:
            self._show_error(
                _("The VM exposed no screen"),
                _("QEMU's display has no primary screen."),
                restart=True,
            )
            return
        self._clear_display()
        self.session = session
        self.screen = screen
        self.keyboard = screen.get_keyboard()
        self.mouse = screen.get_mouse()

        display = Mks.Display.new()
        display.set_screen(screen)
        display.set_auto_resize(self._auto_resize)
        display.set_hexpand(True)
        display.set_vexpand(True)
        self.console_box.append(display)
        self.display_widget = display
        self.stack.set_visible_child_name("console-overlay")
        display.grab_focus()
        self._setup_clipboard()

    def _clear_display(self) -> None:
        # Invalidate any in-flight D-Bus/session setup from a previous connect.
        self._connect_gen += 1
        while (child := self.console_box.get_first_child()) is not None:
            self.console_box.remove(child)
        if self._clipboard_redirector is not None:
            with contextlib.suppress(Exception):
                self._clipboard_redirector.set_enabled(False)
            self._clipboard_redirector = None
        if self._dbus_connection is not None:
            with contextlib.suppress(Exception):
                self._dbus_connection.close(None, None)
            self._dbus_connection = None
        self._transport = None
        self.session = None
        self.screen = None
        self.keyboard = None
        self.mouse = None
        self.display_widget = None

    def reconnect(self) -> None:
        self._clear_display()
        self.connect_display()

    def disconnect(self) -> None:
        """Tear down display session, timers and engine subscription."""
        if self._disposed:
            return
        self.capture_thumbnail()
        self._disposed = True
        if self._hint_source:
            GLib.source_remove(self._hint_source)
            self._hint_source = 0
        self._cancel_fs_timers()
        self.bridge.unsubscribe(self._on_engine_event)
        self._clear_display()

    def _show_error(self, title: str, detail: str, *, restart: bool = False) -> None:
        log.error("Console [%s]: %s — %s", self.vm.name, title, detail)
        self.error_page.set_title(title)
        self.error_page.set_description(detail)
        if restart:
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            box.set_halign(Gtk.Align.CENTER)
            start = Gtk.Button(label=_("Start Again"))
            start.add_css_class("primary-button")
            start.connect("clicked", lambda *_: self._restart())
            box.append(start)
            if self._on_close is not None:
                close = Gtk.Button(label=self._close_label)
                close.connect("clicked", lambda *_: self._on_close and self._on_close())
                box.append(close)
            self.error_page.set_child(box)
        else:
            self.error_page.set_child(None)
        self.stack.set_visible_child_name("error")

    def _restart(self) -> None:
        manager = self.bridge.manager
        if manager is None:
            return
        self._show_error(_("Starting the VM…"), _("The console reconnects when the VM is up."))
        self.bridge.submit(
            manager.start(self.vm.id),
            on_done=lambda _result: None if self._disposed else self.reconnect(),
            on_error=lambda exc: (
                None
                if self._disposed
                else self._show_error(_("Could not start the VM"), _first_line(exc), restart=True)
            ),
        )

    # -- clipboard --------------------------------------------------------

    def _build_clipboard_badge(self) -> Gtk.Box:
        """Small status pill shown while host↔guest clipboard sharing is on.

        The QEMU guest agent has no clipboard RPC, so sharing goes through
        libmks' ClipboardRedirector (the guest needs a clipboard agent such as
        spice-vdagent); this badge makes the active state visible.
        """
        badge = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        badge.add_css_class("console-clipboard-badge")
        badge.set_halign(Gtk.Align.END)
        badge.set_valign(Gtk.Align.START)
        badge.set_margin_top(12)
        badge.set_margin_end(12)
        badge.set_can_target(False)
        badge.append(Gtk.Image.new_from_icon_name("edit-paste-symbolic"))
        badge.append(Gtk.Label(label=_("Clipboard shared")))
        badge.set_visible(False)
        return badge

    def _setup_clipboard(self) -> None:
        available = Mks is not None and hasattr(Mks, "ClipboardRedirector")
        self._clipboard_available = available
        if self._on_clipboard_availability is not None:
            self._on_clipboard_availability(available)
        self._apply_clipboard()

    def _apply_clipboard(self) -> None:
        if Mks is None or not hasattr(Mks, "ClipboardRedirector") or self.session is None:
            self._clipboard_badge.set_visible(False)
            return
        enabled = self._clipboard_enabled
        if self._clipboard_redirector is None and enabled:
            try:
                self._clipboard_redirector = Mks.ClipboardRedirector.new(
                    self.session.dup_clipboard(), Gdk.Display.get_default()
                )
            except (GLib.Error, AttributeError) as exc:
                log.warning("Console [%s]: clipboard unavailable: %s", self.vm.name, exc)
                self._clipboard_available = False
                if self._on_clipboard_availability is not None:
                    self._on_clipboard_availability(False)
                self._clipboard_badge.set_visible(False)
                return
        if self._clipboard_redirector is not None:
            self._clipboard_redirector.set_enabled(enabled)
        self._clipboard_badge.set_visible(
            enabled and self._clipboard_available and self._clipboard_redirector is not None
        )

    # -- input & hints ----------------------------------------------------

    def send_key_combo(self, codes: tuple[int, ...]) -> None:
        if self.keyboard is None:
            return
        for code in codes:
            self.keyboard.press_async(code, None, self._input_done, "press")
        for code in reversed(codes):
            self.keyboard.release_async(code, None, self._input_done, "release")

    def _input_done(self, source: object, result, kind: str) -> None:
        with contextlib.suppress(GLib.Error):
            getattr(source, f"{kind}_finish")(result)

    def show_hint(self, text: str, *, duration_s: int = 3) -> None:
        if self._disposed:
            return
        self.hint_label.set_text(text)
        self.hint_revealer.set_reveal_child(True)
        if self._hint_source:
            GLib.source_remove(self._hint_source)
        self._hint_source = GLib.timeout_add_seconds(duration_s, self._hide_hint)

    def _hide_hint(self) -> bool:
        self._hint_source = 0
        self.hint_revealer.set_reveal_child(False)
        return GLib.SOURCE_REMOVE
