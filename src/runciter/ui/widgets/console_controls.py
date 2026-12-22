"""Header-bar controls for a VM console, shared by every console surface.

The embedded console (main window) and the standalone console window need the
same cluster of buttons; they differ only in whether a "pop out" or "attach"
action exists and in what fullscreen means for them. Each button operates on
the view returned by `get_view`, so the same widget works for both.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import Gio, Gtk  # noqa: E402

from runciter.i18n import _  # noqa: E402
from runciter.ui.console_view import build_send_key_button  # noqa: E402
from runciter.ui.widgets.common import icon, icon_button  # noqa: E402

if TYPE_CHECKING:
    from runciter.ui.console_view import ConsoleView


class ConsoleControls(Gtk.Box):
    """Icon cluster for pause/reset/fullscreen/stop/clipboard/fit/send-key."""

    def __init__(
        self,
        get_view: Callable[[], ConsoleView | None],
        *,
        on_popout: Callable[[], None] | None = None,
        on_attach: Callable[[], None] | None = None,
        on_fullscreen: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        self.set_valign(Gtk.Align.CENTER)
        self._get_view = get_view
        self._on_fullscreen = on_fullscreen
        self._syncing = False

        self.clipboard_btn = Gtk.ToggleButton()
        self.clipboard_btn.set_child(icon("edit-paste-symbolic", 16))
        self.clipboard_btn.add_css_class("icon-button")
        self.clipboard_btn.set_tooltip_text(_("Share clipboard with guest"))
        self.clipboard_btn.update_property(
            [Gtk.AccessibleProperty.LABEL], [_("Share clipboard with guest")]
        )
        self.clipboard_btn.connect("toggled", self._on_clipboard_toggled)
        self.append(self.clipboard_btn)

        self.fit_btn = Gtk.ToggleButton()
        self.fit_btn.set_child(icon("zoom-fit-best-symbolic", 16))
        self.fit_btn.add_css_class("icon-button")
        self.fit_btn.set_tooltip_text(_("Resize guest resolution to window"))
        self.fit_btn.update_property(
            [Gtk.AccessibleProperty.LABEL], [_("Resize guest resolution to window")]
        )
        self.fit_btn.connect("toggled", self._on_fit_toggled)
        self.append(self.fit_btn)

        send_key_btn, key_group = build_send_key_button("console-keys", self._on_send_key)
        self.insert_action_group("console-keys", key_group)
        self.append(send_key_btn)

        media_btn, media_group = self._build_media_button()
        self.insert_action_group("console-media", media_group)
        self.append(media_btn)

        self.screenshot_btn = icon_button(
            "camera-photo-symbolic", tooltip=_("Take screenshot & refresh preview")
        )
        self.screenshot_btn.connect(
            "clicked", lambda *_: self._with_view(lambda v: v.take_screenshot())
        )
        self.append(self.screenshot_btn)

        self.pause_btn = icon_button("media-playback-pause-symbolic", tooltip=_("Pause guest"))
        self.pause_btn.connect("clicked", lambda *_: self._with_view(lambda v: v.toggle_pause()))
        self.append(self.pause_btn)

        reset_btn = icon_button("view-refresh-symbolic", tooltip=_("Reset guest"))
        reset_btn.connect("clicked", lambda *_: self._with_view(lambda v: v.engine_action("reset")))
        self.append(reset_btn)

        if on_fullscreen is not None:
            self.fullscreen_btn = icon_button(
                "view-fullscreen-symbolic", tooltip=_("Toggle fullscreen (F11 or Ctrl+Alt+F)")
            )
            self.fullscreen_btn.connect("clicked", lambda *_: on_fullscreen())
            self.append(self.fullscreen_btn)

        if on_popout is not None:
            self.popout_btn = icon_button(
                "window-new-symbolic", tooltip=_("Pop out console to separate window")
            )
            self.popout_btn.connect("clicked", lambda *_: on_popout())
            self.append(self.popout_btn)

        if on_attach is not None:
            self.attach_btn = icon_button(
                "window-restore-symbolic", tooltip=_("Attach console back to main window")
            )
            self.attach_btn.connect("clicked", lambda *_: on_attach())
            self.append(self.attach_btn)

        stop_btn = icon_button(
            "media-playback-stop-symbolic",
            "destructive-icon",
            tooltip=_("Shut down guest (graceful)"),
        )
        stop_btn.connect("clicked", lambda *_: self._with_view(lambda v: v.engine_action("stop")))
        self.append(stop_btn)

    # -- public API --------------------------------------------------------

    def sync(self, view: ConsoleView) -> None:
        """Reflect a (possibly new) console view's state in the toggles."""
        self._syncing = True
        try:
            self.fit_btn.set_active(view.auto_resize and view.auto_resize_available)
            self._sync_fit_tooltip(view.auto_resize_available)
            self.clipboard_btn.set_active(view.clipboard_enabled)
            self.clipboard_btn.set_sensitive(view.clipboard_available)
            self._sync_clipboard_tooltip(view.clipboard_enabled and view.clipboard_available)
        finally:
            self._syncing = False
        self.set_paused(view.is_paused)

    def _sync_fit_tooltip(self, available: bool) -> None:
        if available:
            text = _("Resize guest resolution to window")
        else:
            text = _("This guest can't follow window resizes")
        self.fit_btn.set_tooltip_text(text)
        self.fit_btn.update_property([Gtk.AccessibleProperty.LABEL], [text])

    def _sync_clipboard_tooltip(self, shared: bool) -> None:
        text = (
            _("Clipboard shared with guest (click to stop)")
            if shared
            else _("Share clipboard with guest")
        )
        self.clipboard_btn.set_tooltip_text(text)
        self.clipboard_btn.update_property([Gtk.AccessibleProperty.LABEL], [text])

    def set_paused(self, paused: bool) -> None:
        self.pause_btn.set_child(
            icon(
                "media-playback-start-symbolic" if paused else "media-playback-pause-symbolic",
                16,
            )
        )
        self.pause_btn.set_tooltip_text(_("Resume guest") if paused else _("Pause guest"))

    def set_fullscreen(self, entering: bool) -> None:
        if hasattr(self, "fullscreen_btn"):
            self.fullscreen_btn.set_child(
                icon("view-restore-symbolic" if entering else "view-fullscreen-symbolic", 16)
            )

    def set_clipboard_sensitive(self, available: bool) -> None:
        self.clipboard_btn.set_sensitive(available)

    def focus_first(self) -> None:
        """Move keyboard focus to the first usable control."""
        child = self.get_first_child()
        while child is not None:
            if child.get_can_focus() and child.get_sensitive() and child.get_visible():
                child.grab_focus()
                return
            child = child.get_next_sibling()

    # -- internals ---------------------------------------------------------

    def _with_view(self, action: Callable[[ConsoleView], None]) -> None:
        view = self._get_view()
        if view is not None:
            action(view)

    def _on_clipboard_toggled(self, btn: Gtk.ToggleButton) -> None:
        if not self._syncing:
            self._with_view(lambda v: v.set_clipboard_enabled(btn.get_active()))
            self._sync_clipboard_tooltip(btn.get_active())

    def _on_fit_toggled(self, btn: Gtk.ToggleButton) -> None:
        if self._syncing:
            return
        view = self._get_view()
        if view is None:
            return
        if btn.get_active() and not view.auto_resize_available:
            # The guest ignores the resize request; explain instead of
            # leaving the toggle on with no visible effect.
            self._syncing = True
            btn.set_active(False)
            self._syncing = False
            view.show_hint(
                _(
                    "This guest can't follow window resizes while running. "
                    "Set the console resolution in the VM settings and restart it."
                ),
                duration_s=6,
            )
            return
        view.set_auto_resize(btn.get_active())

    def _on_send_key(self, codes: tuple[int, ...]) -> None:
        self._with_view(lambda v: v.send_key_combo(codes))

    def _build_media_button(self) -> tuple[Gtk.MenuButton, Gio.SimpleActionGroup]:
        btn = Gtk.MenuButton()
        btn.set_icon_name("media-optical-symbolic")
        btn.add_css_class("icon-button")
        btn.set_tooltip_text(_("Guest media & VirtIO drivers"))
        btn.update_property([Gtk.AccessibleProperty.LABEL], [_("Guest media & VirtIO drivers")])
        menu = Gio.Menu()
        menu.append(_("Insert VirtIO Drivers CD"), "console-media.insert-virtio")
        menu.append(_("Eject VirtIO Drivers CD"), "console-media.eject-virtio")
        group = Gio.SimpleActionGroup()
        insert_act = Gio.SimpleAction.new("insert-virtio", None)
        insert_act.connect(
            "activate", lambda *_a: self._with_view(lambda v: v.insert_virtio_drivers())
        )
        group.add_action(insert_act)
        eject_act = Gio.SimpleAction.new("eject-virtio", None)
        eject_act.connect(
            "activate", lambda *_a: self._with_view(lambda v: v.eject_virtio_drivers())
        )
        group.add_action(eject_act)
        btn.set_menu_model(menu)
        return btn, group
