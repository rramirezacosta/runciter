"""Detail pane hero section: state formatting, preview, badges, and actions."""

from __future__ import annotations

import time
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import Gtk  # noqa: E402

from runciter.core import os_detect  # noqa: E402
from runciter.core.events import VmState  # noqa: E402
from runciter.core.models import VmConfig  # noqa: E402
from runciter.i18n import _  # noqa: E402
from runciter.ui.widgets import button, state_pill, text_pill  # noqa: E402
from runciter.ui.widgets.vm_menu import build_vm_menu  # noqa: E402


def _state_title(state: VmState) -> str:
    """The translated state name (resolved at call time, not import time)."""
    return {
        VmState.RUNNING: _("Running"),
        VmState.PAUSED: _("Paused"),
        VmState.STARTING: _("Starting"),
        VmState.STOPPING: _("Stopping"),
        VmState.HIBERNATED: _("Hibernated"),
        VmState.ERROR: _("Error"),
        VmState.STOPPED: _("Stopped"),
    }[state]


_PILL_STATE = {
    VmState.RUNNING: "running",
    VmState.PAUSED: "paused",
    VmState.STARTING: "paused",
    VmState.STOPPING: "paused",
    VmState.HIBERNATED: "paused",
    VmState.ERROR: "stopped",
    VmState.STOPPED: "stopped",
}

_MAX_LOG_LINES = 8


def _format_uptime(seconds: float) -> str:
    total = max(0, int(seconds))
    if total < 60:
        return f"{total}s"
    minutes, _sec = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


