"""Main application window: VM library sidebar + selected VM overview."""

from __future__ import annotations

import asyncio
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Pango", "1.0")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from runciter.core import host, os_detect, storage  # noqa: E402
from runciter.core.events import (  # noqa: E402
    ErrorEvent,
    Event,
    LogLine,
    OsDetected,
    StateChanged,
    StatsTick,
    VmState,
)
from runciter.core.models import VmConfig, utc_now  # noqa: E402
from runciter.i18n import _, ngettext  # noqa: E402
from runciter.ui.console_view import ConsoleView  # noqa: E402
from runciter.ui.detail_pane import VmDetail  # noqa: E402
from runciter.ui.welcome_pane import WelcomePane  # noqa: E402
from runciter.ui.widgets import (  # noqa: E402
    VmRow,
    button,
    icon_button,
    label,
)
from runciter.ui.widgets.console_controls import ConsoleControls  # noqa: E402

if TYPE_CHECKING:
    from runciter.app import RunciterApp
    from runciter.ui.console_window import ConsoleWindow

_RUNNING_STATES = (VmState.RUNNING, VmState.PAUSED, VmState.STARTING, VmState.STOPPING)


class MainWindow(Adw.ApplicationWindow):
    """The one window of the app: library on the left, overview on the right."""

    __gtype_name__ = "RunciterMainWindow"

    def __init__(self, app: RunciterApp) -> None:
        super().__init__(application=app)
        self.app = app
        self.store = app.store
        self.bridge = app.bridge
        self.gl_supported = host.gl_available()
        self.rows: dict[str, VmRow] = {}
        self.states: dict[str, VmState] = {}
        self._last_stats: dict[str, StatsTick] = {}
        self._os_detect_pending: set[str] = set()
        self._console_views: dict[str, ConsoleView] = {}
        self._popout_consoles: dict[str, ConsoleWindow] = {}
        self._mode = "empty"
        self._fullscreen_prev_sidebar = True
        self._skip_fullscreen_remember = False
        self._skip_sidebar_remember = False
        self._any_running = False
        self._filter_needle: str | None = None
        self._sort_mode = str(app.settings.get("sidebar_sort", "running"))
        if self._sort_mode not in ("running", "name", "recent"):
            self._sort_mode = "running"
        self.selected_id: str | None = None
        self._crash_dialogs: dict[str, Adw.AlertDialog] = {}
        self.detail = VmDetail(self)
        self._dbus_display: bool | None = None
        self._prewarm_host_probes()

        self.set_title(_("Runciter"))
        self.set_default_size(1180, 760)
        self.set_size_request(760, 540)
        self._allow_close = False
        self.connect("close-request", self._on_close_request)

        key = Gtk.EventControllerKey()
        key.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        key.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key)
        self.connect("notify::fullscreened", self._on_fullscreened_changed)

        self._install_actions()
        self._build_ui()

        if app.theme is not None:
            app.theme.subscribe(self.detail.apply_palette)
            app.theme.subscribe(self.welcome.refresh_theme)
        self.bridge.subscribe(self._on_engine_event)
        saved_id = str(app.settings.get("selected_vm", ""))
        self.reload_vms()
        if saved_id and saved_id in self.rows:
            self.select_vm(saved_id)
        self._reconcile()

    # -- UI construction -------------------------------------------------

    def _prewarm_host_probes(self) -> None:
        """Run the QEMU display/audio probes off the GTK thread once at startup.

        Several UI paths consult them synchronously; warming the caches here
        keeps the first wizard/console open from blocking on a subprocess.
        """

        def cache_display(available: bool) -> None:
            self._dbus_display = available

        self.bridge.submit(asyncio.to_thread(host.prewarm_probes), on_done=cache_display)

    def _build_ui(self) -> None:
        self.split = Adw.OverlaySplitView()
        self.split.set_show_sidebar(bool(self.app.settings.get("sidebar_visible", True)))
        self.split.set_sidebar_width_fraction(0.235)
        self.split.set_min_sidebar_width(260)
        self.split.set_max_sidebar_width(300)
        self.split.set_sidebar(self._build_sidebar())
        self.split.set_content(self._build_content())
        self.split.connect("notify::show-sidebar", self._on_sidebar_toggled)
        self.set_content(self.split)

    def _build_brand(self) -> Gtk.Box:
        brand = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        brand.set_valign(Gtk.Align.CENTER)
        title = label(_("Runciter"), "brand-title")
        brand.append(title)
        return brand

    def _build_main_menu(self) -> Gtk.MenuButton:
        menu_button = Gtk.MenuButton()
        menu_button.set_icon_name("open-menu-symbolic")
        menu_button.add_css_class("icon-button")
        menu_button.set_tooltip_text(_("Main menu"))
        menu = Gio.Menu()
        menu.append(_("New VM"), "win.new-vm")
        menu.append(_("Preferences"), "app.preferences")
        menu.append(_("Keyboard Shortcuts"), "app.shortcuts")
        menu.append(_("About Runciter"), "app.about")
        menu.append(_("Quit"), "app.quit")
        menu_button.set_menu_model(menu)
        return menu_button

    def _build_sidebar(self) -> Adw.ToolbarView:
        toolbar = Adw.ToolbarView()
        toolbar.add_css_class("sidebar-pane")

        header = Adw.HeaderBar()
        header.add_css_class("sidebar-header")
        header.set_title_widget(self._build_brand())
        header.pack_end(self._build_main_menu())
        toolbar.add_top_bar(header)

        side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        self.search_entry = Gtk.SearchEntry()
        self.search_entry.add_css_class("sidebar-search")
        self.search_entry.set_placeholder_text(_("Search VMs"))
        self.search_entry.set_margin_start(12)
        self.search_entry.set_margin_end(12)
        self.search_entry.set_margin_top(4)
        self.search_entry.set_margin_bottom(12)
        self.search_entry.connect("search-changed", lambda *_: self._filter_rows())
        self.search_entry.connect("stop-search", self._on_search_stopped)
        side.append(self.search_entry)

        caption_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        caption_row.set_margin_start(16)
        caption_row.set_margin_end(16)
        caption_row.set_margin_bottom(4)
        caption_row.append(label(_("VIRTUAL MACHINES"), "section-caption"))
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        caption_row.append(spacer)
        self.count_label = label("0", "sidebar-count")
        caption_row.append(self.count_label)
        sort_button = Gtk.MenuButton()
        sort_button.set_icon_name("view-sort-descending-symbolic")
        sort_button.add_css_class("sidebar-sort")
        sort_button.set_tooltip_text(_("Sort virtual machines"))
        sort_menu = Gio.Menu()
        for sort_label, value in (
            (_("Running first"), "running"),
            (_("Name"), "name"),
            (_("Recently used"), "recent"),
        ):
            item = Gio.MenuItem.new(sort_label, None)
            item.set_action_and_target_value("win.sort", GLib.Variant("s", value))
            sort_menu.append_item(item)
        sort_button.set_menu_model(sort_menu)
        caption_row.append(sort_button)
        side.append(caption_row)

        self.listbox = Gtk.ListBox()
        self.listbox.add_css_class("vm-list")
        self.listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.listbox.set_activate_on_single_click(True)
        self.listbox.set_sort_func(self._sort_rows)
        self.listbox.set_header_func(self._update_row_header)
        self.listbox.connect("row-selected", self._on_row_selected)

        self._search_empty = label(_("No matching VMs"), "sidebar-empty", xalign=0.5)
        self._search_empty.set_halign(Gtk.Align.CENTER)
        self._search_empty.set_valign(Gtk.Align.START)
        self.listbox.set_placeholder(self._search_empty)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_vexpand(True)
        scrolled.set_child(self.listbox)
        side.append(scrolled)

        footer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        footer.set_margin_start(12)
        footer.set_margin_end(12)
        footer.set_margin_top(8)
        footer.set_margin_bottom(14)
        new_button = button(_("New VM"), "list-add-symbolic", "new-vm-button")
        new_button.set_hexpand(True)
        new_button.connect("clicked", lambda *_: self.activate_action("win.new-vm", None))
        footer.append(new_button)
        side.append(footer)

        toolbar.set_content(side)
        return toolbar

    def _build_content(self) -> Adw.ToolbarView:
        toolbar = Adw.ToolbarView()
        toolbar.add_css_class("content-pane")
        self._content_toolbar = toolbar

        header = Adw.HeaderBar()
        header.add_css_class("content-header")

        sidebar_toggle = icon_button("sidebar-show-symbolic", tooltip=_("Toggle sidebar"))
        sidebar_toggle.connect(
            "clicked", lambda *_: self.split.set_show_sidebar(not self.split.get_show_sidebar())
        )
        header.pack_start(sidebar_toggle)

        self._back_button = icon_button("go-previous-symbolic", tooltip=_("Back to overview"))
        self._back_button.set_visible(False)
        self._back_button.connect("clicked", lambda *_: self.show_overview())
        header.pack_start(self._back_button)

        self.window_title = Adw.WindowTitle(title="", subtitle="")
        self._title_revealer = Gtk.Revealer()
        self._title_revealer.set_transition_type(Gtk.RevealerTransitionType.CROSSFADE)
        self._title_revealer.set_transition_duration(150)
        self._title_revealer.set_child(self.window_title)
        header.set_title_widget(self._title_revealer)

        self._header_end_stack = Gtk.Stack()
        self._header_end_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self._header_end_stack.set_transition_duration(140)
        self._header_end_stack.set_hhomogeneous(False)

        self.edit_button = button(_("Edit"), "emblem-system-symbolic", "pill-button")
        self.edit_button.connect("clicked", lambda *_: self.activate_action("win.edit", None))
        self._header_end_stack.add_named(self.edit_button, "overview")
        self._header_end_stack.add_named(self._build_console_controls(), "console")
        self._header_end_stack.set_visible_child_name("overview")
        header.pack_end(self._header_end_stack)
        toolbar.add_top_bar(header)

        self.toast_overlay = Adw.ToastOverlay()
        self.content_stack = Gtk.Stack()
        self.content_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.content_stack.set_transition_duration(180)

        # empty / welcome page
        self.welcome = WelcomePane(self)
        self.content_stack.add_named(self.welcome, "empty")

        # detail page
        clamp = Adw.Clamp()
        clamp.set_maximum_size(980)
        clamp.set_tightening_threshold(820)
        clamp.set_child(self.detail)
        detail_scroll = Gtk.ScrolledWindow()
        detail_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        detail_scroll.set_vexpand(True)
        detail_scroll.set_child(clamp)
        self._detail_scroll = detail_scroll
        detail_scroll.get_vadjustment().connect("value-changed", self._on_detail_scrolled)
        self.content_stack.add_named(detail_scroll, "detail")

        # embedded console page (one cached ConsoleView per running VM)
        self._console_stack = Gtk.Stack()
        self._console_stack.set_hexpand(True)
        self._console_stack.set_vexpand(True)
        self.content_stack.add_named(self._console_stack, "console")

        self.toast_overlay.set_child(self.content_stack)
        toolbar.set_content(self.toast_overlay)
        return toolbar

    def _build_console_controls(self) -> ConsoleControls:
        self._console_controls = ConsoleControls(
            lambda: self._active_console_view(),
            on_popout=self._popout_console,
            on_fullscreen=lambda: self._toggle_console_fullscreen(),
        )
        return self._console_controls

    # -- actions -----------------------------------------------------------

    def _install_actions(self) -> None:
        group = Gio.SimpleActionGroup()
        for name in (
            "new-vm",
            "start",
            "stop",
            "force-stop",
            "pause",
            "resume",
            "hibernate",
            "restore-hibernate",
            "discard-hibernate",
            "toggle-run",
            "console",
            "edit",
            "delete",
            "snapshot",
            "show-files",
            "search",
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", getattr(self, f"_act_{name.replace('-', '_')}"))
            group.add_action(action)
        edit_page = Gio.SimpleAction.new("edit-page", GLib.VariantType.new("s"))
        edit_page.connect("activate", self._act_edit_page)
        group.add_action(edit_page)
        self._sort_action = Gio.SimpleAction.new_stateful(
            "sort", GLib.VariantType.new("s"), GLib.Variant("s", self._sort_mode)
        )
        self._sort_action.connect("activate", self._on_sort_mode)
        group.add_action(self._sort_action)
        self.insert_action_group("win", group)

    def open_new_vm_wizard(
        self,
        *,
        preset_id: str | None = None,
        iso_path: Path | None = None,
        existing_disk: Path | None = None,
        use_existing_disk: bool = False,
    ) -> None:
        from runciter.ui.wizard import NewVmWizard

        NewVmWizard(
            self,
            preset_id=preset_id,
            iso_path=iso_path,
            existing_disk=existing_disk,
            use_existing_disk=use_existing_disk,
        ).present(self)

    def _act_new_vm(self, *_args) -> None:
        self.open_new_vm_wizard()

    def _act_start(self, *_args) -> None:
        vm = self._selected_vm()
        if vm is None or self.bridge.manager is None:
            return
        if self.states.get(vm.id) == VmState.HIBERNATED:
            self._toast(_("Resume the VM from disk, or discard its saved state"))
            return
        self.bridge.submit(
            self.bridge.manager.start(vm.id),
            on_error=lambda exc: self._error_toast(
                _("Could not start {}: {}").format(vm.name, _first_line(exc)), exc
            ),
        )

    def _act_stop(self, *_args) -> None:
        vm = self._selected_vm()
        if vm is None or self.bridge.manager is None:
            return
        self.bridge.submit(
            self.bridge.manager.stop(vm.id),
            on_error=lambda exc: self._error_toast(
                _("Could not stop {}: {}").format(vm.name, _first_line(exc)), exc
            ),
        )

    def _act_force_stop(self, *_args) -> None:
        vm = self._selected_vm()
        if vm is None or self.bridge.manager is None:
            return
        dialog = Adw.AlertDialog(
            heading=_("Force stop “{}”?").format(vm.name),
            body=(
                _(
                    "This terminates QEMU immediately, like pulling the power cord. "
                    "Unsaved data in the guest may be lost."
                )
            ),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("force", _("Force Stop"))
        dialog.set_response_appearance("force", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")

        def on_response(_d: Adw.AlertDialog, response: str) -> None:
            if response != "force" or self.bridge.manager is None:
                return
            self.bridge.submit(
                self.bridge.manager.stop(vm.id, force=True),
                on_error=lambda exc: self._error_toast(
                    _("Could not force stop {}: {}").format(vm.name, _first_line(exc)), exc
                ),
            )

        dialog.connect("response", on_response)
        dialog.present(self)

    def _act_pause(self, *_args) -> None:
        vm = self._selected_vm()
        if vm is None or self.bridge.manager is None:
            return
        self.bridge.submit(
            self.bridge.manager.pause(vm.id),
            on_error=lambda exc: self._error_toast(
                _("Could not pause {}: {}").format(vm.name, _first_line(exc)), exc
            ),
        )

    def _act_resume(self, *_args) -> None:
        vm = self._selected_vm()
        if vm is None or self.bridge.manager is None:
            return
        self.bridge.submit(
            self.bridge.manager.resume(vm.id),
            on_error=lambda exc: self._error_toast(
                _("Could not resume {}: {}").format(vm.name, _first_line(exc)), exc
            ),
        )

    def _act_toggle_run(self, *_args) -> None:
        vm = self._selected_vm()
        if vm is None:
            return
        state = self.states.get(vm.id)
        if state in (VmState.RUNNING, VmState.PAUSED):
            self._act_stop()
        elif state == VmState.HIBERNATED:
            self._act_restore_hibernate()
        else:
            self._act_start()

    def _act_hibernate(self, *_args) -> None:
        vm = self._selected_vm()
        if vm is None or self.bridge.manager is None:
            return
        if self.states.get(vm.id) not in (VmState.RUNNING, VmState.PAUSED):
            self._toast(_("Hibernate needs a running VM"))
            return
        if self.store.read_state(vm.id).get("gl"):
            self._toast(_("Hibernate needs 3D acceleration off; restart the VM with GL off"))
            return
        dialog = Adw.AlertDialog(
            heading=_("Hibernate “{}”?").format(vm.name),
            body=_(
                "The VM will be paused, its memory written to disk, and QEMU will exit. "
                "The saved state contains guest memory, so protect it like a disk image."
            ),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("hibernate", _("Hibernate"))
        dialog.set_response_appearance("hibernate", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("cancel")

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            if response != "hibernate" or self.bridge.manager is None:
                return
            self.bridge.submit(
                self.bridge.manager.hibernate(vm.id),
                on_error=lambda exc: self._error_toast(
                    _("Could not hibernate {}: {}").format(vm.name, _first_line(exc)), exc
                ),
            )

        dialog.connect("response", on_response)
        dialog.present(self)

    def _act_restore_hibernate(self, *_args) -> None:
        vm = self._selected_vm()
        if vm is None or self.bridge.manager is None:
            return
        self.bridge.submit(
            self.bridge.manager.restore(vm.id),
            on_error=lambda exc: self._error_toast(
                _("Could not resume {}: {}").format(vm.name, _first_line(exc)), exc
            ),
        )

    def _act_discard_hibernate(self, *_args) -> None:
        vm = self._selected_vm()
        if vm is None or self.bridge.manager is None:
            return
        dialog = Adw.AlertDialog(
            heading=_("Discard the saved state of “{}”?").format(vm.name),
            body=_("The VM will boot normally afterwards. This cannot be undone."),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("discard", _("Discard"))
        dialog.set_response_appearance("discard", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            if response != "discard" or self.bridge.manager is None:
                return
            self.bridge.submit(
                self.bridge.manager.discard_hibernate(vm.id),
                on_error=lambda exc: self._error_toast(
                    _("Could not discard the saved state: {}").format(_first_line(exc)), exc
                ),
            )

        dialog.connect("response", on_response)
        dialog.present(self)

    def _act_console(self, *_args) -> None:
        vm = self._selected_vm()
        if vm is None:
            return
        self.open_console_for(vm.id)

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

    def _act_edit(self, *_args) -> None:
        self._open_settings()

    def _act_edit_page(self, _action: Gio.SimpleAction, param: GLib.Variant) -> None:
        self._open_settings(param.get_string())

    def _open_settings(self, page: str | None = None) -> None:
        vm = self._selected_vm()
        if vm is None:
            return
        from runciter.ui.settings_window import SettingsDialog

        SettingsDialog(self, vm, initial_page=page).present(self)

    def _act_delete(self, *_args) -> None:
        vm = self._selected_vm()
        if vm is None:
            return
        if self.states.get(vm.id) in _RUNNING_STATES:
            self._toast(_("Stop the VM before deleting it"))
            return
        external = self.store.external_disk_paths(vm)
        body = _("The VM configuration, internal disks and snapshots will be permanently deleted.")
        if self.store.vm_dir(vm.id).joinpath("hibernate").is_dir():
            body += " " + _("Its saved hibernation state will also be deleted.")
        if external:
            paths_text = "\n".join(f"• {p}" for p, _managed in external)
            body += "\n\n" + _("External disk images:\n{}").format(paths_text)
        dialog = Adw.AlertDialog(heading=_("Delete “{}”?").format(vm.name), body=body)
        delete_ext_check: Gtk.CheckButton | None = None
        if external:
            delete_ext_check = Gtk.CheckButton(
                label=ngettext(
                    "Also delete the external disk image",
                    "Also delete {} external disk images",
                    len(external),
                ).format(len(external))
            )
            delete_ext_check.set_active(all(managed for _p, managed in external))
            dialog.set_extra_child(delete_ext_check)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("delete", _("Delete"))
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            if response != "delete":
                return
            if self.states.get(vm.id) in _RUNNING_STATES:
                self._toast(_("Stop the VM before deleting it"))
                return
            self._dispose_console_view(vm.id)
            self._close_popout_console(vm.id)
            remove_ext = delete_ext_check.get_active() if delete_ext_check is not None else False
            # Deleting external disk images cannot be undone, so those
            # deletions stay permanent; everything else gets an undo toast.
            if remove_ext:
                self._delete_vm_permanently(vm, remove_external_disks=True)
            else:
                self._delete_vm_with_undo(vm)

        dialog.connect("response", on_response)
        dialog.present(self)

    def _delete_vm_permanently(self, vm: VmConfig, *, remove_external_disks: bool) -> None:
        async def delete_vm() -> None:
            # Removing multi-GB disk images must stay off the GTK thread,
            # and the engine registry is owned by the engine loop.
            await asyncio.to_thread(
                self.store.delete, vm.id, remove_external_disks=remove_external_disks
            )
            manager = self.bridge.manager
            if manager is not None:
                manager.forget(vm.id)

        def deleted(_result: object) -> None:
            if self.selected_id == vm.id:
                self.selected_id = None
            self.reload_vms()
            self._toast(_("Deleted {}").format(vm.name))

        self.bridge.submit(
            delete_vm(),
            on_done=deleted,
            on_error=lambda exc: self._error_toast(
                _("Could not delete {}: {}").format(vm.name, _first_line(exc)), exc
            ),
        )

    def _delete_vm_with_undo(self, vm: VmConfig) -> None:
        """Hide the VM now and finish deleting it when the undo toast expires."""
        try:
            self.store.stage_delete(vm.id)
        except OSError as exc:
            self._error_toast(_("Could not delete {}: {}").format(vm.name, _first_line(exc)), exc)
            return
        manager = self.bridge.manager
        if manager is not None:
            self.bridge.submit(manager.forget_vm(vm.id))
        if self.selected_id == vm.id:
            self.selected_id = None
        self.reload_vms()

        toast = Adw.Toast(title=_("Deleted {}").format(vm.name))
        toast.set_use_markup(False)
        toast.set_button_label(_("Undo"))
        toast.set_timeout(8)
        undone = False

        def undo(*_args) -> None:
            nonlocal undone
            undone = True
            try:
                self.store.unstage_delete(vm.id)
            except OSError as exc:
                self._error_toast(
                    _("Could not restore {}: {}").format(vm.name, _first_line(exc)), exc
                )
                return
            self.reload_vms()
            self.select_vm(vm.id)

        def dismissed(*_args) -> None:
            if undone:
                return
            self.bridge.submit(
                asyncio.to_thread(self.store.delete, vm.id),
                on_error=lambda exc: self._error_toast(
                    _("Could not delete {}: {}").format(vm.name, _first_line(exc)), exc
                ),
            )

        toast.connect("button-clicked", undo)
        toast.connect("dismissed", dismissed)
        self.toast_overlay.add_toast(toast)

    def _act_snapshot(self, *_args) -> None:
        vm = self._selected_vm()
        if vm is None:
            return
        if self.states.get(vm.id) in _RUNNING_STATES:
            self._toast(_("Shut down the VM to create a snapshot"))
            return
        if self.states.get(vm.id) == VmState.HIBERNATED:
            self._toast(_("Restore or discard the saved state before creating a snapshot"))
            return
        if not vm.disks:
            return
        dialog = Adw.AlertDialog(heading=_("New snapshot"), body=_("Name for this snapshot:"))
        entry = Gtk.Entry()
        entry.set_placeholder_text(_("e.g. Before upgrade"))
        entry.set_activates_default(True)
        dialog.set_extra_child(entry)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("create", _("Create"))
        dialog.set_response_appearance("create", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("create")

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            name = entry.get_text().strip()
            if response != "create" or not name:
                return
            if self.states.get(vm.id) in _RUNNING_STATES:
                self._toast(_("Shut down the VM to create a snapshot"))
                return
            if self.states.get(vm.id) == VmState.HIBERNATED:
                self._toast(_("Restore or discard the saved state before creating a snapshot"))
                return
            disk = self.store.resolve_path(vm, vm.disks[0].path)
            self.bridge.submit(
                storage.create_snapshot(disk, name),
                on_done=lambda _r: self._after_snapshot(vm),
                on_error=lambda exc: self._error_toast(
                    _("Snapshot failed: {}").format(_first_line(exc)), exc
                ),
            )

        dialog.connect("response", on_response)
        dialog.present(self)

    def _after_snapshot(self, vm: VmConfig) -> None:
        self._toast(_("Snapshot created"))
        if self.selected_id == vm.id:
            self.detail.load(vm, self.states.get(vm.id, VmState.STOPPED))

    def _act_show_files(self, *_args) -> None:
        self.show_in_files()

    def show_in_files(self) -> None:
        vm = self._selected_vm()
        if vm is None:
            return
        folder = self.store.vm_dir(vm.id)
        try:
            Gtk.show_uri(self, folder.as_uri(), Gdk_CURRENT_TIME())
        except Exception:
            self._toast(_("VM folder: {}").format(folder))

    def _act_search(self, *_args) -> None:
        self.search_entry.grab_focus()

    # -- engine events -------------------------------------------------------

    def _reconcile(self) -> None:
        manager = self.bridge.manager
        if manager is None:
            return
        self.bridge.submit(
            manager.reconcile(),
            on_done=self._on_reconciled,
            on_error=lambda exc: self._error_toast(
                _("Could not restore running VMs: {}").format(_first_line(exc)), exc
            ),
        )

    def _on_reconciled(self, attached: list[str]) -> None:
        # attach() publishes StateChanged events, and the bridge delivers them
        # to _apply_state: nothing is read from the engine thread here.
        if attached:
            self._toast(
                ngettext(
                    "Re-attached to {} running VM",
                    "Re-attached to {} running VMs",
                    len(attached),
                ).format(len(attached))
            )

    def _on_engine_event(self, event: Event) -> None:
        if isinstance(event, StateChanged):
            self._apply_state(event.vm_id, event.state, event.detail)
            if event.state == VmState.ERROR:
                row = self.rows.get(event.vm_id)
                name = row.vm.name if row is not None else _("VM")
                detail_line = (
                    event.detail.strip().splitlines()[0] if event.detail.strip() else _("error")
                )
                self._toast(f"{name}: {detail_line}")
        elif isinstance(event, StatsTick):
            self._last_stats[event.vm_id] = event
            if event.vm_id == self.selected_id and self._mode == "detail" and self.is_visible():
                self.detail.update_stats(event)
        elif isinstance(event, ErrorEvent):
            self._surface_error(event)
        elif isinstance(event, OsDetected):
            self._apply_os_detected(event.vm_id, event.os_hint, event.version)
        elif isinstance(event, LogLine) and event.vm_id == self.selected_id:
            self.detail.append_log(event.line)

    def _apply_state(self, vm_id: str, state: VmState, detail: str = "") -> None:
        self.states[vm_id] = state
        if state in (VmState.STOPPED, VmState.ERROR, VmState.HIBERNATED):
            self._last_stats.pop(vm_id, None)
        row = self.rows.get(vm_id)
        if row is not None:
            row.set_state(state, detail)
        if state in (VmState.STOPPED, VmState.HIBERNATED):
            self._close_popout_console(vm_id)
        if state in (VmState.STOPPED, VmState.ERROR, VmState.HIBERNATED) and (
            self._mode != "console" or self.selected_id != vm_id
        ):
            self._dispose_console_view(vm_id)
        if vm_id == self.selected_id:
            self.detail.update_state(state, detail)
        if state == VmState.RUNNING:
            self._schedule_os_detect(vm_id)
        self._invalidate_rows()

    def _invalidate_rows(self) -> None:
        """Recompute the cached running flag, then resort and rebuild headers once.

        `_update_row_header` runs per row, so recomputing the running flag
        there would make every invalidation quadratic in the VM count.
        """
        self._any_running = any(state in _RUNNING_STATES for state in self.states.values())
        self.listbox.invalidate_sort()
        self.listbox.invalidate_headers()

    # -- VM list ---------------------------------------------------------

    def reload_vms(self) -> None:
        vms = self.store.list_vms()
        by_id = {vm.id: vm for vm in vms}
        current = set(self.rows)
        wanted = set(by_id)
        for vm_id in current - wanted:
            self.listbox.remove(self.rows.pop(vm_id))
        for vm in vms:
            row = self.rows.get(vm.id)
            if row is None:
                row = VmRow(vm, on_action=self._on_row_action)
                self.rows[vm.id] = row
                self.listbox.append(row)
                row.set_state(self.states.get(vm.id, VmState.STOPPED))
            else:
                row.vm = vm
                row.title_label.set_text(vm.name)
                row.refresh_tile()
            row.set_tooltip_text(self._last_used_tooltip(vm))
        self.count_label.set_text(str(len(vms)))
        self._invalidate_rows()
        self._filter_rows()

        if vms and self.selected_id not in wanted:
            row = self.rows[vms[0].id]
            self.listbox.select_row(row)
            row.grab_focus()
        elif not vms:
            self.selected_id = None
            self.detail.set_visible(False)
            self._set_mode("empty")
            self.window_title.set_title(_("Runciter"))
            self.window_title.set_subtitle(_("No virtual machines"))
            self.edit_button.set_sensitive(False)

    def _sort_rows(self, row_a: VmRow, row_b: VmRow) -> int:
        if self._sort_mode == "name":
            ka, kb = row_a.vm.name.lower(), row_b.vm.name.lower()
            return (ka > kb) - (ka < kb)
        if self._sort_mode == "recent":
            ka, kb = self._last_used_value(row_a.vm), self._last_used_value(row_b.vm)
            # Newest first: the list only sorts ascending.
            return (kb > ka) - (kb < ka)

        def key(row: VmRow) -> tuple[int, str]:
            running = self.states.get(row.vm.id) in _RUNNING_STATES
            return (0 if running else 1, row.vm.name.lower())

        ka, kb = key(row_a), key(row_b)
        return (ka > kb) - (ka < kb)

    def _on_sort_mode(self, action: Gio.SimpleAction, param: GLib.Variant | None) -> None:
        if param is None:
            return
        mode = param.get_string()
        if mode not in ("running", "name", "recent"):
            return
        self._sort_mode = mode
        action.set_state(param)
        self.app.settings["sidebar_sort"] = mode
        self.app.store.save_settings(self.app.settings)
        self._invalidate_rows()

    def _last_used_value(self, vm: VmConfig) -> str:
        used = self.app.settings.get("last_used")
        if isinstance(used, dict):
            value = used.get(vm.id)
            if isinstance(value, str) and value:
                return value
        return vm.modified

    def _last_used_tooltip(self, vm: VmConfig) -> str:
        used = self.app.settings.get("last_used")
        tracked = used.get(vm.id) if isinstance(used, dict) else None
        if isinstance(tracked, str) and tracked:
            return _("Last used {}").format(tracked[:10])
        return _("Modified {}").format(vm.modified[:10])

    def _update_row_header(self, row: VmRow, before: VmRow | None) -> None:
        if self._sort_mode != "running" or not self._any_running:
            row.set_header(None)
            return
        row_running = self.states.get(row.vm.id) in _RUNNING_STATES
        before_running = (
            self.states.get(before.vm.id) in _RUNNING_STATES if before is not None else None
        )
        if before is None:
            row.set_header(
                label(_("RUNNING") if row_running else _("STOPPED"), "sidebar-group-header")
            )
        elif row_running != before_running:
            row.set_header(label(_("STOPPED"), "sidebar-group-header"))
        else:
            row.set_header(None)

    def _filter_rows(self) -> None:
        needle = self.search_entry.get_text().strip().lower()
        self._search_empty.set_text(
            _("No VMs match “{}”").format(self.search_entry.get_text().strip())
            if needle
            else _("No VMs yet")
        )
        # Only swap the filter function when the query changes; otherwise just
        # re-run it over the (possibly changed) row set.
        if needle != self._filter_needle:
            self._filter_needle = needle
            self.listbox.set_filter_func(self._row_visible if needle else None)
        self.listbox.invalidate_filter()
        self.listbox.invalidate_headers()
        if needle:
            visible = sum(1 for row in self.rows.values() if self._row_visible(row))
            self.count_label.set_text(f"{visible}/{len(self.rows)}")
        else:
            self.count_label.set_text(str(len(self.rows)))

    def _on_search_stopped(self, *_args) -> None:
        self.search_entry.set_text("")
        self.listbox.grab_focus()

    def _row_visible(self, row: VmRow) -> bool:
        needle = self._filter_needle or ""
        if not needle:
            return True
        vm = row.vm
        badge_label = os_detect.resolve_badge(vm.os_hint, vm.name).label.lower()
        return (
            needle in vm.name.lower()
            or needle in vm.os_hint.lower()
            or needle in badge_label
            or needle in vm.notes.lower()
        )

    def _on_row_action(self, vm_id: str, action: str) -> None:
        self.select_vm(vm_id)
        self.activate_action(f"win.{action}", None)

    def _on_detail_scrolled(self, adj: Gtk.Adjustment) -> None:
        if self._mode == "console" or self.selected_id is None:
            self._title_revealer.set_reveal_child(True)
            return
        self._title_revealer.set_reveal_child(adj.get_value() > 56)

    def _on_row_selected(self, _listbox: Gtk.ListBox, row: VmRow | None) -> None:
        if row is None:
            return
        for candidate in self.rows.values():
            candidate.set_selected(candidate is row)
        prev_view = self._active_console_view()
        if prev_view is not None:
            prev_view.capture_thumbnail()
        prev_id = self.selected_id
        try:
            vm = self.store.load(row.vm.id)
        except (OSError, ValueError):
            return
        self.selected_id = vm.id
        self.app.settings["selected_vm"] = vm.id
        used = self.app.settings.get("last_used")
        used = dict(used) if isinstance(used, dict) else {}
        used[vm.id] = utc_now()
        # Drop entries for VMs that no longer exist.
        self.app.settings["last_used"] = {
            vm_id: stamp for vm_id, stamp in used.items() if vm_id in self.rows
        }
        self.app.store.save_settings(self.app.settings)
        row.set_tooltip_text(self._last_used_tooltip(vm))
        state = self.states.get(vm.id, VmState.STOPPED)
        self.detail.load(vm, state)
        self._detail_scroll.get_vadjustment().set_value(0)
        self.window_title.set_title(vm.name)
        self.edit_button.set_sensitive(True)

        if (
            prev_id is not None
            and prev_id != vm.id
            and self.states.get(prev_id)
            in (
                VmState.STOPPED,
                VmState.ERROR,
                VmState.HIBERNATED,
            )
        ):
            self._dispose_console_view(prev_id)

        if self._mode == "console" and vm.id in self._console_views:
            view = self._console_views[vm.id]
            self._console_stack.set_visible_child_name(vm.id)
            self._set_mode("console")
            self._sync_console_controls(view)
            view.focus_display()
        else:
            self.window_title.set_subtitle(_("Overview"))
            self._set_mode("detail")

    def _selected_vm(self) -> VmConfig | None:
        if self.selected_id is None:
            self._toast(_("Select a VM first"))
            return None
        try:
            return self.store.load(self.selected_id)
        except (OSError, ValueError):
            return None

    # -- misc --------------------------------------------------------------

    def _on_close_request(self, *_args) -> bool:
        """Hide to the tray when one exists, else prompt/quit."""
        for view in self._console_views.values():
            view.capture_thumbnail()
        if self._allow_close:
            self._dispose_all_consoles()
            return False
        if getattr(self.app, "tray", None) is not None:
            self.set_visible(False)
            return True
        running = [vm_id for vm_id, state in self.states.items() if state in _RUNNING_STATES]
        if not running:
            self._dispose_all_consoles()
            return False
        dialog = Adw.AlertDialog(
            heading=_("Stop running VMs?"),
            body=ngettext(
                "{} VM is running. Quitting shuts it down gracefully.",
                "{} VMs are running. Quitting shuts them down gracefully.",
                len(running),
            ).format(len(running)),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("quit", _("Quit"))
        dialog.set_response_appearance("quit", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            if response == "quit":
                self._allow_close = True
                self.close()

        dialog.connect("response", on_response)
        dialog.present(self)
        return True

    def prepare_shutdown(self) -> None:
        """Release subscriptions, timers and consoles before app shutdown."""
        self.bridge.unsubscribe(self._on_engine_event)
        self.detail.cleanup()
        self._dispose_all_consoles()

    def _dispose_all_consoles(self) -> None:
        self.app.set_console_shortcuts_inhibited(False)
        for vm_id in list(self._console_views):
            self._dispose_console_view(vm_id)
        for vm_id in list(self._popout_consoles):
            self._close_popout_console(vm_id)

    def _toast(
        self,
        message: str,
        action_label: str | None = None,
        action: Callable[[], None] | None = None,
    ) -> None:
        toast = Adw.Toast(title=message)
        toast.set_use_markup(False)
        toast.set_timeout(4)
        if action_label is not None and action is not None:
            toast.set_button_label(action_label)
            toast.set_timeout(8)
            toast.connect("button-clicked", lambda *_: action())
        self.toast_overlay.add_toast(toast)

    def _error_toast(self, message: str, exc: BaseException) -> None:
        """Error toast whose action copies the full exception for a bug report."""
        details = "".join(traceback.format_exception(exc))
        self._toast(message, _("Copy details"), lambda: self._copy_text(details))

    def _surface_error(self, event: ErrorEvent) -> None:
        if not event.fatal:
            self._toast(_first_line(event.message))
            return
        self._show_crash_dialog(event.vm_id, event.message)

    def _show_crash_dialog(self, vm_id: str, message: str) -> None:
        """Surface an unexpected QEMU exit with its log tail and a Copy action."""
        if vm_id in self._crash_dialogs:
            return
        try:
            vm_name = self.store.load(vm_id).name
        except (OSError, ValueError):
            vm_name = _("VM")
        lines = message.splitlines()
        reason = lines[0] if lines else _("QEMU exited unexpectedly")
        log_tail = "\n".join(lines[1:]).strip() or reason

        dialog = Adw.AlertDialog(
            heading=_("“{}” stopped unexpectedly").format(vm_name),
            body=reason,
        )
        dialog.add_response("close", _("Close"))
        dialog.set_default_response("close")
        dialog.set_close_response("close")

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.append(label(_("Last QEMU output"), "card-title"))
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        header.append(spacer)
        copy_btn = Gtk.Button(label=_("Copy"))
        copy_btn.add_css_class("small-button")
        copy_btn.set_valign(Gtk.Align.CENTER)
        copy_btn.connect("clicked", lambda btn: self._copy_crash_details(message, btn))
        header.append(copy_btn)
        box.append(header)

        log_label = label(log_tail, "log-line")
        log_label.set_wrap(True)
        log_label.set_selectable(True)
        log_label.set_xalign(0)
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_min_content_height(150)
        scrolled.set_max_content_height(260)
        scrolled.set_child(log_label)
        box.append(scrolled)
        dialog.set_extra_child(box)

        def on_response(_dialog: Adw.AlertDialog, _response: str) -> None:
            self._crash_dialogs.pop(vm_id, None)

        dialog.connect("response", on_response)
        self._crash_dialogs[vm_id] = dialog
        if not self.is_visible():
            self.present()
        dialog.present(self)

    def _copy_crash_details(self, message: str, button: Gtk.Button) -> None:
        self._copy_text(message)
        button.set_label(_("Copied"))

    def _copy_text(self, text: str) -> None:
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set(text)

    def select_vm(self, vm_id: str) -> None:
        row = self.rows.get(vm_id)
        if row is not None:
            self.listbox.select_row(row)

    def refresh_vm(self, vm_id: str) -> None:
        """Re-read one VM from disk after settings changed."""
        try:
            vm = self.store.load(vm_id)
        except (OSError, ValueError):
            return
        row = self.rows.get(vm_id)
        if row is not None:
            row.vm = vm
            row.title_label.set_text(vm.name)
            row.refresh_tile()
            row.set_state(self.states.get(vm_id, VmState.STOPPED))
        if vm_id == self.selected_id:
            self.window_title.set_title(vm.name)
            self.detail.load(vm, self.states.get(vm_id, VmState.STOPPED))
        self._invalidate_rows()

    def _apply_os_detected(self, vm_id: str, os_hint: str, version: str) -> None:
        """Persist an OS badge detected by the guest agent and refresh the UI."""
        try:
            vm = self.store.load(vm_id)
        except (OSError, ValueError):
            return
        if vm.os_hint == os_hint and vm.os_version == version:
            return
        vm.os_hint = os_hint
        vm.os_version = version
        try:
            self.store.save(vm)
        except (OSError, ValueError):
            return
        self.refresh_vm(vm_id)

    def _schedule_os_detect(self, vm_id: str) -> None:
        """Ask the guest agent for the real OS once per running session."""
        if vm_id in self._os_detect_pending:
            return
        try:
            vm = self.store.load(vm_id)
        except (OSError, ValueError):
            return
        current = os_detect.resolve_badge(vm.os_hint, vm.name)
        if current.id not in ("generic", "linux"):
            return
        if self.bridge.manager is None:
            return
        self._os_detect_pending.add(vm_id)

        async def detect() -> str | None:
            manager = self.bridge.manager
            if manager is None:
                return None
            return await manager.instance(vm_id).detect_guest_os()

        def finish(_result: object) -> None:
            self._os_detect_pending.discard(vm_id)

        self.bridge.submit(detect(), on_done=finish, on_error=finish)


def _first_line(exc: BaseException) -> str:
    text = str(exc).strip() or type(exc).__name__
    return text.splitlines()[0]


def Gdk_CURRENT_TIME() -> int:
    return 0
