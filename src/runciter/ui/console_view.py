"""Reusable VM console widget: the guest screen via libmks (QEMU D-Bus display).

libmks is optional at import time so the app still runs where it is not
installed; the view then shows an explanation instead of the console.

Input: Mks.Display handles keyboard and pointer forwarding (default ungrab
shortcut: Ctrl+Alt+G). Clipboard sharing goes through Mks.ClipboardRedirector
when libmks supports it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Graphene", "1.0")

from gi.repository import Adw, Gdk, Gio, GLib, Graphene, Gtk  # noqa: E402

from runciter.core import os_detect, qemu_args, storage, virtio  # noqa: E402
from runciter.core.events import StateChanged, VmState  # noqa: E402
from runciter.core.models import VmConfig  # noqa: E402
from runciter.i18n import _  # noqa: E402

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from runciter.app import RunciterApp

_MKS_ERROR: str | None = None
try:
    gi.require_version("Mks", "1")

    from gi.repository import Mks

    if not hasattr(Mks, "DBusTransport"):
        ver = getattr(Mks, "VERSION_S", "0.x")
        raise ImportError(f"libmks {ver} is too old; requires libmks >= 1.0")
    try:
        gi.require_version("Dex", "1")
        from gi.repository import Dex

        Dex.init()
    except (ValueError, ImportError):
        pass
    Mks.init()
except (ValueError, ImportError) as _exc:  # pragma: no cover - depends on host
    Mks = None  # type: ignore[assignment]
    _MKS_ERROR = str(_exc)


def grab_hint() -> str:
    return _("Press Ctrl+Alt+G to release input")


# QEMU QNum (AT Set 1) keycodes for the Send Key menu.
def send_key_combos() -> dict[str, tuple[str, tuple[int, ...]]]:
    return {
        "ctrl-alt-del": (_("Ctrl+Alt+Delete"), (29, 56, 211)),
        "ctrl-alt-bs": (_("Ctrl+Alt+Backspace"), (29, 56, 14)),
        "ctrl-alt-f1": (_("Ctrl+Alt+F1"), (29, 56, 59)),
        "ctrl-alt-f2": (_("Ctrl+Alt+F2"), (29, 56, 60)),
        "ctrl-alt-f3": (_("Ctrl+Alt+F3"), (29, 56, 61)),
        "f11": (_("F11"), (87,)),
        "print-screen": (_("Print Screen"), (183,)),
    }


def _first_line(exc: BaseException) -> str:
    text = str(exc).strip() or type(exc).__name__
    return text.splitlines()[0]


def _animations_enabled() -> bool:
    """Whether the desktop asks for UI animations (reduced-motion aware)."""
    settings = Gtk.Settings.get_default()
    if settings is None:
        return True
    value = settings.get_property("gtk-enable-animations")
    return True if value is None else bool(value)


def _save_texture_png(texture: Gdk.Texture, path: Path) -> None:
    """Encode `texture` as PNG on disk; runs on a worker thread."""
    path.parent.mkdir(parents=True, exist_ok=True)
    texture.save_to_png(str(path))


def build_send_key_button(
    action_prefix: str, on_combo: Callable[[tuple[int, ...]], None]
) -> tuple[Gtk.MenuButton, Gio.SimpleActionGroup]:
    """Build a Send Key menu button and its matching action group."""
    btn = Gtk.MenuButton()
    btn.set_icon_name("input-keyboard-symbolic")
    btn.add_css_class("icon-button")
    btn.set_tooltip_text(_("Send key combination"))
    btn.update_property([Gtk.AccessibleProperty.LABEL], [_("Send key combination")])
    menu = Gio.Menu()
    group = Gio.SimpleActionGroup()
    for combo_id, (combo_label, codes) in send_key_combos().items():
        menu.append(combo_label, f"{action_prefix}.{combo_id}")
        act = Gio.SimpleAction.new(combo_id, None)
        act.connect("activate", lambda _a, _p, c=codes: on_combo(c))
        group.add_action(act)
    btn.set_menu_model(menu)
    return btn, group


class ConsoleView(Gtk.Box):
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

    # -- connection -------------------------------------------------------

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

    # -- fullscreen top-edge HUD ------------------------------------------

    _FS_TRIGGER_Y = 12.0
    _FS_CANCEL_Y = 24.0
    _FS_REVEAL_DELAY_MS = 80
    _FS_HIDE_DELAY_MS = 500
    _FS_AUTO_HIDE_MS = 3500

    def _build_fullscreen_hud(self) -> Gtk.Box:
        top = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        top.set_halign(Gtk.Align.CENTER)
        top.set_valign(Gtk.Align.START)
        top.set_visible(False)
        top.set_can_target(False)

        hud = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        hud.add_css_class("console-fs-hud")
        hud.set_halign(Gtk.Align.CENTER)
        hud.set_margin_top(10)

        title = Gtk.Label(label=self.vm.name)
        title.add_css_class("console-fs-title")
        hud.append(title)

        exit_btn = Gtk.Button()
        exit_btn.add_css_class("console-fs-btn")
        exit_inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        exit_icon = Gtk.Image.new_from_icon_name("view-restore-symbolic")
        exit_icon.set_pixel_size(14)
        exit_inner.append(exit_icon)
        exit_inner.append(Gtk.Label(label=_("Exit Fullscreen")))
        exit_btn.set_child(exit_inner)
        exit_btn.set_tooltip_text(_("Exit fullscreen (F11 or Ctrl+Alt+F)"))
        exit_btn.connect(
            "clicked", lambda *_: self._on_exit_fullscreen and self._on_exit_fullscreen()
        )
        self._fs_exit_btn = exit_btn
        hud.append(exit_btn)

        shot_btn = Gtk.Button()
        shot_btn.add_css_class("console-fs-icon-btn")
        shot_icon = Gtk.Image.new_from_icon_name("camera-photo-symbolic")
        shot_icon.set_pixel_size(15)
        shot_btn.set_child(shot_icon)
        shot_btn.set_tooltip_text(_("Save guest screenshot"))
        shot_btn.update_property([Gtk.AccessibleProperty.LABEL], [_("Save guest screenshot")])
        shot_btn.connect("clicked", lambda *_: self.take_screenshot())
        self._fs_screenshot_btn = shot_btn
        hud.append(shot_btn)

        if self._on_minimize is not None:
            min_btn = Gtk.Button()
            min_btn.add_css_class("console-fs-icon-btn")
            min_icon = Gtk.Image.new_from_icon_name("window-minimize-symbolic")
            min_icon.set_pixel_size(15)
            min_btn.set_child(min_icon)
            min_btn.set_tooltip_text(_("Minimize to host desktop"))
            min_btn.update_property([Gtk.AccessibleProperty.LABEL], [_("Minimize to host desktop")])
            min_btn.connect("clicked", lambda *_: self._on_minimize and self._on_minimize())
            self._fs_minimize_btn = min_btn
            hud.append(min_btn)

        self._fs_revealer = Gtk.Revealer()
        self._fs_revealer.set_transition_type(Gtk.RevealerTransitionType.CROSSFADE)
        self._fs_revealer.set_transition_duration(160 if _animations_enabled() else 0)
        self._fs_revealer.set_reveal_child(False)
        self._fs_revealer.set_can_target(False)
        self._fs_revealer.set_child(hud)
        top.append(self._fs_revealer)
        return top

    def set_fullscreen(self, active: bool) -> None:
        """Enable or disable the top-edge hover-reveal fullscreen HUD."""
        self._is_fullscreen = active
        self._fs_last_y = None
        self._cancel_fs_timers()
        # Re-read the setting so a runtime reduced-motion change is honored.
        self._fs_revealer.set_transition_duration(160 if _animations_enabled() else 0)
        self._fs_top_box.set_visible(active)
        self._fs_top_box.set_can_target(False)
        self._fs_revealer.set_reveal_child(False)
        self._fs_revealer.set_can_target(False)

    def _cancel_fs_timers(self) -> None:
        for attr in ("_fs_show_source", "_fs_hide_source", "_fs_auto_source"):
            source = getattr(self, attr)
            if source:
                GLib.source_remove(source)
                setattr(self, attr, 0)

    def _on_fs_overlay_motion(
        self, _controller: Gtk.EventControllerMotion, _x: float, y: float
    ) -> None:
        if not self._is_fullscreen:
            return
        self._fs_last_y = y
        revealed = self._fs_revealer.get_reveal_child()
        if y <= self._FS_TRIGGER_Y:
            if self._fs_hide_source:
                GLib.source_remove(self._fs_hide_source)
                self._fs_hide_source = 0
            if not revealed and not self._fs_show_source:
                self._fs_show_source = GLib.timeout_add(
                    self._FS_REVEAL_DELAY_MS, self._reveal_fs_hud
                )
            return
        if revealed:
            keep_open_y = max(self._fs_top_box.get_height(), 48) + 16
            if y <= keep_open_y:
                if self._fs_hide_source:
                    GLib.source_remove(self._fs_hide_source)
                    self._fs_hide_source = 0
                self._restart_fs_auto_hide()
            elif not self._fs_hide_source:
                self._fs_hide_source = GLib.timeout_add(self._FS_HIDE_DELAY_MS, self._hide_fs_hud)
        elif self._fs_show_source and y > self._FS_CANCEL_Y:
            GLib.source_remove(self._fs_show_source)
            self._fs_show_source = 0

    def _on_fs_overlay_leave(self, *_args) -> None:
        if not self._is_fullscreen:
            return
        # If the pointer exited at the top edge (e.g. monitor top boundary),
        # keep any pending reveal active instead of cancelling it.
        if self._fs_last_y is not None and self._fs_last_y <= self._FS_TRIGGER_Y:
            return
        if self._fs_show_source:
            GLib.source_remove(self._fs_show_source)
            self._fs_show_source = 0
        if self._fs_revealer.get_reveal_child() and not self._fs_hide_source:
            self._fs_hide_source = GLib.timeout_add(self._FS_HIDE_DELAY_MS, self._hide_fs_hud)

    def _restart_fs_auto_hide(self) -> None:
        """Hide the HUD a few seconds after it was last used."""
        if self._fs_auto_source:
            GLib.source_remove(self._fs_auto_source)
        self._fs_auto_source = GLib.timeout_add(self._FS_AUTO_HIDE_MS, self._auto_hide_fs_hud)

    def _auto_hide_fs_hud(self) -> bool:
        self._fs_auto_source = 0
        return self._hide_fs_hud()

    def _reveal_fs_hud(self) -> bool:
        self._fs_show_source = 0
        if self._is_fullscreen:
            self._fs_top_box.set_can_target(True)
            self._fs_revealer.set_can_target(True)
            self._fs_revealer.set_reveal_child(True)
            self._restart_fs_auto_hide()
        return GLib.SOURCE_REMOVE

    def _hide_fs_hud(self) -> bool:
        self._fs_hide_source = 0
        if self._fs_auto_source:
            GLib.source_remove(self._fs_auto_source)
            self._fs_auto_source = 0
        self._fs_revealer.set_reveal_child(False)
        self._fs_revealer.set_can_target(False)
        self._fs_top_box.set_can_target(False)
        return GLib.SOURCE_REMOVE

    # -- thumbnails & screenshots -----------------------------------------

    def _render_display_texture(self) -> Gdk.Texture | None:
        if self.display_widget is None:
            return None
        width = self.display_widget.get_width()
        height = self.display_widget.get_height()
        if width <= 0 or height <= 0:
            return None
        with contextlib.suppress(Exception):
            native = self.get_native()
            if native is None:
                return None
            renderer = native.get_renderer()
            if renderer is None:
                return None
            paintable = Gtk.WidgetPaintable.new(self.display_widget)
            snapshot = Gtk.Snapshot.new()
            paintable.snapshot(snapshot, width, height)
            node = snapshot.to_node()
            if node is None:
                return None
            return renderer.render_texture(node, Graphene.Rect().init(0, 0, width, height))
        return None

    def capture_thumbnail(self) -> bool:
        texture = self._render_display_texture()
        if texture is None:
            return False
        self._queue_thumbnail(texture)
        return True

    def _thumbnail_path(self) -> Path:
        return self.store.paths.cache_dir / "thumbnails" / f"{self.vm.id}.png"

    def _queue_thumbnail(self, texture: Gdk.Texture) -> None:
        """Persist `texture` as the VM thumbnail without blocking the main loop.

        The GPU readback must happen on the GTK thread, but PNG encoding and
        the file write run on a worker thread. A generation counter drops
        captures superseded by a newer one.
        """
        self._thumb_gen += 1
        gen = self._thumb_gen
        if not hasattr(Gdk, "TextureDownloader"):
            # GTK < 4.10 has no downloader; fall back to the synchronous path.
            self._write_thumbnail(gen, texture)
            return
        try:
            downloader = Gdk.TextureDownloader.new(texture)
            downloader.set_format(Gdk.MemoryFormat.R8G8B8A8)
            pixels, stride = downloader.download_bytes()
        except GLib.Error as exc:
            log.warning("Console [%s]: thumbnail download failed: %s", self.vm.name, exc.message)
            return
        memory = Gdk.MemoryTexture.new(
            texture.get_width(),
            texture.get_height(),
            Gdk.MemoryFormat.R8G8B8A8,
            pixels,
            stride,
        )
        self.bridge.submit(
            asyncio.to_thread(_save_texture_png, memory, self._thumbnail_path()),
            on_done=lambda _result: self._thumbnail_saved(gen),
            on_error=lambda exc: log.warning(
                "Console [%s]: thumbnail write failed: %s", self.vm.name, exc
            ),
        )

    def _write_thumbnail(self, gen: int, texture: Gdk.Texture) -> None:
        try:
            _save_texture_png(texture, self._thumbnail_path())
        except Exception as exc:
            log.warning("Console [%s]: thumbnail write failed: %s", self.vm.name, exc)
            return
        self._thumbnail_saved(gen)

    def _thumbnail_saved(self, gen: int) -> None:
        if self._disposed or gen != self._thumb_gen:
            return
        if self._on_thumbnail_updated is not None:
            self._on_thumbnail_updated()

    def _default_screenshots_dir(self) -> Path:
        pictures = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_PICTURES)
        base = Path(pictures) if pictures else (Path.home() / "Pictures")
        return base / "Runciter"

    def take_screenshot(self, dest_dir: Path | None = None) -> Path | None:
        """Capture the current guest frame to a PNG file, clipboard, and VM thumbnail."""
        texture = self._render_display_texture()
        if texture is None:
            self.show_hint(_("No console frame available to capture"), duration_s=3)
            return None

        target_dir = dest_dir if dest_dir is not None else self._default_screenshots_dir()
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        slug = qemu_args.slugify(self.vm.name)
        out_path = target_dir / f"{slug}-{stamp}.png"
        suffix = 1
        while out_path.exists():
            out_path = target_dir / f"{slug}-{stamp}-{suffix}.png"
            suffix += 1

        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            texture.save_to_png(str(out_path))
        except Exception as exc:
            self.show_hint(
                _("Could not save screenshot: {}").format(_first_line(exc)),
                duration_s=4,
            )
            return None

        self._queue_thumbnail(texture)
        copied = False
        with contextlib.suppress(Exception):
            display = Gdk.Display.get_default()
            if display is not None:
                display.get_clipboard().set(texture)
                copied = True

        if copied:
            self.show_hint(
                _("Screenshot saved to {} (also copied)").format(out_path.name),
                duration_s=4,
            )
        else:
            self.show_hint(_("Screenshot saved to {}").format(out_path.name), duration_s=4)
        return out_path

    # -- paused-state chrome ----------------------------------------------

    def _build_pause_overlay(self) -> Gtk.Revealer:
        # Overlay (not Box): centers the badge on both axes regardless of size.
        scrim = Gtk.Overlay()
        scrim.add_css_class("console-pause-scrim")

        badge = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        badge.add_css_class("console-pause-badge")
        badge.set_halign(Gtk.Align.CENTER)
        badge.set_valign(Gtk.Align.CENTER)
        pause_icon = Gtk.Image.new_from_icon_name("media-playback-pause-symbolic")
        pause_icon.set_pixel_size(16)
        badge.append(pause_icon)
        badge.append(Gtk.Label(label=_("Paused")))
        scrim.add_overlay(badge)

        revealer = Gtk.Revealer()
        revealer.set_transition_type(Gtk.RevealerTransitionType.CROSSFADE)
        revealer.set_transition_duration(180)
        revealer.set_can_target(False)
        revealer.set_reveal_child(False)
        revealer.set_child(scrim)
        return revealer

    def _apply_pause_chrome(self) -> None:
        """Mirror the paused state: desaturate the guest screen and show the badge."""
        if self._is_paused:
            self.console_box.add_css_class("is-paused")
        else:
            self.console_box.remove_css_class("is-paused")
        self._pause_revealer.set_reveal_child(self._is_paused)

    def _sync_initial_pause_state(self) -> None:
        """Pick up a VM that was already paused before this console opened."""
        main_window = self.app.window
        if main_window is None:
            return
        state = main_window.states.get(self.vm.id)
        self._is_paused = state == VmState.PAUSED
        if self._is_paused:
            self._vm_state_label = _("Paused")
        self._apply_pause_chrome()

    # -- VM controls & events ---------------------------------------------

    def toggle_pause(self) -> None:
        manager = self.bridge.manager
        if manager is None:
            return
        self.bridge.submit(
            manager.toggle_pause(self.vm.id),
            on_error=lambda exc: (
                None if self._disposed else self.show_hint(_first_line(exc), duration_s=4)
            ),
        )

    def engine_action(self, action: str) -> None:
        manager = self.bridge.manager
        if manager is None:
            return
        if action == "stop":
            coro = manager.stop(self.vm.id)
        elif action == "reset":
            coro = manager.reset(self.vm.id)
        else:
            return
        self.bridge.submit(
            coro,
            on_error=lambda exc: (
                None if self._disposed else self.show_hint(_first_line(exc), duration_s=4)
            ),
        )

    def insert_virtio_drivers(self) -> None:
        """Download (if needed) and live-insert virtio-win.iso into the VM."""
        manager = self.bridge.manager
        if manager is None or self._virtio_inserting:
            return
        self._virtio_inserting = True

        last_pct = -1

        def on_progress(downloaded: int, total: int | None) -> None:
            nonlocal last_pct
            if total and total > 0:
                pct = min(100, int(downloaded * 100 / total))
                if pct == last_pct:
                    return
                last_pct = pct
                msg = _("Downloading VirtIO drivers… %d%%") % pct
            else:
                msg = _("Downloading VirtIO drivers… %s") % storage.format_bytes(downloaded)
            GLib.idle_add(self.show_hint, msg)

        if virtio.find_virtio_iso(self.store.paths) is None:
            self.show_hint(_("Downloading VirtIO drivers…"))

        async def _run() -> None:
            iso_path = await virtio.ensure_virtio_iso(self.store.paths, on_progress=on_progress)
            await manager.insert_cdrom(self.vm.id, iso_path)

        def on_done(_r: object) -> None:
            self._virtio_inserting = False
            self.show_hint(
                _("VirtIO drivers CD inserted — run virtio-win-guest-tools.exe in Windows"),
                duration_s=6,
            )

        def on_error(exc: BaseException) -> None:
            self._virtio_inserting = False
            self.show_hint(
                _("Could not insert VirtIO drivers: %s") % _first_line(exc),
                duration_s=5,
            )

        self.bridge.submit(_run(), on_done=on_done, on_error=on_error)

    def eject_virtio_drivers(self) -> None:
        """Live-eject the VirtIO drivers CD from the running VM."""
        manager = self.bridge.manager
        if manager is None:
            return
        self.bridge.submit(
            manager.eject_cdrom(self.vm.id),
            on_done=lambda _r: self.show_hint(_("VirtIO drivers CD ejected")),
            on_error=lambda exc: self.show_hint(
                _("Could not eject VirtIO drivers CD: %s") % _first_line(exc),
                duration_s=5,
            ),
        )

    def _notify_state(self) -> None:
        if self._on_state_changed is not None:
            self._on_state_changed(self._vm_state_label, self._is_paused)

    def _on_engine_event(self, event: object) -> None:
        if self._disposed or not isinstance(event, StateChanged) or event.vm_id != self.vm.id:
            return
        self._is_paused = event.state == VmState.PAUSED
        self._apply_pause_chrome()
        if event.state == VmState.PAUSED:
            self.capture_thumbnail()
            self._vm_state_label = _("Paused")
            self._notify_state()
        elif event.state == VmState.RUNNING:
            self._vm_state_label = _("Running")
            self._notify_state()
        elif event.state == VmState.STOPPED:
            self.capture_thumbnail()
            self._vm_state_label = _("Stopped")
            self._notify_state()
            self._show_error(
                _("The VM has stopped"),
                _("You can start it again or return to the overview."),
                restart=True,
            )
        elif event.state == VmState.HIBERNATED:
            self.capture_thumbnail()
            self._vm_state_label = _("Hibernated")
            self._notify_state()
            self._show_error(
                _("The VM was hibernated"),
                _("Resume it from the overview to continue."),
                restart=False,
            )
        elif event.state == VmState.ERROR:
            self._vm_state_label = _("Error")
            self._notify_state()
            self._show_error(
                _("The VM reported an error"),
                event.detail or _("Unknown error"),
                restart=True,
            )
