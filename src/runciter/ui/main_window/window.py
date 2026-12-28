"""Main application window layout: library sidebar + overview/console stack."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Pango", "1.0")

from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from runciter.core import host  # noqa: E402
from runciter.core.events import StatsTick, VmState  # noqa: E402
from runciter.i18n import _  # noqa: E402
from runciter.ui.console_view import ConsoleView  # noqa: E402
from runciter.ui.detail_pane import VmDetail  # noqa: E402
from runciter.ui.main_window.actions import WindowActionsMixin  # noqa: E402
from runciter.ui.main_window.console import WindowConsoleMixin  # noqa: E402
from runciter.ui.main_window.dialogs import WindowDialogsMixin  # noqa: E402
from runciter.ui.main_window.sidebar import WindowSidebarMixin  # noqa: E402
from runciter.ui.welcome_pane import WelcomePane  # noqa: E402
from runciter.ui.widgets import VmRow, button, icon_button, label  # noqa: E402
from runciter.ui.widgets.console_controls import ConsoleControls  # noqa: E402

if TYPE_CHECKING:
    from runciter.app import RunciterApp
    from runciter.ui.console_window import ConsoleWindow


class MainWindow(
    Adw.ApplicationWindow,
    WindowActionsMixin,
    WindowConsoleMixin,
    WindowSidebarMixin,
    WindowDialogsMixin,
):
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
