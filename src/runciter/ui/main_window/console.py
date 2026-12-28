"""Main window embedded console, pop-out console windows, and fullscreen chrome."""

from __future__ import annotations

from typing import TYPE_CHECKING

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import Gdk, Gtk  # noqa: E402

from runciter.core import host  # noqa: E402
from runciter.core.events import VmState  # noqa: E402
from runciter.core.models import VmConfig  # noqa: E402
from runciter.i18n import _  # noqa: E402
from runciter.ui.console_view import ConsoleView  # noqa: E402

if TYPE_CHECKING:
    from runciter.ui.console_window import ConsoleWindow


class WindowConsoleMixin:
    """Console mode switching, fullscreen chrome, keyboard handoff, and pop-outs."""

    def _active_console_view(self) -> ConsoleView | None:
        if self._mode != "console" or self.selected_id is None:
            return None
        return self._console_views.get(self.selected_id)

    def _set_mode(self, mode: str) -> None:
        if mode != "console" and self.is_fullscreen():
            # Leaving the console is not the user exiting fullscreen: keep
            # the per-VM memory so reopening the console restores it.
            self._skip_fullscreen_remember = True
            self._set_console_fullscreen(False, remember=False)
            self._skip_fullscreen_remember = False
        self._mode = mode
        self.content_stack.set_visible_child_name(mode)
        self._header_end_stack.set_visible_child_name(
            "console" if mode == "console" else "overview"
        )
        self._header_end_stack.set_visible(mode != "empty")
        self._back_button.set_visible(mode == "console")
        self.app.set_console_shortcuts_inhibited(mode == "console")
        if mode == "console":
            self._title_revealer.set_reveal_child(True)
        elif mode == "detail":
            self._on_detail_scrolled(self._detail_scroll.get_vadjustment())
        else:
            self._sync_empty_header_title()

    def _sync_empty_header_title(self) -> None:
        if self._mode == "empty":
            self._title_revealer.set_reveal_child(not self.split.get_show_sidebar())

    def _on_sidebar_toggled(self, *_args) -> None:
        self._sync_empty_header_title()
        # Fullscreen temporarily hides the sidebar; don't persist that.
        if self._skip_sidebar_remember or self.is_fullscreen():
            return
        self.app.settings["sidebar_visible"] = self.split.get_show_sidebar()
        self.app.store.save_settings(self.app.settings)

    def _sync_console_controls(self, view: ConsoleView) -> None:
        self._console_controls.sync(view)
        self._apply_console_state_chrome(view.state_label, view.is_paused)

    def _apply_console_state_chrome(self, state_label: str, paused: bool) -> None:
        if self._mode == "console":
            self.window_title.set_subtitle(state_label)
        self._console_controls.set_paused(paused)

    def _apply_fullscreen_chrome(self, entering: bool) -> None:
        self._content_toolbar.set_reveal_top_bars(not entering)
        if entering:
            self.split.set_show_sidebar(False)
        else:
            self.split.set_show_sidebar(self._fullscreen_prev_sidebar)
        self._console_controls.set_fullscreen(entering)
        view = self._active_console_view()
        if view is not None:
            view.set_fullscreen(entering)

    def _on_fullscreened_changed(self, *_args) -> None:
        is_fs = self.is_fullscreen()
        if self._mode == "console" or not is_fs:
            self._apply_fullscreen_chrome(is_fs)
        # The compositor can exit fullscreen on its own; remember that too.
        # Leaving console mode passes remember=False, and by then _mode is
        # no longer "console" when this handler runs.
        if (
            self._mode == "console"
            and self.selected_id is not None
            and not self._skip_fullscreen_remember
        ):
            self.app.remember_console_fullscreen(self.selected_id, is_fs)

    def _set_console_fullscreen(self, entering: bool, *, remember: bool = True) -> None:
        vm_id = self.selected_id
        if entering:
            self._fullscreen_prev_sidebar = self.split.get_show_sidebar()
            # Enter fullscreen first: _on_sidebar_toggled must see it, or the
            # temporary sidebar hiding would be persisted as a user choice.
            self.fullscreen()
            self._skip_sidebar_remember = True
            self._apply_fullscreen_chrome(True)
            self._skip_sidebar_remember = False
            view = self._active_console_view()
            if view is not None:
                view.show_hint(
                    _("Fullscreen — move pointer to top edge or press F11 / Ctrl+Alt+F to exit"),
                    duration_s=4,
                )
        else:
            self.set_focus(None)
            self.unfullscreen()
            self._skip_sidebar_remember = True
            self._apply_fullscreen_chrome(False)
            self._skip_sidebar_remember = False
        if remember and vm_id is not None:
            self.app.remember_console_fullscreen(vm_id, entering)

    def _console_fullscreen_ids(self) -> set[str]:
        return self.app.console_fullscreen_ids()

    def _minimize_from_console(self) -> None:
        self.set_focus(None)
        self.minimize()

    def _toggle_console_fullscreen(self) -> None:
        if self.is_fullscreen():
            self._set_console_fullscreen(False)
        elif self._mode == "console":
            self._set_console_fullscreen(True)

    def _on_key_pressed(
        self, _c: Gtk.EventControllerKey, keyval: int, _keycode: int, state: Gdk.ModifierType
    ) -> bool:
        mods = state & (
            Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK | Gdk.ModifierType.SUPER_MASK
        )
        is_toggle = keyval == Gdk.KEY_F11 or (
            keyval in (Gdk.KEY_f, Gdk.KEY_F)
            and mods == (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK)
        )
        if is_toggle and (self._mode == "console" or self.is_fullscreen()):
            self._toggle_console_fullscreen()
            return True
        if self._mode == "console":
            view = self._active_console_view()
            if view is not None:
                if keyval == Gdk.KEY_F6:
                    # Cycle keyboard focus between the guest and the toolbar.
                    if view.has_display_focus():
                        self._focus_console_toolbar()
                    else:
                        view.focus_display()
                    return True
                if keyval == Gdk.KEY_Escape and not view.has_display_focus():
                    view.focus_display()
                    return True
        return False

    def _focus_console_toolbar(self) -> None:
        if hasattr(self, "_console_controls"):
            self._console_controls.focus_first()

    def _dispose_console_view(self, vm_id: str) -> None:
        view = self._console_views.pop(vm_id, None)
        if view is not None:
            view.disconnect()
            self._console_stack.remove(view)

    def show_overview(self) -> None:
        """Switch from embedded console back to the selected VM's overview."""
        view = self._active_console_view()
        if view is not None:
            view.capture_thumbnail()
        if self.selected_id is None:
            self._set_mode("empty")
            return
        self.window_title.set_subtitle(_("Overview"))
        self._set_mode("detail")
        self.detail.refresh_preview()
        last_tick = self._last_stats.get(self.selected_id)
        if last_tick is not None:
            self.detail.update_stats(last_tick)
        if self.states.get(self.selected_id) in (
            VmState.STOPPED,
            VmState.ERROR,
            VmState.HIBERNATED,
        ):
            self._dispose_console_view(self.selected_id)

    def _popout_console(self) -> None:
        vm_id = self.selected_id
        if vm_id is None:
            return
        try:
            vm = self.store.load(vm_id)
        except (OSError, ValueError):
            return
        existing_view = self._console_views.get(vm_id)
        auto_resize = existing_view.auto_resize if existing_view is not None else False
        clipboard_enabled = existing_view.clipboard_enabled if existing_view is not None else True
        self._dispose_console_view(vm_id)
        self.show_overview()
        self._open_console_window(vm, auto_resize=auto_resize, clipboard_enabled=clipboard_enabled)

    def _open_console_window(
        self,
        vm: VmConfig,
        *,
        auto_resize: bool = False,
        clipboard_enabled: bool = True,
    ) -> None:
        existing = self._popout_consoles.get(vm.id)
        if existing is not None:
            existing.present()
            return
        from runciter.ui.console_window import ConsoleWindow

        win = ConsoleWindow(
            self.app,
            vm,
            on_attach=lambda vid=vm.id: self._attach_console_window(vid),
        )
        win.view.set_auto_resize(auto_resize)
        win.view.set_clipboard_enabled(clipboard_enabled)
        win.controls.sync(win.view)
        self._popout_consoles[vm.id] = win

        def on_closed(*_args) -> None:
            if self._popout_consoles.get(vm.id) is win:
                self._popout_consoles.pop(vm.id, None)
            if self.selected_id == vm.id:
                self.detail.refresh_preview()

        win.connect("destroy", on_closed)
        win.present()

    def _attach_console_window(self, vm_id: str) -> None:
        win = self._popout_consoles.pop(vm_id, None)
        auto_resize = False
        clipboard_enabled = True
        if win is not None:
            auto_resize = win.view.auto_resize
            clipboard_enabled = win.view.clipboard_enabled
            win.view.disconnect()
            win.close()
        self.set_visible(True)
        self.present()
        self.open_console_for(vm_id)
        view = self._console_views.get(vm_id)
        if view is not None:
            view.set_auto_resize(auto_resize)
            view.set_clipboard_enabled(clipboard_enabled)
            if self._mode == "console" and self.selected_id == vm_id:
                self._sync_console_controls(view)

    def _close_popout_console(self, vm_id: str) -> None:
        win = self._popout_consoles.pop(vm_id, None)
        if win is not None:
            win.view.disconnect()
            win.close()

    def open_console_for(self, vm_id: str) -> None:
        popout = self._popout_consoles.get(vm_id)
        if popout is not None:
            popout.present()
            return
        state = self.states.get(vm_id, VmState.STOPPED)
        if state == VmState.HIBERNATED:
            self._toast(_("Resume the VM from disk to open its console"))
            return
        if state not in (VmState.RUNNING, VmState.PAUSED) and vm_id not in self._console_views:
            self._toast(_("Run the VM to open its console"))
            return
        runtime_state = self.store.read_state(vm_id)
        display_mode = runtime_state.get("display")
        if display_mode in ("gtk", "sdl"):
            if self._dbus_display is False:
                reason = _("embedded console needs qemu-ui-dbus")
            elif not host.libmks_available():
                reason = _("embedded console needs libmks >= 1.0 (or use the Flatpak)")
            else:
                reason = _("VM was started with native display")
            self._toast(
                _("Using QEMU's native {} window ({})").format(display_mode.upper(), reason)
            )
            self._set_mode("detail")
            return
        try:
            vm = self.store.load(vm_id)
        except (OSError, ValueError):
            return
        if self.selected_id != vm_id:
            self.select_vm(vm_id)
        view = self._console_views.get(vm_id)
        if view is None:
            view = ConsoleView(
                self.app,
                vm,
                close_label=_("Back to Overview"),
                on_close=self.show_overview,
                on_state_changed=lambda label_text, paused, vid=vm_id: self._on_console_view_state(
                    vid, label_text, paused
                ),
                on_clipboard_availability=lambda avail, vid=vm_id: (
                    self._on_console_clipboard_availability(vid, avail)
                ),
                on_exit_fullscreen=lambda: self._set_console_fullscreen(False),
                on_minimize=self._minimize_from_console,
                on_thumbnail_updated=lambda vid=vm_id: (
                    self.detail.refresh_preview() if self.selected_id == vid else None
                ),
                on_focus_toolbar=self._focus_console_toolbar,
            )
            self._console_views[vm_id] = view
            self._console_stack.add_named(view, vm_id)
        self._console_stack.set_visible_child_name(vm_id)
        self.window_title.set_title(vm.name)
        self._set_mode("console")
        self._sync_console_controls(view)
        view.focus_display()
        if vm_id in self._console_fullscreen_ids() and not self.is_fullscreen():
            self._set_console_fullscreen(True, remember=False)

    def _on_console_view_state(self, vm_id: str, state_label: str, paused: bool) -> None:
        if self._mode == "console" and self.selected_id == vm_id:
            self._apply_console_state_chrome(state_label, paused)

    def _on_console_clipboard_availability(self, vm_id: str, available: bool) -> None:
        if self._mode == "console" and self.selected_id == vm_id:
            self._console_controls.set_clipboard_sensitive(available)

    def _dispose_all_consoles(self) -> None:
        self.app.set_console_shortcuts_inhibited(False)
        for vm_id in list(self._console_views):
            self._dispose_console_view(vm_id)
        for vm_id in list(self._popout_consoles):
            self._close_popout_console(vm_id)
