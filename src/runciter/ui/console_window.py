"""Standalone console window: thin Adw.ApplicationWindow wrapping ConsoleView.

Used by the CLI (`runciter console VM`) and when popping an embedded console
out of the main window into its own window.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gio, Gtk  # noqa: E402

from runciter.core.models import VmConfig  # noqa: E402
from runciter.i18n import _  # noqa: E402
from runciter.ui.console_view import (  # noqa: E402
    ConsoleView,
    grab_hint,
)
from runciter.ui.widgets.console_controls import ConsoleControls  # noqa: E402

if TYPE_CHECKING:
    from runciter.app import RunciterApp

__all__ = ["ConsoleWindow", "grab_hint", "open_console"]


class ConsoleWindow(Adw.ApplicationWindow):
    """A standalone VM console window wrapping `ConsoleView`."""

    __gtype_name__ = "RunciterConsoleWindow"

    def __init__(
        self,
        app: RunciterApp,
        vm: VmConfig,
        *,
        on_attach: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(application=app)
        self.app = app
        self.vm = vm

        self.set_title(_("{} — Console").format(vm.name))
        self.set_default_size(1024, 720)
        self.connect("close-request", self._on_close_request)

        toolbar = Adw.ToolbarView()
        self._toolbar = toolbar
        header = Adw.HeaderBar()
        self.title_widget = Adw.WindowTitle(title=vm.name, subtitle=_("Console"))
        header.set_title_widget(self.title_widget)

        self.view = ConsoleView(
            app,
            vm,
            close_label=_("Close"),
            on_close=self.close,
            on_state_changed=self._on_state_changed,
            on_clipboard_availability=self._on_clipboard_availability,
            on_exit_fullscreen=lambda: self._set_fullscreen(False),
            on_minimize=self._minimize_window,
            on_thumbnail_updated=self._on_thumbnail_updated,
            on_focus_toolbar=lambda: self.controls.focus_first(),
        )

        self.controls = ConsoleControls(
            lambda: self.view,
            on_attach=on_attach,
            on_fullscreen=self._toggle_fullscreen,
        )
        self.controls.sync(self.view)
        header.pack_end(self.controls)

        toolbar.add_top_bar(header)
        toolbar.set_content(self.view)
        self.set_content(toolbar)

        key = Gtk.EventControllerKey()
        key.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        key.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key)
        self.connect("notify::fullscreened", self._on_fullscreened_changed)
        self._restore_pending = True
        self.connect("map", self._on_first_map)

    def _on_first_map(self, *_args) -> None:
        """Restore the per-VM fullscreen mode the first time the window maps."""
        if not self._restore_pending:
            return
        self._restore_pending = False
        if self.vm.id in self.app.console_fullscreen_ids() and not self.is_fullscreen():
            self._set_fullscreen(True, remember=False)

    def _on_state_changed(self, state_label: str, paused: bool) -> None:
        self.title_widget.set_subtitle(state_label)
        self.controls.set_paused(paused)

    def _on_clipboard_availability(self, available: bool) -> None:
        self.controls.set_clipboard_sensitive(available)

    def _on_thumbnail_updated(self) -> None:
        main_window = self.app.window
        if main_window is not None and main_window.selected_id == self.vm.id:
            main_window.detail.refresh_preview()

    def _apply_fullscreen_chrome(self, entering: bool) -> None:
        self._toolbar.set_reveal_top_bars(not entering)
        self.controls.set_fullscreen(entering)
        self.view.set_fullscreen(entering)

    def _on_fullscreened_changed(self, *_args) -> None:
        is_fs = self.is_fullscreen()
        self._apply_fullscreen_chrome(is_fs)
        if not self._restore_pending and is_fs != (self.vm.id in self.app.console_fullscreen_ids()):
            self.app.remember_console_fullscreen(self.vm.id, is_fs)

    def _set_fullscreen(self, entering: bool, *, remember: bool = True) -> None:
        if entering:
            self._apply_fullscreen_chrome(True)
            self.fullscreen()
            self.view.show_hint(
                _("Fullscreen — move pointer to top edge or press F11 / Ctrl+Alt+F to exit"),
                duration_s=4,
            )
        else:
            self.set_focus(None)
            self.unfullscreen()
            self._apply_fullscreen_chrome(False)
        if remember:
            self.app.remember_console_fullscreen(self.vm.id, entering)

    def _minimize_window(self) -> None:
        self.set_focus(None)
        self.minimize()

    def _toggle_fullscreen(self) -> None:
        self._set_fullscreen(not self.is_fullscreen())

    def _on_key_pressed(
        self, _c: Gtk.EventControllerKey, keyval: int, _keycode: int, state: Gdk.ModifierType
    ) -> bool:
        mods = state & (
            Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK | Gdk.ModifierType.SUPER_MASK
        )
        if keyval == Gdk.KEY_F11 or (
            keyval in (Gdk.KEY_f, Gdk.KEY_F)
            and mods == (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK)
        ):
            self._toggle_fullscreen()
            return True
        if keyval == Gdk.KEY_F6:
            # Cycle keyboard focus between the guest and the toolbar.
            if self.view.has_display_focus():
                self.controls.focus_first()
            else:
                self.view.focus_display()
            return True
        if keyval == Gdk.KEY_Escape and not self.view.has_display_focus():
            self.view.focus_display()
            return True
        return False

    def _on_close_request(self, *_args) -> bool:
        self.view.disconnect()
        return False


def open_console(vm: VmConfig) -> int:
    """Entry point used by the CLI (`runciter console VM`)."""
    from runciter.app import RunciterApp

    app = RunciterApp(flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.stop_vms_on_shutdown = False
    app.console_vm = vm
    return app.run([])
