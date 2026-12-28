"""Console fullscreen top-edge HUD and paused-state overlay."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import GLib, Gtk  # noqa: E402

from runciter.core.events import VmState  # noqa: E402
from runciter.i18n import _  # noqa: E402
from runciter.ui.console_view.helpers import _animations_enabled  # noqa: E402


class ConsoleHudMixin:
    """Hover-activated fullscreen HUD and pause dimming/overlay chrome."""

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
