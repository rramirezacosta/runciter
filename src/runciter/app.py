"""The Runciter GTK application object."""

from __future__ import annotations

import logging
import os
import platform
import sys
from pathlib import Path

# GTK 4's Vulkan renderer corrupts QEMU's EGL-exported DMA-BUF scanouts on
# AMD GPUs (tiled/modifier mismatch), whereas the GL renderer imports them
# cleanly. Respect an explicit GSK_RENDERER override if set.
if os.environ.get("GDK_BACKEND") != "broadway":
    os.environ.setdefault("GSK_RENDERER", "gl")

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from runciter import APP_ID, APP_NAME, __version__  # noqa: E402
from runciter.core.events import ErrorEvent, StateChanged, VmState  # noqa: E402
from runciter.core.models import VmConfig  # noqa: E402
from runciter.core.store import Store  # noqa: E402
from runciter.i18n import _  # noqa: E402
from runciter.ui.bridge import EngineBridge  # noqa: E402
from runciter.ui.main_window import MainWindow  # noqa: E402
from runciter.ui.theme import ThemeLoader  # noqa: E402
from runciter.ui.tray import MenuItem, StatusNotifierItem, watcher_available  # noqa: E402

log = logging.getLogger(__name__)

SHORTCUTS = {
    "win.new-vm": ["<Primary>n"],
    "win.toggle-run": ["<Primary>r"],
    "win.console": ["<Primary>o"],
    "win.search": ["<Primary>f"],
    "win.delete": ["Delete"],
    "app.preferences": ["<Primary>comma"],
    "app.shortcuts": ["<Primary>question"],
    "app.quit": ["<Primary>q"],
}


