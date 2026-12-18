"""Main application window: VM library sidebar + selected VM overview."""

from __future__ import annotations

from typing import TYPE_CHECKING

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Pango", "1.0")

from gi.repository import Adw, Gdk, Gio, Gtk  # noqa: E402

from runciter.core import host, os_detect, storage  # noqa: E402
from runciter.core.events import (  # noqa: E402
    ErrorEvent,
    Event,
    LogLine,
    StateChanged,
    StatsTick,
    VmState,
)
from runciter.core.models import VmConfig  # noqa: E402
from runciter.ui.console_view import ConsoleView, build_send_key_button  # noqa: E402
from runciter.ui.detail_pane import VmDetail  # noqa: E402
from runciter.ui.widgets import (  # noqa: E402
    VmRow,
    button,
    icon,
    icon_button,
    label,
)

if TYPE_CHECKING:
    from runciter.app import RunciterApp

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
        self._console_views: dict[str, ConsoleView] = {}
        self._popout_consoles: dict[str, object] = {}
        self._mode = "empty"
        self._switching_mode = False
        self._syncing_console_controls = False
        self._fullscreen_prev_sidebar = True
        self.selected_id: str | None = None
        self.detail = VmDetail(self)

        self.set_title("Runciter")
        self.set_default_size(1180, 760)
        self.set_size_request(760, 540)
        self._allow_close = False
        self.connect("close-request", self._on_close_request)

        key = Gtk.EventControllerKey()
        key.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key)

        self._install_actions()
        self._build_ui()

        if app.theme is not None:
            app.theme.subscribe(self.detail.apply_palette)
        self.bridge.subscribe(self._on_engine_event)
        self.reload_vms()
        self._reconcile()

    # -- UI construction -------------------------------------------------

    def _build_ui(self) -> None:
        self.split = Adw.OverlaySplitView()
        self.split.set_show_sidebar(True)
        self.split.set_sidebar_width_fraction(0.235)
        self.split.set_min_sidebar_width(260)
        self.split.set_max_sidebar_width(300)
        self.split.set_sidebar(self._build_sidebar())
        self.split.set_content(self._build_content())
        self.set_content(self.split)

    def _build_brand(self) -> Gtk.Box:
        brand = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        brand.set_valign(Gtk.Align.CENTER)
        title = label("Runciter", "brand-title")
        brand.append(title)
        return brand

    def _build_main_menu(self) -> Gtk.MenuButton:
        menu_button = Gtk.MenuButton()
        menu_button.set_icon_name("open-menu-symbolic")
        menu_button.add_css_class("icon-button")
        menu_button.set_tooltip_text("Main menu")
        menu = Gio.Menu()
        menu.append("New VM", "win.new-vm")
        menu.append("Preferences", "app.preferences")
        menu.append("Keyboard Shortcuts", "app.shortcuts")
        menu.append("About Runciter", "app.about")
        menu.append("Quit", "app.quit")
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
        self.search_entry.set_placeholder_text("Search VMs")
        self.search_entry.set_margin_start(12)
        self.search_entry.set_margin_end(12)
        self.search_entry.set_margin_top(4)
        self.search_entry.set_margin_bottom(12)
        self.search_entry.connect("search-changed", lambda *_: self._filter_rows())
        side.append(self.search_entry)

        caption_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        caption_row.set_margin_start(16)
        caption_row.set_margin_end(16)
        caption_row.set_margin_bottom(4)
        caption_row.append(label("VIRTUAL MACHINES", "section-caption"))
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        caption_row.append(spacer)
        self.count_label = label("0", "sidebar-count")
        caption_row.append(self.count_label)
        side.append(caption_row)

        self.listbox = Gtk.ListBox()
        self.listbox.add_css_class("vm-list")
        self.listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.listbox.set_activate_on_single_click(True)
        self.listbox.set_sort_func(self._sort_rows)
        self.listbox.set_header_func(self._update_row_header)
        self.listbox.connect("row-selected", self._on_row_selected)

        self._search_empty = label("No matching VMs", "sidebar-empty", xalign=0.5)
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
        new_button = button("New VM", "list-add-symbolic", "new-vm-button")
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

        sidebar_toggle = icon_button("sidebar-show-left-symbolic", tooltip="Toggle sidebar")
        sidebar_toggle.connect(
            "clicked", lambda *_: self.split.set_show_sidebar(not self.split.get_show_sidebar())
        )
        header.pack_start(sidebar_toggle)

        self._view_switcher = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        self._view_switcher.add_css_class("view-switcher")
        self._view_switcher.set_valign(Gtk.Align.CENTER)
        self._overview_tab = Gtk.ToggleButton(label="Overview")
        self._overview_tab.add_css_class("view-switcher-btn")
        self._overview_tab.set_active(True)
        self._overview_tab.connect("toggled", self._on_overview_tab_toggled)
        self._console_tab = Gtk.ToggleButton(label="Console")
        self._console_tab.add_css_class("view-switcher-btn")
        self._console_tab.set_group(self._overview_tab)
        self._console_tab.connect("toggled", self._on_console_tab_toggled)
        self._view_switcher.append(self._overview_tab)
        self._view_switcher.append(self._console_tab)
        self._view_switcher.set_visible(False)
        header.pack_start(self._view_switcher)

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

        self.edit_button = button("Edit", "emblem-system-symbolic", "pill-button")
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

        # empty page
        self.empty_page = Adw.StatusPage()
        self.empty_page.set_icon_name("computer-symbolic")
        self.empty_page.set_title("No virtual machines yet")
        self.empty_page.set_description("Create a VM to get started.")
        empty_button = button("Create your first VM", "list-add-symbolic", "primary-button")
        empty_button.set_halign(Gtk.Align.CENTER)
        empty_button.connect("clicked", lambda *_: self.activate_action("win.new-vm", None))
        self.empty_page.set_child(empty_button)
        self.content_stack.add_named(self.empty_page, "empty")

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

    def _build_console_controls(self) -> Gtk.Box:
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        box.set_valign(Gtk.Align.CENTER)

        self._console_clipboard_btn = Gtk.ToggleButton()
        self._console_clipboard_btn.set_child(icon("edit-paste-symbolic", 16))
        self._console_clipboard_btn.add_css_class("icon-button")
        self._console_clipboard_btn.set_tooltip_text("Share clipboard with guest")
        self._console_clipboard_btn.connect("toggled", self._on_console_clipboard_toggled)
        box.append(self._console_clipboard_btn)

        self._console_fit_btn = Gtk.ToggleButton()
        self._console_fit_btn.set_child(icon("zoom-fit-best-symbolic", 16))
        self._console_fit_btn.add_css_class("icon-button")
        self._console_fit_btn.set_tooltip_text("Resize guest resolution to window")
        self._console_fit_btn.connect("toggled", self._on_console_fit_toggled)
        box.append(self._console_fit_btn)

        send_key_btn, key_group = build_send_key_button("console-keys", self._on_console_send_key)
        self.insert_action_group("console-keys", key_group)
        box.append(send_key_btn)

        self._console_pause_btn = icon_button(
            "media-playback-pause-symbolic", tooltip="Pause guest"
        )
        self._console_pause_btn.connect("clicked", self._on_console_pause_clicked)
        box.append(self._console_pause_btn)

        reset_btn = icon_button("view-refresh-symbolic", tooltip="Reset guest")
        reset_btn.connect("clicked", self._on_console_reset_clicked)
        box.append(reset_btn)

        self._console_fullscreen_btn = icon_button(
            "view-fullscreen-symbolic", tooltip="Toggle fullscreen (F11)"
        )
        self._console_fullscreen_btn.connect(
            "clicked", lambda *_: self._toggle_console_fullscreen()
        )
        box.append(self._console_fullscreen_btn)

        popout_btn = icon_button(
            "window-new-symbolic", tooltip="Pop out console to separate window"
        )
        popout_btn.connect("clicked", lambda *_: self._popout_console())
        box.append(popout_btn)

        stop_btn = icon_button(
            "media-playback-stop-symbolic",
            "destructive-icon",
            tooltip="Shut down guest (graceful)",
        )
        stop_btn.connect("clicked", self._on_console_stop_clicked)
        box.append(stop_btn)
        return box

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
        self.insert_action_group("win", group)

    def _act_new_vm(self, *_args) -> None:
        from runciter.ui.wizard import NewVmWizard

        NewVmWizard(self).present(self)

    def _act_start(self, *_args) -> None:
        vm = self._selected_vm()
        if vm is None or self.bridge.manager is None:
            return
        self.bridge.submit(
            self.bridge.manager.start(vm.id),
            on_error=lambda exc: self._toast(f"Could not start {vm.name}: {_first_line(exc)}"),
        )

    def _act_stop(self, *_args) -> None:
        vm = self._selected_vm()
        if vm is None or self.bridge.manager is None:
            return
        self.bridge.submit(
            self.bridge.manager.stop(vm.id),
            on_error=lambda exc: self._toast(f"Could not stop {vm.name}: {_first_line(exc)}"),
        )

    def _act_force_stop(self, *_args) -> None:
        vm = self._selected_vm()
        if vm is None or self.bridge.manager is None:
            return
        dialog = Adw.AlertDialog(
            heading=f"Force stop “{vm.name}”?",
            body=(
                "This terminates QEMU immediately, like pulling the power cord. "
                "Unsaved data in the guest may be lost."
            ),
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("force", "Force Stop")
        dialog.set_response_appearance("force", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")

        def on_response(_d: Adw.AlertDialog, response: str) -> None:
            if response != "force" or self.bridge.manager is None:
                return
            self.bridge.submit(
                self.bridge.manager.stop(vm.id, force=True),
                on_error=lambda exc: self._toast(
                    f"Could not force stop {vm.name}: {_first_line(exc)}"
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
            on_error=lambda exc: self._toast(f"Could not pause {vm.name}: {_first_line(exc)}"),
        )

    def _act_resume(self, *_args) -> None:
        vm = self._selected_vm()
        if vm is None or self.bridge.manager is None:
            return
        self.bridge.submit(
            self.bridge.manager.resume(vm.id),
            on_error=lambda exc: self._toast(f"Could not resume {vm.name}: {_first_line(exc)}"),
        )

    def _act_toggle_run(self, *_args) -> None:
        vm = self._selected_vm()
        if vm is None:
            return
        if self.states.get(vm.id) in (VmState.RUNNING, VmState.PAUSED):
            self._act_stop()
        else:
            self._act_start()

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
            self._set_console_fullscreen(False)
        self._mode = mode
        self.content_stack.set_visible_child_name(mode)
        self._header_end_stack.set_visible_child_name(
            "console" if mode == "console" else "overview"
        )
        self._view_switcher.set_visible(mode != "empty" and self.selected_id is not None)
        self._switching_mode = True
        try:
            self._overview_tab.set_active(mode != "console")
            self._console_tab.set_active(mode == "console")
        finally:
            self._switching_mode = False
        self.app.set_console_shortcuts_inhibited(mode == "console")
        if mode == "console":
            self._title_revealer.set_reveal_child(True)
        elif mode == "detail":
            self._on_detail_scrolled(self._detail_scroll.get_vadjustment())
        else:
            self._title_revealer.set_reveal_child(True)

    def _sync_view_switcher(self) -> None:
        if self.selected_id is None:
            self._view_switcher.set_visible(False)
            return
        self._view_switcher.set_visible(True)
        state = self.states.get(self.selected_id, VmState.STOPPED)
        can_console = (
            state in (VmState.RUNNING, VmState.PAUSED)
            or self.selected_id in self._console_views
        )
        self._console_tab.set_sensitive(can_console)

    def _sync_console_controls(self, view: ConsoleView) -> None:
        self._syncing_console_controls = True
        try:
            self._console_fit_btn.set_active(view.auto_resize)
            self._console_clipboard_btn.set_active(view.clipboard_enabled)
            self._console_clipboard_btn.set_sensitive(view.clipboard_available)
        finally:
            self._syncing_console_controls = False
        self._apply_console_state_chrome(view.state_label, view.is_paused)

    def _apply_console_state_chrome(self, state_label: str, paused: bool) -> None:
        if self._mode == "console":
            self.window_title.set_subtitle(state_label)
        self._console_pause_btn.set_child(
            icon("media-playback-start-symbolic" if paused else "media-playback-pause-symbolic", 16)
        )
        self._console_pause_btn.set_tooltip_text("Resume guest" if paused else "Pause guest")

    def _on_overview_tab_toggled(self, btn: Gtk.ToggleButton) -> None:
        if self._switching_mode or not btn.get_active():
            return
        self.show_overview()

    def _on_console_tab_toggled(self, btn: Gtk.ToggleButton) -> None:
        if self._switching_mode or not btn.get_active():
            return
        if self.selected_id is not None:
            self.open_console_for(self.selected_id)

    def _on_console_clipboard_toggled(self, btn: Gtk.ToggleButton) -> None:
        if self._syncing_console_controls:
            return
        view = self._active_console_view()
        if view is not None:
            view.set_clipboard_enabled(btn.get_active())

    def _on_console_fit_toggled(self, btn: Gtk.ToggleButton) -> None:
        if self._syncing_console_controls:
            return
        view = self._active_console_view()
        if view is not None:
            view.set_auto_resize(btn.get_active())

    def _on_console_send_key(self, codes: tuple[int, ...]) -> None:
        view = self._active_console_view()
        if view is not None:
            view.send_key_combo(codes)

    def _on_console_pause_clicked(self, *_args) -> None:
        view = self._active_console_view()
        if view is not None:
            view.toggle_pause()

    def _on_console_reset_clicked(self, *_args) -> None:
        view = self._active_console_view()
        if view is not None:
            view.engine_action("reset")

    def _on_console_stop_clicked(self, *_args) -> None:
        view = self._active_console_view()
        if view is not None:
            view.engine_action("stop")

    def _set_console_fullscreen(self, entering: bool) -> None:
        if entering:
            self._fullscreen_prev_sidebar = self.split.get_show_sidebar()
            self.split.set_show_sidebar(False)
            self._content_toolbar.set_reveal_top_bars(False)
            self.fullscreen()
            view = self._active_console_view()
            if view is not None:
                view.show_hint("Fullscreen — press Ctrl+Alt+G then F11 to exit")
        else:
            self.unfullscreen()
            self._content_toolbar.set_reveal_top_bars(True)
            self.split.set_show_sidebar(self._fullscreen_prev_sidebar)
        self._console_fullscreen_btn.set_child(
            icon("view-restore-symbolic" if entering else "view-fullscreen-symbolic", 16)
        )

    def _toggle_console_fullscreen(self) -> None:
        if self.is_fullscreen():
            self._set_console_fullscreen(False)
        elif self._mode == "console":
            self._set_console_fullscreen(True)

    def _on_key_pressed(
        self, _c: Gtk.EventControllerKey, keyval: int, _keycode: int, _state
    ) -> bool:
        if keyval == Gdk.KEY_F11 and (self._mode == "console" or self.is_fullscreen()):
            self._toggle_console_fullscreen()
            return True
        return False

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
        self.window_title.set_subtitle("Overview")
        self._set_mode("detail")
        self.detail.refresh_preview()
        if self.states.get(self.selected_id) in (VmState.STOPPED, VmState.ERROR):
            self._dispose_console_view(self.selected_id)
        self._sync_view_switcher()

    def _popout_console(self) -> None:
        vm_id = self.selected_id
        if vm_id is None:
            return
        try:
            vm = self.store.load(vm_id)
        except (OSError, ValueError):
            return
        self._dispose_console_view(vm_id)
        self.show_overview()
        self._open_console_window(vm)

    def _open_console_window(self, vm: VmConfig) -> None:
        existing = self._popout_consoles.get(vm.id)
        if existing is not None:
            existing.present()  # type: ignore[attr-defined]
            return
        from runciter.ui.console_window import ConsoleWindow

        win = ConsoleWindow(self.app, vm)
        self._popout_consoles[vm.id] = win

        def on_closed(*_args) -> None:
            self._popout_consoles.pop(vm.id, None)
            if self.selected_id == vm.id:
                self.detail.refresh_preview()

        win.connect("destroy", on_closed)
        win.present()

    def open_console_for(self, vm_id: str) -> None:
        popout = self._popout_consoles.get(vm_id)
        if popout is not None:
            popout.present()  # type: ignore[attr-defined]
            return
        state = self.states.get(vm_id, VmState.STOPPED)
        if state not in (VmState.RUNNING, VmState.PAUSED) and vm_id not in self._console_views:
            self._toast("Run the VM to open its console")
            self._sync_view_switcher()
            return
        runtime_state = self.store.read_state(vm_id)
        display_mode = runtime_state.get("display")
        if display_mode in ("gtk", "sdl"):
            if not host.dbus_display_available():
                reason = "embedded console needs qemu-ui-dbus"
            elif not host.libmks_available():
                reason = "embedded console needs libmks >= 1.0 (or use the Flatpak)"
            else:
                reason = "VM was started with native display"
            self._toast(f"Using QEMU's native {display_mode.upper()} window ({reason})")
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
                close_label="Back to Overview",
                on_close=self.show_overview,
                on_state_changed=lambda label_text, paused, vid=vm_id: (
                    self._on_console_view_state(vid, label_text, paused)
                ),
                on_clipboard_availability=lambda avail, vid=vm_id: (
                    self._on_console_clipboard_availability(vid, avail)
                ),
            )
            self._console_views[vm_id] = view
            self._console_stack.add_named(view, vm_id)
        self._console_stack.set_visible_child_name(vm_id)
        self.window_title.set_title(vm.name)
        self._set_mode("console")
        self._sync_view_switcher()
        self._sync_console_controls(view)
        view.focus_display()

    def _on_console_view_state(self, vm_id: str, state_label: str, paused: bool) -> None:
        if self._mode == "console" and self.selected_id == vm_id:
            self._apply_console_state_chrome(state_label, paused)

    def _on_console_clipboard_availability(self, vm_id: str, available: bool) -> None:
        if self._mode == "console" and self.selected_id == vm_id:
            self._console_clipboard_btn.set_sensitive(available)

    def _act_edit(self, *_args) -> None:
        vm = self._selected_vm()
        if vm is None:
            return
        from runciter.ui.settings_window import SettingsDialog

        SettingsDialog(self, vm).present(self)

    def _act_delete(self, *_args) -> None:
        vm = self._selected_vm()
        if vm is None:
            return
        if self.states.get(vm.id) in _RUNNING_STATES:
            self._toast("Stop the VM before deleting it")
            return
        external = self.store.external_disk_paths(vm)
        body = "The VM configuration, internal disks and snapshots will be permanently deleted."
        if external:
            paths_text = "\n".join(f"• {p}" for p, _managed in external)
            body += f"\n\nExternal disk images:\n{paths_text}"
        dialog = Adw.AlertDialog(heading=f"Delete “{vm.name}”?", body=body)
        delete_ext_check: Gtk.CheckButton | None = None
        if external:
            delete_ext_check = Gtk.CheckButton(label="Also delete external disk image(s)")
            delete_ext_check.set_active(all(managed for _p, managed in external))
            dialog.set_extra_child(delete_ext_check)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("delete", "Delete")
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            if response != "delete":
                return
            self._dispose_console_view(vm.id)
            remove_ext = delete_ext_check.get_active() if delete_ext_check is not None else False
            self.store.delete(vm.id, remove_external_disks=remove_ext)
            self.bridge.manager.forget(vm.id)  # type: ignore[union-attr]
            if self.selected_id == vm.id:
                self.selected_id = None
            self.reload_vms()
            self._toast(f"Deleted {vm.name}")

        dialog.connect("response", on_response)
        dialog.present(self)

    def _act_snapshot(self, *_args) -> None:
        vm = self._selected_vm()
        if vm is None:
            return
        if self.states.get(vm.id) in _RUNNING_STATES:
            self._toast("Shut down the VM to create a snapshot")
            return
        if not vm.disks:
            return
        dialog = Adw.AlertDialog(heading="New snapshot", body="Name for this snapshot:")
        entry = Gtk.Entry()
        entry.set_placeholder_text("e.g. Before upgrade")
        entry.set_activates_default(True)
        dialog.set_extra_child(entry)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("create", "Create")
        dialog.set_response_appearance("create", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("create")

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            name = entry.get_text().strip()
            if response != "create" or not name:
                return
            disk = self.store.resolve_path(vm, vm.disks[0].path)
            self.bridge.submit(
                storage.create_snapshot(disk, name),
                on_done=lambda _r: self._after_snapshot(vm),
                on_error=lambda exc: self._toast(f"Snapshot failed: {_first_line(exc)}"),
            )

        dialog.connect("response", on_response)
        dialog.present(self)

    def _after_snapshot(self, vm: VmConfig) -> None:
        self._toast("Snapshot created")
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
            self._toast(f"VM folder: {folder}")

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
            on_error=lambda exc: self._toast(f"Could not restore running VMs: {_first_line(exc)}"),
        )

    def _on_reconciled(self, attached: list[str]) -> None:
        for vm_id in attached:
            instance = self.bridge.manager.instance(vm_id)  # type: ignore[union-attr]
            self._apply_state(vm_id, instance.state, instance.state_detail)
        if attached:
            self._toast(f"Re-attached to {len(attached)} running VM(s)")

    def _on_engine_event(self, event: Event) -> None:
        if isinstance(event, StateChanged):
            self._apply_state(event.vm_id, event.state, event.detail)
            if event.state == VmState.ERROR:
                row = self.rows.get(event.vm_id)
                name = row.vm.name if row is not None else "VM"
                self._toast(f"{name}: {_first_line(event.detail) or 'error'}")
        elif isinstance(event, StatsTick):
            if event.vm_id == self.selected_id:
                self.detail.update_stats(event)
        elif isinstance(event, ErrorEvent):
            self._toast(_first_line(event.message))
        elif isinstance(event, LogLine) and event.vm_id == self.selected_id:
            self.detail.append_log(event.line)

    def _apply_state(self, vm_id: str, state: VmState, detail: str = "") -> None:
        self.states[vm_id] = state
        row = self.rows.get(vm_id)
        if row is not None:
            row.set_state(state, detail)
        if state in (VmState.STOPPED, VmState.ERROR) and (
            self._mode != "console" or self.selected_id != vm_id
        ):
            self._dispose_console_view(vm_id)
        if vm_id == self.selected_id:
            self.detail.update_state(state, detail)
            self._sync_view_switcher()
        self.listbox.invalidate_sort()
        self.listbox.invalidate_headers()

    # -- VM list ---------------------------------------------------------

    def reload_vms(self) -> None:
        vms = self.store.list_vms()
        current = set(self.rows)
        wanted = {vm.id for vm in vms}
        for vm_id in current - wanted:
            self.listbox.remove(self.rows.pop(vm_id))
        for vm in vms:
            if vm.id not in self.rows:
                row = VmRow(vm, on_action=self._on_row_action)
                self.rows[vm.id] = row
                self.listbox.append(row)
                row.set_state(self.states.get(vm.id, VmState.STOPPED))
        for vm_id, row in self.rows.items():
            row.vm = next(vm for vm in vms if vm.id == vm_id)
        self.count_label.set_text(str(len(vms)))
        self.listbox.invalidate_sort()
        self.listbox.invalidate_headers()
        self._filter_rows()

        if vms and self.selected_id not in wanted:
            row = self.rows[vms[0].id]
            self.listbox.select_row(row)
            row.grab_focus()
        elif not vms:
            self.selected_id = None
            self.detail.set_visible(False)
            self._set_mode("empty")
            self.window_title.set_title("Runciter")
            self.window_title.set_subtitle("No virtual machines")
            self.edit_button.set_sensitive(False)

    def _sort_rows(self, row_a: VmRow, row_b: VmRow) -> int:
        def key(row: VmRow) -> tuple[int, str]:
            running = self.states.get(row.vm.id) in _RUNNING_STATES
            return (0 if running else 1, row.vm.name.lower())

        ka, kb = key(row_a), key(row_b)
        return (ka > kb) - (ka < kb)

    def _update_row_header(self, row: VmRow, before: VmRow | None) -> None:
        any_running = any(s in _RUNNING_STATES for s in self.states.values())
        if not any_running:
            row.set_header(None)
            return
        row_running = self.states.get(row.vm.id) in _RUNNING_STATES
        before_running = (
            self.states.get(before.vm.id) in _RUNNING_STATES if before is not None else None
        )
        if before is None:
            row.set_header(
                label("RUNNING" if row_running else "STOPPED", "sidebar-group-header")
            )
        elif row_running != before_running:
            row.set_header(label("STOPPED", "sidebar-group-header"))
        else:
            row.set_header(None)

    def _filter_rows(self) -> None:
        needle = self.search_entry.get_text().strip().lower()

        def visible(row: VmRow) -> bool:
            if not needle:
                return True
            vm = row.vm
            badge_label = os_detect.resolve_badge(vm.os_hint, vm.name).label.lower()
            return (
                needle in vm.name.lower()
                or needle in vm.os_hint.lower()
                or needle in badge_label
            )

        self._search_empty.set_text(
            f"No VMs match “{self.search_entry.get_text().strip()}”" if needle else "No VMs yet"
        )
        self.listbox.set_filter_func(visible)
        self.listbox.invalidate_filter()
        self.listbox.invalidate_headers()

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
        prev_view = self._active_console_view()
        if prev_view is not None:
            prev_view.capture_thumbnail()
        prev_id = self.selected_id
        vm = self.store.load(row.vm.id)
        self.selected_id = vm.id
        state = self.states.get(vm.id, VmState.STOPPED)
        self.detail.load(vm, state)
        self._detail_scroll.get_vadjustment().set_value(0)
        self.window_title.set_title(vm.name)
        self.edit_button.set_sensitive(True)

        if (
            prev_id is not None
            and prev_id != vm.id
            and self.states.get(prev_id) in (VmState.STOPPED, VmState.ERROR)
        ):
            self._dispose_console_view(prev_id)

        if self._mode == "console" and vm.id in self._console_views:
            view = self._console_views[vm.id]
            self._console_stack.set_visible_child_name(vm.id)
            self._set_mode("console")
            self._sync_view_switcher()
            self._sync_console_controls(view)
            view.focus_display()
        else:
            self.window_title.set_subtitle("Overview")
            self._set_mode("detail")
            self._sync_view_switcher()

    def _selected_vm(self) -> VmConfig | None:
        if self.selected_id is None:
            self._toast("Select a VM first")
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
        manager = self.bridge.manager
        running = manager.running_ids() if manager is not None else []
        if not running:
            self._dispose_all_consoles()
            return False
        dialog = Adw.AlertDialog(
            heading="Stop running VMs?",
            body=f"{len(running)} VM(s) are running. Quitting shuts them down gracefully.",
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("quit", "Quit")
        dialog.set_response_appearance("quit", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            if response == "quit":
                self._allow_close = True
                self.close()

        dialog.connect("response", on_response)
        dialog.present(self)
        return True

    def _dispose_all_consoles(self) -> None:
        self.app.set_console_shortcuts_inhibited(False)
        for vm_id in list(self._console_views):
            self._dispose_console_view(vm_id)

    def _toast(self, message: str) -> None:
        toast = Adw.Toast(title=message)
        toast.set_timeout(4)
        self.toast_overlay.add_toast(toast)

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
        self.listbox.invalidate_sort()
        self.listbox.invalidate_headers()


def _first_line(exc: BaseException) -> str:
    text = str(exc).strip() or type(exc).__name__
    return text.splitlines()[0]


def Gdk_CURRENT_TIME() -> int:
    return 0