class DetailHeroMixin:
    """Preview thumbnail, OS subtitle, state badges, actions, and colour tag."""

    def _thumbnail_path(self, vm_id: str) -> Path:
        return self.window.store.paths.cache_dir / "thumbnails" / f"{vm_id}.png"

    def _rebuild_preview(self) -> None:
        if self.vm is None:
            return
        self._clear(self._hero_preview_slot)
        thumb = self._thumbnail_path(self.vm.id)
        if not thumb.is_file():
            self._hero_preview_slot.set_visible(False)
            return
        picture = Gtk.Picture.new_for_filename(str(thumb))
        picture.set_content_fit(Gtk.ContentFit.COVER)
        picture.set_size_request(144, 88)
        frame = Gtk.Box()
        frame.add_css_class("preview-frame")
        frame.set_overflow(Gtk.Overflow.HIDDEN)
        frame.append(picture)
        frame.set_tooltip_text(_("Last console preview — click to open console"))
        click = Gtk.GestureClick()
        click.connect("pressed", lambda *_: self.window.activate_action("win.console", None))
        frame.add_controller(click)
        self._hero_preview_slot.append(frame)
        self._hero_preview_slot.set_visible(True)

    @staticmethod
    def _os_line(vm: VmConfig) -> str:
        badge = os_detect.resolve_badge(vm.os_hint, vm.name)
        name = f"{badge.label} {vm.os_version}".strip()
        parts = [name, vm.system.machine]
        if vm.media:
            parts.append(Path(vm.media[0].path).name)
        return " · ".join(parts)

    def _rebuild_badges(self) -> None:
        if self.vm is None:
            return
        self._clear(self._hero_badges)
        state_text = _state_title(self.state)
        if self.state == VmState.RUNNING and self.vm.id in self._started_at:
            elapsed = time.monotonic() - self._started_at[self.vm.id]
            state_text = f"{state_text} · {_format_uptime(elapsed)}"
        badges: list[tuple[str, Gtk.Widget]] = [
            (state_text, state_pill(_PILL_STATE[self.state], state_text)),
            (
                "UEFI" if self.vm.system.firmware == "uefi" else "BIOS",
                text_pill("UEFI" if self.vm.system.firmware == "uefi" else "BIOS", "pill-neutral"),
            ),
            (self.vm.system.arch, text_pill(self.vm.system.arch, "pill-neutral")),
        ]
        if self.vm.system.secure_boot:
            badges.append((_("Secure Boot"), text_pill(_("Secure Boot"), "pill-neutral")))
        if self.vm.system.tpm:
            badges.append((_("vTPM"), text_pill(_("vTPM"), "pill-experimental")))
        if self.vm.os_hint.startswith("windows"):
            badges.append((_("Experimental"), text_pill(_("Experimental"), "pill-experimental")))
        if self._agent_online:
            agent = text_pill(_("Agent"), "pill-neutral")
            agent.set_tooltip_text(_("QEMU guest agent is connected"))
            badges.append((_("Guest agent"), agent))

        # Keep the hero to one line: at most 5 pills plus an overflow pill whose
        # tooltip lists the rest.
        for _name, widget in badges[:5]:
            self._hero_badges.append(widget)
        hidden = badges[5:]
        if hidden:
            overflow = text_pill(f"+{len(hidden)}", "pill-neutral")
            overflow.set_tooltip_text(" · ".join(name for name, _widget in hidden))
            self._hero_badges.append(overflow)

    def _clear(self, box: Gtk.Widget) -> None:
        while (child := box.get_first_child()) is not None:
            box.remove(child)

    def _action(
        self,
        text: str | None,
        icon_name: str | None,
        css: str,
        action: str,
        tooltip: str | None = None,
    ) -> Gtk.Button:
        btn = button(text, icon_name, css, tooltip=tooltip)
        btn.connect("clicked", lambda *_: self.window.activate_action(f"win.{action}", None))
        return btn

    def _overflow_menu(self) -> Gtk.MenuButton:
        menu = build_vm_menu(self.state, "win", include_primary=False)
        btn = Gtk.MenuButton()
        btn.set_icon_name("view-more-symbolic")
        btn.add_css_class("action-menu")
        btn.set_tooltip_text(_("More actions"))
        btn.set_menu_model(menu)
        return btn

    def _rebuild_actions(self) -> None:
        if self.vm is None:
            return
        self._clear(self._actions)
        state = self.state
        if state == VmState.RUNNING:
            self._actions.append(
                self._action(
                    _("Open Console"), "utilities-terminal-symbolic", "primary-button", "console"
                )
            )
            self._actions.append(
                self._action(_("Pause"), "media-playback-pause-symbolic", "action-button", "pause")
            )
            self._actions.append(
                self._action(
                    _("Hibernate"),
                    "drive-harddisk-symbolic",
                    "action-button",
                    "hibernate",
                    tooltip=_("Save the VM's memory to disk and stop it"),
                )
            )
            self._actions.append(
                self._action(
                    _("Stop"),
                    "media-playback-stop-symbolic",
                    "action-button",
                    "stop",
                    tooltip=_("Shut down the guest (graceful)"),
                )
            )
            self._actions.append(self._overflow_menu())
        elif state == VmState.PAUSED:
            self._actions.append(
                self._action(
                    _("Resume"), "media-playback-start-symbolic", "primary-button", "resume"
                )
            )
            self._actions.append(
                self._action(
                    _("Open Console"), "utilities-terminal-symbolic", "action-button", "console"
                )
            )
            self._actions.append(
                self._action(
                    _("Hibernate"),
                    "drive-harddisk-symbolic",
                    "action-button",
                    "hibernate",
                    tooltip=_("Save the VM's memory to disk and stop it"),
                )
            )
            self._actions.append(
                self._action(_("Stop"), "media-playback-stop-symbolic", "action-button", "stop")
            )
            self._actions.append(self._overflow_menu())
        elif state == VmState.HIBERNATED:
            self._actions.append(
                self._action(
                    _("Resume from Disk"),
                    "media-playback-start-symbolic",
                    "primary-button",
                    "restore-hibernate",
                    tooltip=_("Load the saved memory state and continue"),
                )
            )
            self._actions.append(
                self._action(
                    _("Discard Saved State"),
                    "user-trash-symbolic",
                    "action-button",
                    "discard-hibernate",
                    tooltip=_("Delete the saved state; the VM boots normally afterwards"),
                )
            )
            self._actions.append(self._overflow_menu())
        elif state in (VmState.STARTING, VmState.STOPPING):
            btn = Gtk.Button()
            btn.add_css_class("action-button")
            btn.set_valign(Gtk.Align.CENTER)
            inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
            spinner = Gtk.Spinner(spinning=True)
            inner.append(spinner)
            inner.append(
                Gtk.Label(label=_("Starting…") if state == VmState.STARTING else _("Stopping…"))
            )
            btn.set_child(inner)
            btn.set_sensitive(False)
            self._actions.append(btn)
            self._actions.append(
                self._action(
                    _("Force Stop"),
                    "process-stop-symbolic",
                    "action-button",
                    "force-stop",
                    tooltip=_("Terminate QEMU immediately"),
                )
            )
        else:
            self._actions.append(
                self._action(_("Run"), "media-playback-start-symbolic", "primary-button", "start")
            )
            self._actions.append(
                self._action(_("Show in Files"), "folder-symbolic", "action-button", "show-files")
            )
            self._actions.append(self._overflow_menu())

    def _sync_hero_color_tag(self, color_tag: str) -> None:
        for cls in list(self._hero_color_dot.get_css_classes()):
            if cls.startswith("tag-color-"):
                self._hero_color_dot.remove_css_class(cls)
        if color_tag:
            self._hero_color_dot.add_css_class(f"tag-color-{color_tag}")
            self._hero_color_dot.set_tooltip_text(_("Tag: {}").format(color_tag.capitalize()))
            self._hero_color_dot.set_visible(True)
        else:
            self._hero_color_dot.set_visible(False)
