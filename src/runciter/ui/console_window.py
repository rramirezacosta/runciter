"""Standalone console window: thin Adw.ApplicationWindow wrapping ConsoleView.

Used by the CLI (`runciter console VM`) and when popping an embedded console
out of the main window into its own window.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gtk  # noqa: E402

from runciter.core.models import VmConfig  # noqa: E402
from runciter.ui.console_view import (  # noqa: E402
    GRAB_HINT,
    ConsoleView,
    build_send_key_button,
)
from runciter.ui.widgets import icon, icon_button  # noqa: E402

if TYPE_CHECKING:
    from runciter.app import RunciterApp

__all__ = ["ConsoleWindow", "GRAB_HINT", "open_console"]


class ConsoleWindow(Adw.ApplicationWindow):
    """A standalone VM console window wrapping `ConsoleView`."""

    __gtype_name__ = "RunciterConsoleWindow"

    def __init__(self, app: RunciterApp, vm: VmConfig) -> None:
        super().__init__(application=app)
        self.app = app
        self.vm = vm

        self.set_title(f"{vm.name} — Console")
        self.set_default_size(1024, 720)
        self.connect("close-request", self._on_close_request)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self.title_widget = Adw.WindowTitle(title=vm.name, subtitle="Console")
        header.set_title_widget(self.title_widget)

        self.view = ConsoleView(
            app,
            vm,
            close_label="Close",
            on_close=self.close,
            on_state_changed=self._on_state_changed,
            on_clipboard_availability=self._on_clipboard_availability,
        )

        self.stop_button = icon_button(
            "media-playback-stop-symbolic",
            "destructive-icon",
            tooltip="Shut down guest (graceful)",
        )
        self.stop_button.connect("clicked", lambda *_: self.view.engine_action("stop"))
        header.pack_end(self.stop_button)

        self.fullscreen_button = icon_button(
            "view-fullscreen-symbolic", tooltip="Toggle fullscreen (F11)"
        )
        self.fullscreen_button.connect("clicked", lambda *_: self._toggle_fullscreen())
        header.pack_end(self.fullscreen_button)

        reset_button = icon_button("view-refresh-symbolic", tooltip="Reset guest")
        reset_button.connect("clicked", lambda *_: self.view.engine_action("reset"))
        header.pack_end(reset_button)

        self.pause_button = icon_button("media-playback-pause-symbolic", tooltip="Pause guest")
        self.pause_button.connect("clicked", lambda *_: self.view.toggle_pause())
        header.pack_end(self.pause_button)

        send_key_btn, key_group = build_send_key_button("keys", self.view.send_key_combo)
        self.insert_action_group("keys", key_group)
        header.pack_end(send_key_btn)

        self.fit_button = Gtk.ToggleButton()
        self.fit_button.set_child(icon("zoom-fit-best-symbolic", 16))
        self.fit_button.add_css_class("icon-button")
        self.fit_button.set_tooltip_text("Resize guest resolution to window")
        self.fit_button.connect(
            "toggled", lambda btn: self.view.set_auto_resize(btn.get_active())
        )
        header.pack_end(self.fit_button)

        self.clipboard_button = Gtk.ToggleButton()
        self.clipboard_button.set_child(icon("edit-paste-symbolic", 16))
        self.clipboard_button.add_css_class("icon-button")
        self.clipboard_button.set_tooltip_text("Share clipboard with guest")
        self.clipboard_button.set_active(self.view.clipboard_enabled)
        self.clipboard_button.set_sensitive(self.view.clipboard_available)
        self.clipboard_button.connect(
            "toggled", lambda btn: self.view.set_clipboard_enabled(btn.get_active())
        )
        header.pack_end(self.clipboard_button)

        toolbar.add_top_bar(header)
        toolbar.set_content(self.view)
        self.set_content(toolbar)

        key = Gtk.EventControllerKey()
        key.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key)

    def _on_state_changed(self, state_label: str, paused: bool) -> None:
        self.title_widget.set_subtitle(state_label)
        self.pause_button.set_child(
            icon("media-playback-start-symbolic" if paused else "media-playback-pause-symbolic", 16)
        )
        self.pause_button.set_tooltip_text("Resume guest" if paused else "Pause guest")

    def _on_clipboard_availability(self, available: bool) -> None:
        self.clipboard_button.set_sensitive(available)

    def _toggle_fullscreen(self) -> None:
        entering = not self.is_fullscreen()
        if entering:
            self.fullscreen()
        else:
            self.unfullscreen()
        self.fullscreen_button.set_child(
            icon("view-restore-symbolic" if entering else "view-fullscreen-symbolic", 16)
        )
        if entering:
            self.view.show_hint("Fullscreen — press Ctrl+Alt+G then F11 to exit")

    def _on_key_pressed(
        self, _c: Gtk.EventControllerKey, keyval: int, _keycode: int, _state
    ) -> bool:
        if keyval == Gdk.KEY_F11:
            self._toggle_fullscreen()
            return True
        return False

    def _on_close_request(self, *_args) -> bool:
        self.view.disconnect()
        return False


def open_console(vm: VmConfig) -> int:
    """Entry point used by the CLI (`runciter console VM`)."""
    from runciter.app import RunciterApp

    app = RunciterApp()
    app.console_vm = vm
    return app.run([])
