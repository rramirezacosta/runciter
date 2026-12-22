"""Sidebar row for one VM."""

from __future__ import annotations

from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Pango", "1.0")

from gi.repository import Gdk, Gio, Gtk, Pango  # noqa: E402

from runciter.core.events import VmState  # noqa: E402
from runciter.core.models import VmConfig  # noqa: E402
from runciter.i18n import _  # noqa: E402
from runciter.ui.widgets.common import guest_tile, icon, label, status_dot  # noqa: E402


def _state_text(state: VmState) -> str:
    """The translated state name (resolved at call time, not import time)."""
    return {
        VmState.RUNNING: _("Running"),
        VmState.PAUSED: _("Paused"),
        VmState.STARTING: _("Starting…"),
        VmState.STOPPING: _("Stopping…"),
        VmState.HIBERNATED: _("Hibernated"),
        VmState.ERROR: _("Error"),
        VmState.STOPPED: _("Stopped"),
    }[state]


_DOT_STATE = {
    VmState.RUNNING: "running",
    VmState.PAUSED: "paused",
    VmState.STARTING: "paused",
    VmState.STOPPING: "paused",
    VmState.HIBERNATED: "paused",
    VmState.ERROR: "error",
    VmState.STOPPED: "stopped",
}


def format_memory(mb: int) -> str:
    if mb < 1024:
        return f"{mb} MB"
    gb = mb / 1024
    return f"{gb:g} GB"