class RunciterApp(Adw.Application):
    """Application: owns the store, the engine bridge and the windows."""

    def __init__(
        self,
        application_id: str = APP_ID,
        flags: Gio.ApplicationFlags = Gio.ApplicationFlags.DEFAULT_FLAGS,
    ) -> None:
        super().__init__(application_id=application_id, flags=flags)
        self.store = Store()
        self.store.ensure_dirs()
        self.store.purge_staged_deletions()
        self.bridge = EngineBridge(self.store)
        self.settings = self.store.load_settings()
        self.theme: ThemeLoader | None = None
        self.window: MainWindow | None = None
        self.console_vm: VmConfig | None = None
        self.stop_vms_on_shutdown = True
        self.tray: StatusNotifierItem | None = None
        # Snapshot of running VM ids maintained from engine events, so the
        # tray menu never reads VmManager state from the GTK thread.
        self._running_ids: set[str] = set()
        self._install_actions()

    # -- lifecycle -------------------------------------------------------

    def do_startup(self) -> None:  # noqa: N802
        from runciter.i18n import setup_i18n

        setup_i18n()
        Adw.Application.do_startup(self)
        if not logging.getLogger().handlers:
            level_name = os.environ.get("RUNCITER_LOG_LEVEL", "INFO").upper()
            level = getattr(logging, level_name, logging.INFO)
            logging.basicConfig(
                level=level,
                format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
                datefmt="%H:%M:%S",
                stream=sys.stderr,
            )
        self._register_app_icon()
        Gtk.Window.set_default_icon_name(APP_ID)
        self.theme = ThemeLoader()
        self._apply_theme_preference()
        self.bridge.start()
        self.bridge.subscribe(self._on_engine_event)
        for action, accels in SHORTCUTS.items():
            self.set_accels_for_action(action, accels)
        self._shortcuts_inhibited = False
        self._setup_tray()

    def set_console_shortcuts_inhibited(self, inhibited: bool) -> None:
        """Temporarily disable window/app shortcuts while the embedded console is active."""
        if inhibited == self._shortcuts_inhibited:
            return
        self._shortcuts_inhibited = inhibited
        for action, accels in SHORTCUTS.items():
            self.set_accels_for_action(action, [] if inhibited else accels)

    def do_activate(self) -> None:  # noqa: N802
        if self.console_vm is not None:
            from runciter.ui.console_window import ConsoleWindow

            vm, self.console_vm = self.console_vm, None
            ConsoleWindow(self, vm).present()
            return
        if self.window is None:
            self.window = MainWindow(self)
            if not self.settings.get("onboarding_done"):
                from runciter.ui.onboarding import OnboardingDialog

                OnboardingDialog(self, self.window).present(self.window)
                self.settings["onboarding_done"] = True
                self.store.save_settings(self.settings)
        self.window.present()

    def do_shutdown(self) -> None:  # noqa: N802
        if self.window is not None:
            self.window.prepare_shutdown()
        if self.tray is not None:
            self.tray.stop()
            self.tray = None
        self.bridge.unsubscribe(self._on_engine_event)
        self.bridge.shutdown(stop_vms=self.stop_vms_on_shutdown)
        Adw.Application.do_shutdown(self)

    # -- per-VM console memory ---------------------------------------------

    def console_fullscreen_ids(self) -> set[str]:
        raw = self.settings.get("console_fullscreen", [])
        if not isinstance(raw, list):
            return set()
        return {str(item) for item in raw}

    def remember_console_fullscreen(self, vm_id: str, entering: bool) -> None:
        """Remember whether a VM's console was last used fullscreen."""
        ids = self.console_fullscreen_ids()
        if entering:
            ids.add(vm_id)
        else:
            ids.discard(vm_id)
        self.settings["console_fullscreen"] = sorted(ids)
        try:
            self.store.save_settings(self.settings)
        except OSError as exc:
            log.warning("could not save settings: %s", exc)

    # -- tray & notifications ---------------------------------------------

    def _register_app_icon(self) -> None:
        icons_dir = Path(__file__).resolve().parents[2] / "data" / "icons"
        if not icons_dir.is_dir():
            return
        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.IconTheme.get_for_display(display).add_search_path(str(icons_dir))

    def _setup_tray(self) -> None:
        try:
            connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        except GLib.Error:
            return
        if not watcher_available(connection):
            return  # no StatusNotifierWatcher: quit prompts instead
        tray = StatusNotifierItem(
            connection,
            app_id=APP_ID,
            icon_name=APP_ID,
            title=APP_NAME,
            on_activate=self.present_main_window,
        )
        tray.start()
        self.tray = tray
        self._update_tray_menu()

    def _update_tray_menu(self) -> None:
        if self.tray is None:
            return
        items: list[MenuItem] = [MenuItem(_("Show Runciter"), self.present_main_window)]
        running = sorted(self._running_ids)
        if running:
            items.append(MenuItem("", is_separator=True))
            for vm_id in running:
                try:
                    vm = self.store.load(vm_id)
                except (OSError, ValueError):
                    continue
                items.append(MenuItem(vm.name, lambda vm_id=vm_id: self._tray_open_console(vm_id)))
            items.append(MenuItem(_("Stop All VMs"), self._stop_all_vms))
        items.append(MenuItem("", is_separator=True))
        items.append(MenuItem(_("Quit"), self.quit))
        self.tray.set_menu(items)

    def _tray_open_console(self, vm_id: str) -> None:
        self.present_main_window()
        if self.window is not None:
            self.window.open_console_for(vm_id)

    def _stop_all_vms(self) -> None:
        manager = self.bridge.manager
        if manager is not None:
            self.bridge.submit(manager.shutdown_all())

    def present_main_window(self) -> None:
        if self.window is not None:
            self.window.set_visible(True)
            self.window.present()

    def notify(self, title: str, body: str) -> None:
        notification = Gio.Notification.new(title)
        notification.set_body(body)
        notification.set_icon(Gio.ThemedIcon.new(APP_ID))
        self.send_notification(None, notification)

    def _on_engine_event(self, event: object) -> None:
        if isinstance(event, StateChanged):
            if event.state in (VmState.STARTING, VmState.RUNNING, VmState.PAUSED):
                self._running_ids.add(event.vm_id)
            else:
                self._running_ids.discard(event.vm_id)
            self._update_tray_menu()
            if event.state == VmState.ERROR:
                vm_name = self._vm_name(event.vm_id)
                log.error("VM %s (%s) entered ERROR state: %s", vm_name, event.vm_id, event.detail)
            if event.state == VmState.STOPPED and event.detail.startswith("guest"):
                vm_name = self._vm_name(event.vm_id)
                self.notify(_("{} stopped").format(vm_name), _("The guest shut down."))
        elif isinstance(event, ErrorEvent):
            vm_name = self._vm_name(event.vm_id)
            log.error("VM %s (%s) error: %s", vm_name, event.vm_id, event.message)
            summary = (event.message.splitlines() or [_("Unknown error")])[0]
            self.notify(_("{} error").format(vm_name), summary)

    def _vm_name(self, vm_id: str) -> str:
        try:
            return self.store.load(vm_id).name
        except (OSError, ValueError):
            return "VM"

    # -- actions -----------------------------------------------------------

    def _install_actions(self) -> None:
        quit_action = Gio.SimpleAction.new("quit", None)
        quit_action.connect("activate", lambda *_: self.quit())
        self.add_action(quit_action)

        about_action = Gio.SimpleAction.new("about", None)
        about_action.connect("activate", self._show_about)
        self.add_action(about_action)

        preferences_action = Gio.SimpleAction.new("preferences", None)
        preferences_action.connect("activate", self._show_preferences)
        self.add_action(preferences_action)

        shortcuts_action = Gio.SimpleAction.new("shortcuts", None)
        shortcuts_action.connect("activate", self._show_shortcuts)
        self.add_action(shortcuts_action)

    def _show_preferences(self, *_args) -> None:
        from runciter.ui.preferences_dialog import PreferencesDialog

        PreferencesDialog(self).present(self.get_active_window())

    def _show_about(self, *_args) -> None:
        dialog = Adw.AboutDialog(
            application_name=APP_NAME,
            application_icon=APP_ID,
            version=__version__,
            developers=["Runciter contributors"],
            copyright="© 2026 Runciter contributors",
            website="https://github.com/rramirezacosta/runciter",
            issue_url="https://github.com/rramirezacosta/runciter/issues",
            support_url="https://github.com/rramirezacosta/runciter#readme",
            license_type=Gtk.License.GPL_3_0,
            comments=_(
                "A clean, modern virtual machine manager for Linux.\n\n"
                "Runciter drives QEMU directly, without libvirt or a background "
                "daemon, and keeps every VM in its own folder with a readable "
                "vm.toml."
            ),
        )
        dialog.set_debug_info(
            "\n".join(
                (
                    f"Runciter {__version__}",
                    f"Python {platform.python_version()}",
                    f"GTK {Gtk.get_major_version()}."
                    f"{Gtk.get_minor_version()}.{Gtk.get_micro_version()}",
                    f"libadwaita {Adw.get_major_version()}."
                    f"{Adw.get_minor_version()}.{Adw.get_micro_version()}",
                    platform.platform(),
                )
            )
        )
        dialog.present(self.get_active_window())

    def _show_shortcuts(self, *_args) -> None:
        dialog = Adw.ShortcutsDialog()
        section = Adw.ShortcutsSection(title=_("General"))
        for accel, title in (
            ("<Primary>N", _("New VM")),
            ("<Primary>R", _("Run / stop the selected VM")),
            ("<Primary>O", _("Open the console")),
            ("<Primary>F", _("Search")),
            ("Delete", _("Delete the selected VM")),
            ("<Primary>comma", _("Preferences")),
            ("<Primary>Q", _("Quit")),
        ):
            item = Adw.ShortcutsItem(title=title, accelerator=accel)
            section.add(item)
        dialog.add(section)

        console_section = Adw.ShortcutsSection(title=_("Console"))
        for accel, title in (
            ("<Primary><Alt>G", _("Release keyboard and pointer grab")),
            ("F6", _("Move focus between console and toolbar")),
            ("F11", _("Toggle fullscreen console")),
            ("<Primary><Alt>F", _("Toggle fullscreen console")),
        ):
            item = Adw.ShortcutsItem(title=title, accelerator=accel)
            console_section.add(item)
        dialog.add(console_section)
        dialog.present(self.get_active_window())

    # -- preferences ---------------------------------------------------------

    def _apply_theme_preference(self) -> None:
        preference = str(self.settings.get("theme", "system"))
        scheme = {
            "light": Adw.ColorScheme.FORCE_LIGHT,
            "dark": Adw.ColorScheme.FORCE_DARK,
        }.get(preference, Adw.ColorScheme.DEFAULT)
        Adw.StyleManager.get_default().set_color_scheme(scheme)
