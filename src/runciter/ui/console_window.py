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
from runciter.i18n import _  # noqa: E402
from runciter.ui.console_view import (  # noqa: E402
    GRAB_HINT,
    ConsoleView,
)
from runciter.ui.widgets.console_controls import ConsoleControls  # noqa: E402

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
        self.title_widget = Adw.WindowTitle(title=vm.name, subtitle=_("Console"))
        header.set_title_widget(self.title_widget)

        self.view = ConsoleView(
            app,
            vm,
            close_label="Close",
            on_close=self.close,
            on_state_changed=self._on_state_changed,
            on_clipboard_availability=self._on_clipboard_availability,
        )

        self.controls = ConsoleControls(lambda: self.view, on_fullscreen=self._toggle_fullscreen)
        header.pack_end(self.controls)

        toolbar.add_top_bar(header)
        toolbar.set_content(self.view)
        self.set_content(toolbar)

        key = Gtk.EventControllerKey()
        key.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key)

    def _on_state_changed(self, state_label: str, paused: bool) -> None:
        self.title_widget.set_subtitle(state_label)
        self.controls.set_paused(paused)

    def _on_clipboard_availability(self, available: bool) -> None:
        self.controls.set_clipboard_sensitive(available)

    def _toggle_fullscreen(self) -> None:
        entering = not self.is_fullscreen()
        if entering:
            self.fullscreen()
        else:
            self.unfullscreen()
        self.controls.set_fullscreen(entering)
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
