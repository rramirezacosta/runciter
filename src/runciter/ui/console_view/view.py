"""Reusable VM console widget: guest display, focus handling, and properties."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from runciter.core import os_detect  # noqa: E402
from runciter.core.models import VmConfig  # noqa: E402
from runciter.i18n import _  # noqa: E402
from runciter.ui.console_view.helpers import _MKS_ERROR, Mks, grab_hint  # noqa: E402
from runciter.ui.console_view.hud import ConsoleHudMixin  # noqa: E402
from runciter.ui.console_view.media import ConsoleMediaMixin  # noqa: E402
from runciter.ui.console_view.session import ConsoleSessionMixin  # noqa: E402

if TYPE_CHECKING:
    from runciter.app import RunciterApp


class ConsoleView(Gtk.Box, ConsoleSessionMixin, ConsoleHudMixin, ConsoleMediaMixin):
    """Embeddable VM console: Mks.Display + hint overlay + status/error page."""

    __gtype_name__ = "RunciterConsoleView"

    def __init__(
        self,
        app: RunciterApp,
        vm: VmConfig,
        *,
        close_label: str | None = None,
        on_close: Callable[[], None] | None = None,
        on_state_changed: Callable[[str, bool], None] | None = None,
        on_clipboard_availability: Callable[[bool], None] | None = None,
        on_exit_fullscreen: Callable[[], None] | None = None,
        on_minimize: Callable[[], None] | None = None,
        on_thumbnail_updated: Callable[[], None] | None = None,
        on_focus_toolbar: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.app = app
        self.vm = vm
        self.store = app.store
        self.bridge = app.bridge
        self._close_label = close_label or _("Back to Overview")
        self._on_close = on_close
        self._on_state_changed = on_state_changed
        self._on_clipboard_availability = on_clipboard_availability
        self._on_exit_fullscreen = on_exit_fullscreen
        self._on_minimize = on_minimize
        self._on_thumbnail_updated = on_thumbnail_updated
        self._on_focus_toolbar = on_focus_toolbar

        self.session = None
        self.screen = None
        self.keyboard = None
        self.mouse = None
        self.display_widget: Gtk.Widget | None = None
        self._clipboard_redirector = None
        self._auto_resize = False
        # Some guests (Haiku) only read the host resolution at boot, so a live
        # resize request is silently ignored. Don't pretend the toggle works.
        self._auto_resize_available = os_detect.supports_live_resize(vm.os_hint, vm.name)
        self._clipboard_enabled = True
        self._clipboard_available = (
            hasattr(Mks, "ClipboardRedirector") if Mks is not None else False
        )
        self._hint_source = 0
        self._fs_show_source = 0
        self._fs_hide_source = 0
        self._fs_auto_source = 0
        self._fs_last_y: float | None = None
        self._is_fullscreen = False
        self._vm_state_label = "Console"
        self._is_paused = False
        self._disposed = False
        self._virtio_inserting = False
        self._thumb_gen = 0
        self._connect_gen = 0
        self._transport = None
        self._dbus_connection: Gio.DBusConnection | None = None

        self.set_hexpand(True)
        self.set_vexpand(True)

        self.stack = Gtk.Stack()
        self.stack.set_hexpand(True)
        self.stack.set_vexpand(True)

        self.console_box = Gtk.Box()
        self.console_box.add_css_class("console-view")
        self.console_box.set_hexpand(True)
        self.console_box.set_vexpand(True)

        self.hint_label = Gtk.Label()
        self.hint_label.add_css_class("console-hint")
        self.hint_label.set_halign(Gtk.Align.CENTER)
        self.hint_label.set_valign(Gtk.Align.END)
        self.hint_label.set_margin_bottom(24)
        self.hint_label.set_can_target(False)
        self.hint_revealer = Gtk.Revealer()
        self.hint_revealer.set_halign(Gtk.Align.CENTER)
        self.hint_revealer.set_valign(Gtk.Align.END)
        self.hint_revealer.set_can_target(False)
        self.hint_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_UP)
        self.hint_revealer.set_child(self.hint_label)
        self._clipboard_badge = self._build_clipboard_badge()
        self.hint_overlay = Gtk.Overlay()
        self.hint_overlay.set_child(self.console_box)
        self._pause_revealer = self._build_pause_overlay()
        self.hint_overlay.add_overlay(self._pause_revealer)
        self.hint_overlay.add_overlay(self.hint_revealer)
        self.hint_overlay.add_overlay(self._clipboard_badge)
        self._fs_top_box = self._build_fullscreen_hud()
        self.hint_overlay.add_overlay(self._fs_top_box)
        fs_motion = Gtk.EventControllerMotion()
        fs_motion.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        fs_motion.connect("motion", self._on_fs_overlay_motion)
        fs_motion.connect("leave", self._on_fs_overlay_leave)
        self.hint_overlay.add_controller(fs_motion)
        self.stack.add_named(self.hint_overlay, "console-overlay")

        self.error_page = Adw.StatusPage()
        self.error_page.set_icon_name("dialog-warning-symbolic")
        self.stack.add_named(self.error_page, "error")
        self.stack.set_visible_child_name("error")

        self.append(self.stack)

        # Capture phase: seen before the display's own input handling. Used to
        # coordinate the VM keyboard grab with app keyboard navigation.
        shortcut_keys = Gtk.EventControllerKey()
        shortcut_keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        shortcut_keys.connect("key-pressed", self._on_shortcut_key)
        self.add_controller(shortcut_keys)

        self.bridge.subscribe(self._on_engine_event)
        if Mks is None:
            self._show_error(
                _("Console support is not available"),
                _("libmks could not be loaded ({}). Install libmks or use the Flatpak.").format(
                    _MKS_ERROR
                ),
            )
        else:
            self.connect_display()
            self.show_hint(grab_hint())
        self._sync_initial_pause_state()

    # -- public properties & controls -------------------------------------

    @property
    def auto_resize(self) -> bool:
        return self._auto_resize

    @property
    def auto_resize_available(self) -> bool:
        """False when the guest OS can't follow host window resizes."""
        return self._auto_resize_available

    @property
    def clipboard_enabled(self) -> bool:
        return self._clipboard_enabled

    @property
    def clipboard_available(self) -> bool:
        return self._clipboard_available

    @property
    def state_label(self) -> str:
        return self._vm_state_label

    @property
    def is_paused(self) -> bool:
        return self._is_paused

    def set_auto_resize(self, enabled: bool) -> None:
        enabled = enabled and self._auto_resize_available
        self._auto_resize = enabled
        if Mks is not None and isinstance(self.display_widget, Mks.Display):
            self.display_widget.set_auto_resize(enabled)

    def set_clipboard_enabled(self, enabled: bool) -> None:
        changed = enabled != self._clipboard_enabled
        self._clipboard_enabled = enabled
        self._apply_clipboard()
        if changed and self._clipboard_available:
            self.show_hint(
                _("Clipboard shared with guest") if enabled else _("Clipboard sharing off")
            )

    def focus_display(self) -> None:
        if self.display_widget is not None:
            self.display_widget.grab_focus()

    def _on_shortcut_key(
        self,
        _controller: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        state: Gdk.ModifierType,
    ) -> bool:
        mods = state & (
            Gdk.ModifierType.CONTROL_MASK
            | Gdk.ModifierType.ALT_MASK
            | Gdk.ModifierType.SHIFT_MASK
            | Gdk.ModifierType.SUPER_MASK
        )
        ctrl_alt = mods == (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK)
        if ctrl_alt and keyval in (Gdk.KEY_g, Gdk.KEY_G) and self._on_focus_toolbar is not None:
            # libmks releases the grab on Ctrl+Alt+G. Hand keyboard focus to
            # the toolbar afterwards so the grab and toolbar navigation do not
            # fight over the same key events.
            GLib.idle_add(self._hand_off_to_toolbar)
        return False

    def _hand_off_to_toolbar(self) -> bool:
        if not self._disposed and self._on_focus_toolbar is not None:
            self._on_focus_toolbar()
        return GLib.SOURCE_REMOVE

    def has_display_focus(self) -> bool:
        if self.display_widget is None:
            return False
        if self.display_widget.has_focus():
            return True
        root = self.get_root()
        if root is None:
            return False
        focus = root.get_focus()
        if focus is None:
            return False
        return focus is self.display_widget or focus.is_ancestor(self.display_widget)