class VmRow(Gtk.ListBoxRow):
    """A VM in the sidebar list."""

    __gtype_name__ = "RunciterVmRow"

    def __init__(
        self,
        vm: VmConfig,
        on_action: Callable[[str, str], None] | None = None,
    ) -> None:
        super().__init__()
        self.vm = vm
        self.state = VmState.STOPPED
        self._on_action = on_action
        self._hovered = False
        self._selected = False
        self._popover: Gtk.PopoverMenu | None = None
        self.add_css_class("vm-row")

        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        box.add_css_class("vm-row-inner")
        self._tile_slot = Gtk.Box()
        self._tile_slot.set_hexpand(False)
        self._tile_slot.set_vexpand(False)
        self._tile_slot.set_valign(Gtk.Align.CENTER)
        self._tile_slot.append(guest_tile(vm.name, vm.os_hint, 36))
        box.append(self._tile_slot)

        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text.set_hexpand(True)
        text.set_valign(Gtk.Align.CENTER)
        title_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        title_box.set_valign(Gtk.Align.CENTER)
        self._color_tag_dot = Gtk.Box()
        self._color_tag_dot.add_css_class("color-tag-dot")
        self._color_tag_dot.set_valign(Gtk.Align.CENTER)
        self._color_tag_dot.set_visible(False)
        title_box.append(self._color_tag_dot)
        self.title_label = label(vm.name, "vm-name")
        self.title_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.title_label.set_hexpand(True)
        title_box.append(self.title_label)
        self.sub_label = label("", "vm-sub")
        self.sub_label.set_ellipsize(Pango.EllipsizeMode.END)
        text.append(title_box)
        text.append(self.sub_label)
        box.append(text)

        trailing = Gtk.Box()
        trailing.set_size_request(26, 26)
        trailing.set_hexpand(False)
        trailing.set_vexpand(False)
        trailing.set_halign(Gtk.Align.CENTER)
        trailing.set_valign(Gtk.Align.CENTER)

        self._quick_icon = icon("media-playback-start-symbolic", 14)
        self._quick_btn = Gtk.Button()
        self._quick_btn.set_child(self._quick_icon)
        self._quick_btn.add_css_class("icon-button")
        self._quick_btn.add_css_class("row-quick-action")
        self._quick_btn.set_tooltip_text(_("Run VM"))
        self._quick_btn.update_property([Gtk.AccessibleProperty.LABEL], [_("Run VM")])
        self._quick_btn.set_halign(Gtk.Align.CENTER)
        self._quick_btn.set_valign(Gtk.Align.CENTER)
        self._quick_btn.set_visible(False)
        self._quick_btn.connect("clicked", self._on_quick_clicked)
        trailing.append(self._quick_btn)

        self.dot = status_dot("stopped")
        self.dot.set_hexpand(True)
        self.dot.set_vexpand(True)
        trailing.append(self.dot)
        box.append(trailing)
        self.set_child(box)

        if on_action is not None:
            self._install_interactions()
        self._sync_color_tag()
        self.set_state(VmState.STOPPED)

    def _sync_color_tag(self) -> None:
        for cls in list(self._color_tag_dot.get_css_classes()):
            if cls.startswith("tag-color-"):
                self._color_tag_dot.remove_css_class(cls)
        if self.vm.color_tag:
            self._color_tag_dot.add_css_class(f"tag-color-{self.vm.color_tag}")
            self._color_tag_dot.set_tooltip_text(self.vm.color_tag.capitalize())
            self._color_tag_dot.set_visible(True)
        else:
            self._color_tag_dot.set_visible(False)

    def refresh_tile(self) -> None:
        while (child := self._tile_slot.get_first_child()) is not None:
            self._tile_slot.remove(child)
        self._tile_slot.append(guest_tile(self.vm.name, self.vm.os_hint, 36))
        self._sync_color_tag()

    def _install_interactions(self) -> None:
        motion = Gtk.EventControllerMotion()
        motion.connect("enter", lambda *_: self._set_hovered(True))
        motion.connect("leave", lambda *_: self._set_hovered(False))
        self.add_controller(motion)

        right_click = Gtk.GestureClick()
        right_click.set_button(Gdk.BUTTON_SECONDARY)
        right_click.connect("pressed", self._on_right_click)
        self.add_controller(right_click)

        # Keyboard equivalent of the context menu (Menu key / Shift+F10).
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_key_pressed)
        self.add_controller(keys)

        group = Gio.SimpleActionGroup()
        for name in (
            "start",
            "stop",
            "force-stop",
            "console",
            "edit",
            "show-files",
            "delete",
            "restore-hibernate",
            "discard-hibernate",
        ):
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", lambda _a, _p, n=name: self._emit(n))
            group.add_action(act)
        self.insert_action_group("row", group)

    def _emit(self, action: str) -> None:
        if self._on_action is not None:
            self._on_action(self.vm.id, action)

    def set_selected(self, selected: bool) -> None:
        """Track selection so the quick action is reachable without a pointer."""
        self._selected = selected
        self._sync_quick_button()

    def _set_hovered(self, hovered: bool) -> None:
        self._hovered = hovered
        self._sync_quick_button()

    def _sync_quick_button(self) -> None:
        if self._on_action is None:
            return
        if self.state in (VmState.STARTING, VmState.STOPPING):
            self._quick_btn.set_visible(False)
            self.dot.set_visible(True)
            return
        running = self.state in (VmState.RUNNING, VmState.PAUSED)
        if running:
            icon_name = "utilities-terminal-symbolic"
            label_text = _("Open Console")
        elif self.state == VmState.HIBERNATED:
            icon_name = "media-playback-start-symbolic"
            label_text = _("Resume from Disk")
        else:
            icon_name = "media-playback-start-symbolic"
            label_text = _("Run VM")
        # Update the existing Gtk.Image in place rather than replacing the
        # button's child: _sync_quick_button runs from EventControllerMotion
        # enter/leave callbacks, and unparenting a child mid-crossing causes
        # GTK4's gtk_synthesize_crossing_events to dereference a NULL parent.
        if self._quick_icon.get_icon_name() != icon_name:
            self._quick_icon.set_from_icon_name(icon_name)
            self._quick_btn.set_tooltip_text(label_text)
            self._quick_btn.update_property([Gtk.AccessibleProperty.LABEL], [label_text])
        show_quick = self._hovered or self._selected
        self._quick_btn.set_visible(show_quick)
        self.dot.set_visible(not show_quick)

    def _on_quick_clicked(self, *_args) -> None:
        if self.state in (VmState.RUNNING, VmState.PAUSED):
            self._emit("console")
        elif self.state == VmState.HIBERNATED:
            self._emit("restore-hibernate")
        else:
            self._emit("start")

    def _on_key_pressed(
        self, _c: Gtk.EventControllerKey, keyval: int, _keycode: int, state: Gdk.ModifierType
    ) -> bool:
        menu_key = keyval == Gdk.KEY_Menu
        shift_f10 = keyval == Gdk.KEY_F10 and bool(state & Gdk.ModifierType.SHIFT_MASK)
        if menu_key or shift_f10:
            width = self.get_width()
            height = self.get_height()
            self._show_context_menu(width / 2, height / 2)
            return True
        return False

    def _on_right_click(self, _gesture: Gtk.GestureClick, _n: int, x: float, y: float) -> None:
        self._show_context_menu(x, y)

    def _show_context_menu(self, x: float, y: float) -> None:
        menu = Gio.Menu()
        running = self.state in (VmState.RUNNING, VmState.PAUSED)
        hibernated = self.state == VmState.HIBERNATED
        busy = self.state in (VmState.STARTING, VmState.STOPPING)
        primary = Gio.Menu()
        if running:
            primary.append(_("Open Console"), "row.console")
            primary.append(_("Stop"), "row.stop")
            primary.append(_("Force Stop"), "row.force-stop")
        elif hibernated:
            primary.append(_("Resume from Disk"), "row.restore-hibernate")
            primary.append(_("Discard Saved State…"), "row.discard-hibernate")
        elif busy:
            primary.append(_("Force Stop"), "row.force-stop")
        else:
            primary.append(_("Run"), "row.start")
        menu.append_section(None, primary)

        manage = Gio.Menu()
        manage.append(_("Edit Settings…"), "row.edit")
        manage.append(_("Show in Files"), "row.show-files")
        menu.append_section(None, manage)

        if not running and not busy:
            danger = Gio.Menu()
            danger.append(_("Delete VM…"), "row.delete")
            menu.append_section(None, danger)

        if self._popover is not None:
            self._popover.unparent()
        popover = Gtk.PopoverMenu.new_from_model(menu)
        popover.set_parent(self)
        popover.set_has_arrow(False)
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
        popover.set_pointing_to(rect)
        popover.popup()
        self._popover = popover

    def set_state(self, state: VmState, detail: str = "") -> None:
        self.state = state
        for cls in ("dot-running", "dot-paused", "dot-stopped", "dot-error", "dot-busy"):
            self.dot.remove_css_class(cls)
        self.dot.add_css_class(f"dot-{_DOT_STATE[state]}")
        if state in (VmState.STARTING, VmState.STOPPING):
            # A faster pulse distinguishes transitioning rows from steady ones.
            self.dot.add_css_class("dot-busy")
        is_error = state == VmState.ERROR
        if is_error:
            self.sub_label.add_css_class("vm-sub-error")
        else:
            self.sub_label.remove_css_class("vm-sub-error")
        state_text = _state_text(state)
        parts = [state_text]
        if state == VmState.HIBERNATED:
            parts.append(_("saved · {}").format(format_memory(self.vm.memory.mb)))
        elif state in (VmState.RUNNING, VmState.PAUSED, VmState.STOPPED, VmState.STARTING):
            parts.append(f"{self.vm.cpu.count} vCPU · {format_memory(self.vm.memory.mb)}")
        if is_error and detail.strip():
            parts.append(detail.strip().splitlines()[0])
            self.sub_label.set_tooltip_text(detail.strip())
        else:
            self.sub_label.set_tooltip_text(None)
        self.sub_label.set_text(" · ".join(parts))
        self.update_property(
            [Gtk.AccessibleProperty.LABEL],
            [f"{self.vm.name}, {state_text}"],
        )
        self._sync_quick_button()
