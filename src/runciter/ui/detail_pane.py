"""Detail pane: hero, action cluster, live stat cards, snapshots and logs."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Pango", "1.0")

from gi.repository import Adw, Gdk, GLib, Gtk, Pango  # noqa: E402

from runciter.core import network, os_detect, qemu_args, storage, unattend  # noqa: E402
from runciter.core.events import StatsTick, VmState  # noqa: E402
from runciter.core.models import ValidationError, VmConfig  # noqa: E402
from runciter.i18n import _, ngettext  # noqa: E402
from runciter.ui.theme import current_palette  # noqa: E402
from runciter.ui.widgets import (  # noqa: E402
    StatCard,
    button,
    guest_tile,
    icon,
    icon_button,
    label,
    state_pill,
    text_pill,
)
from runciter.ui.widgets.vm_menu import build_vm_menu  # noqa: E402

if TYPE_CHECKING:
    from runciter.ui.main_window import MainWindow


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


class VmDetail(Gtk.Box):
    """Everything right of the sidebar for the selected VM."""

    def __init__(self, window: MainWindow) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        self.window = window
        self.vm: VmConfig | None = None
        self.state = VmState.STOPPED
        self.state_detail = ""
        self._log_lines: deque[str] = deque(maxlen=_MAX_LOG_LINES)
        self._log_placeholder: Gtk.Label | None = None
        self._log_widgets = 0
        self._guest_ip: str | None = None
        self._agent_online: bool | None = None
        self._guest_ip_gen = 0
        self._started_at: dict[str, float] = {}
        self._last_cpu: str | None = None
        self._last_mem: str | None = None
        self._uptime_source = 0
        self._disk_stat_gen = 0
        self._snapshots_gen = 0
        self._runtime_hostfwd_cache: tuple[str, VmState, list[dict[str, object]] | None] | None = (
            None
        )
        self.set_margin_start(26)
        self.set_margin_end(26)
        self.set_margin_top(14)
        self.set_margin_bottom(28)
        self.set_valign(Gtk.Align.START)

        # hero
        self._hero = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        self._hero_tile_slot = Gtk.Box()
        self._hero_tile_slot.set_halign(Gtk.Align.START)
        self._hero_tile_slot.set_valign(Gtk.Align.CENTER)
        self._hero_tile_slot.set_hexpand(False)
        self._hero.append(self._hero_tile_slot)

        hero_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        hero_col.set_hexpand(True)
        hero_col.set_valign(Gtk.Align.CENTER)
        title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title_row.set_valign(Gtk.Align.CENTER)
        self._hero_title = label("", "hero-title")
        self._hero_color_dot = Gtk.Box()
        self._hero_color_dot.add_css_class("color-tag-dot-lg")
        self._hero_color_dot.set_valign(Gtk.Align.CENTER)
        self._hero_color_dot.set_visible(False)
        title_row.append(self._hero_title)
        title_row.append(self._hero_color_dot)
        self._hero_badges = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
        self._hero_os = label("", "hero-sub")
        hero_col.append(title_row)
        hero_col.append(self._hero_badges)
        hero_col.append(self._hero_os)
        self._hero.append(hero_col)

        self._hero_preview_slot = Gtk.Box()
        self._hero_preview_slot.set_halign(Gtk.Align.END)
        self._hero_preview_slot.set_valign(Gtk.Align.CENTER)
        self._hero_preview_slot.set_hexpand(False)
        self._hero.append(self._hero_preview_slot)
        self.append(self._hero)

        # actions
        self._actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.append(self._actions)

        # optional unattended-install cleanup banner
        self._unattend_banner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self._unattend_banner.add_css_class("hint-row")
        self._unattend_banner.set_visible(False)
        self._unattend_banner.append(icon("media-optical-symbolic", 14))
        banner_lbl = label(
            _("Unattended install media is attached. Remove it once Windows setup finishes.")
        )
        banner_lbl.set_hexpand(True)
        banner_lbl.set_wrap(True)
        self._unattend_banner.append(banner_lbl)
        remove_unattend_btn = button(_("Remove"), None, "small-button")
        remove_unattend_btn.connect("clicked", lambda *_: self._remove_unattend_media())
        self._unattend_banner.append(remove_unattend_btn)
        self.append(self._unattend_banner)

        # stats
        palette = current_palette()
        stats_grid = Gtk.Grid()
        stats_grid.set_column_homogeneous(True)
        stats_grid.set_column_spacing(14)
        stats_grid.set_row_spacing(14)
        self.cpu_card = StatCard("CPU", palette["accent"])
        self.mem_card = StatCard(_("Memory"), palette["info"])
        self.disk_card = StatCard(_("Storage"), palette["accent"], spark=False, meter=True)
        self.net_card = StatCard(_("Network"), palette["teal"])
        self._copy_ssh_btn = icon_button("edit-copy-symbolic", tooltip=_("Copy SSH command"))
        self._copy_ssh_btn.set_visible(False)
        self._copy_ssh_btn.connect("clicked", lambda *_: self._copy_ssh_command())
        self.net_card.set_header_action(self._copy_ssh_btn)
        stats_grid.attach(self.cpu_card, 0, 0, 1, 1)
        stats_grid.attach(self.mem_card, 1, 0, 1, 1)
        stats_grid.attach(self.disk_card, 0, 1, 1, 1)
        stats_grid.attach(self.net_card, 1, 1, 1, 1)
        self._stats_grid = stats_grid
        self._stats_idle: bool | None = None

        # Shown instead of the live cards while the VM is offline.
        self._idle_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        self._idle_card.add_css_class("card")
        self._idle_card.add_css_class("idle-card")
        self._idle_title = label("", "card-title")
        self._idle_summary = label("", "idle-summary")
        self._idle_summary.set_ellipsize(Pango.EllipsizeMode.END)
        self._idle_hint = label("", "row-meta")
        self._idle_hint.set_wrap(True)
        self._idle_card.append(self._idle_title)
        self._idle_card.append(self._idle_summary)
        self._idle_card.append(self._idle_hint)
        self.append(stats_grid)

        # balanced two-column cards: Snapshots + QEMU output
        bottom = Gtk.Grid()
        bottom.set_column_homogeneous(True)
        bottom.set_column_spacing(14)
        self._snapshots_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=9)
        self._snapshots_card.add_css_class("card")
        self._snapshots_card.set_hexpand(True)
        self._log_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self._log_card.add_css_class("card")
        self._log_card.set_hexpand(True)
        bottom.attach(self._snapshots_card, 0, 0, 1, 1)
        bottom.attach(self._log_card, 1, 0, 1, 1)
        self.append(bottom)

        # full-width hardware card
        self._hardware_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self._hardware_card.add_css_class("card")
        self.append(self._hardware_card)

        # full-width notes card
        self._notes_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self._notes_card.add_css_class("card")
        self._notes_editing = False
        self.append(self._notes_card)

        self.set_visible(False)

    # -- public API -------------------------------------------------------

    def apply_palette(self, palette: dict[str, str]) -> None:
        self.cpu_card.set_color(palette["accent"])
        self.mem_card.set_color(palette["info"])
        self.disk_card.set_color(palette["accent"])
        self.net_card.set_color(palette["teal"])

    def load(self, vm: VmConfig, state: VmState, detail: str = "") -> None:
        self.vm = vm
        self.state = state
        self.state_detail = detail
        self._runtime_hostfwd_cache = None
        self._last_cpu = None
        self._last_mem = None
        self._guest_ip = None
        self._agent_online = None
        self._guest_ip_gen += 1
        if state == VmState.RUNNING and vm.id not in self._started_at:
            self._started_at[vm.id] = time.monotonic()
        elif state in (VmState.STOPPED, VmState.ERROR, VmState.HIBERNATED):
            self._started_at.pop(vm.id, None)
        self._sync_uptime_timer()
        self._hero_title.set_text(vm.name)
        self._sync_hero_color_tag(vm.color_tag)
        self._hero_os.set_text(self._os_line(vm))
        self._clear(self._hero_tile_slot)
        self._hero_tile_slot.append(guest_tile(vm.name, vm.os_hint, 64))
        self._rebuild_preview()
        self._rebuild_badges()
        self._rebuild_actions()
        self._unattend_banner.set_visible(unattend.has_unattend_iso(vm))
        self._rebuild_stats()
        self._rebuild_hardware()
        self._notes_editing = False
        self._rebuild_notes()
        self._rebuild_logs()
        self._rebuild_snapshots()
        self.set_visible(True)
        if state == VmState.RUNNING:
            self._fetch_guest_ip()

    def refresh_preview(self) -> None:
        if self.vm is not None:
            self._rebuild_preview()

    def update_state(self, state: VmState, detail: str = "") -> None:
        if self.vm is None:
            return
        self.state = state
        self.state_detail = detail
        self._runtime_hostfwd_cache = None
        if state != VmState.RUNNING:
            self._guest_ip = None
            self._agent_online = None
            self._guest_ip_gen += 1
        if state == VmState.RUNNING and self.vm.id not in self._started_at:
            self._started_at[self.vm.id] = time.monotonic()
        elif state in (VmState.STOPPED, VmState.ERROR, VmState.HIBERNATED):
            self._started_at.pop(self.vm.id, None)
        self._sync_uptime_timer()
        self._rebuild_badges()
        self._rebuild_actions()
        self._update_stats_labels()
        self._rebuild_snapshots()
        if state == VmState.RUNNING:
            self._fetch_guest_ip()
        if state in (VmState.STOPPED, VmState.HIBERNATED):
            self._rebuild_logs()
            self._rebuild_preview()

    def cleanup(self) -> None:
        """Stop background timers before the window closes."""
        if self._uptime_source:
            GLib.source_remove(self._uptime_source)
            self._uptime_source = 0

    def _sync_uptime_timer(self) -> None:
        if self._uptime_source:
            GLib.source_remove(self._uptime_source)
            self._uptime_source = 0
        if self.vm is not None and self.state == VmState.RUNNING:
            self._uptime_source = GLib.timeout_add_seconds(15, self._on_uptime_tick)

    def _on_uptime_tick(self) -> bool:
        if self.vm is None or self.state != VmState.RUNNING:
            self._uptime_source = 0
            return GLib.SOURCE_REMOVE
        if self.get_mapped():
            self._rebuild_badges()
            self._fetch_guest_ip()
        return GLib.SOURCE_CONTINUE

    def update_stats(self, tick: StatsTick) -> None:
        if self.vm is None or self.state not in (VmState.RUNNING, VmState.PAUSED):
            return
        self.cpu_card.push(max(0.0, min(100.0, tick.cpu_percent)))
        self._last_cpu = f"{tick.cpu_percent:.0f}%"
        self.cpu_card.update(self._last_cpu, f"{self.vm.cpu.count} vCPU · live", active=True)
        self.mem_card.push(tick.rss_mb)
        pct = round(tick.rss_mb / self.vm.memory.mb * 100) if self.vm.memory.mb else 0
        self._last_mem = (
            f"{storage.format_bytes(tick.rss_mb * 1024 * 1024)} / "
            f"{storage.format_bytes(self.vm.memory.mb * 1024 * 1024)}"
        )
        self.mem_card.update(self._last_mem, f"{pct}% used", active=True)

    def append_log(self, line: str) -> None:
        """Append a live QEMU log line to the output card."""
        if self.vm is None or not hasattr(self, "_log_lines_box"):
            return
        text = line.rstrip()
        if not text:
            return
        if self._log_placeholder is not None:
            self._log_lines_box.remove(self._log_placeholder)
            self._log_placeholder = None
        self._log_lines.append(text)  # maxlen drops the oldest line
        self._log_lines_box.append(self._make_log_label(text))
        self._log_widgets += 1
        while self._log_widgets > len(self._log_lines):
            first = self._log_lines_box.get_first_child()
            if first is None:
                break
            self._log_lines_box.remove(first)
            self._log_widgets -= 1

    # -- helpers ----------------------------------------------------------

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

    def _rebuild_stats(self) -> None:
        for card in (self.cpu_card, self.mem_card, self.net_card):
            card.reset()
        self.disk_card.reset()
        self._update_stats_labels()

    def _sync_stats_layout(self) -> None:
        """Swap the live cards for one summary card while the VM is offline."""
        idle = self.state not in (VmState.RUNNING, VmState.PAUSED)
        if idle == self._stats_idle:
            return
        self._stats_idle = idle
        for widget in (
            self.cpu_card,
            self.mem_card,
            self.disk_card,
            self.net_card,
            self._idle_card,
        ):
            if widget.get_parent() is self._stats_grid:
                self._stats_grid.remove(widget)
        if idle:
            self._stats_grid.attach(self._idle_card, 0, 0, 2, 1)
            self._stats_grid.attach(self.disk_card, 0, 1, 2, 1)
        else:
            self._stats_grid.attach(self.cpu_card, 0, 0, 1, 1)
            self._stats_grid.attach(self.mem_card, 1, 0, 1, 1)
            self._stats_grid.attach(self.disk_card, 0, 1, 1, 1)
            self._stats_grid.attach(self.net_card, 1, 1, 1, 1)

    def _update_idle_card(self) -> None:
        if self.vm is None:
            return
        if self.state == VmState.ERROR:
            title = _("Could not start")
        elif self.state == VmState.HIBERNATED:
            title = _("Hibernated")
        elif self.state == VmState.STARTING:
            title = _("Starting…")
        elif self.state == VmState.STOPPING:
            title = _("Stopping…")
        else:
            title = _("Not running")
        firmware = "UEFI" if self.vm.system.firmware == "uefi" else "BIOS"
        summary = " · ".join(
            (
                f"{self.vm.cpu.count} vCPU",
                f"{storage.format_bytes(self.vm.memory.mb * 1024 * 1024)} RAM",
                firmware,
                self._net_label(),
            )
        )
        if self.state == VmState.ERROR:
            detail = self.state_detail.strip().splitlines()
            hint = detail[0] if detail else _("QEMU exited before the VM could start.")
        elif self.state == VmState.HIBERNATED:
            hint = _("Memory state saved to disk. Resume to continue where it left off.")
        elif self.state == VmState.STARTING:
            hint = _("Waiting for QEMU to boot…")
        elif self.state == VmState.STOPPING:
            hint = _("Waiting for QEMU to exit…")
        else:
            hint = _("Run the VM to see live CPU, memory and network stats.")
        self._idle_title.set_text(title)
        self._idle_summary.set_text(summary)
        self._idle_summary.set_tooltip_text(summary)
        self._idle_hint.set_text(hint)
        if self.state == VmState.ERROR:
            self._idle_hint.add_css_class("vm-sub-error")
        else:
            self._idle_hint.remove_css_class("vm-sub-error")

    def _update_stats_labels(self) -> None:
        if self.vm is None:
            return
        self._sync_stats_layout()
        if self.state not in (VmState.RUNNING, VmState.PAUSED):
            self._update_idle_card()
        if self.state == VmState.RUNNING:
            self.cpu_card.update("…", f"{self.vm.cpu.count} vCPU", active=True)
            self.mem_card.update("…", _("measuring"), active=True)
            self.net_card.update(self._net_label(), self._net_sub(), active=True)
        elif self.state == VmState.PAUSED:
            # Freeze the last measurements instead of blanking them: a paused
            # VM produces no new samples, but the last ones are still true.
            self.cpu_card.update(self._last_cpu or "0%", _("paused"), active=False)
            self.mem_card.update(
                self._last_mem or storage.format_bytes(self.vm.memory.mb * 1024 * 1024),
                _("paused"),
                active=False,
            )
            self.net_card.update(self._net_label(), _("paused"), active=False)
        # Offline states are rendered by the summary card; the live cards are
        # not in the layout, so they are left untouched.
        self._update_ssh_button()
        self._update_disk_card()

    def _update_disk_card(self) -> None:
        if self.vm is None:
            return
        disk_cfg = self.vm.disks[0] if self.vm.disks else None
        disk = self.window.store.resolve_path(self.vm, disk_cfg.path) if disk_cfg else None
        if disk is None or disk_cfg is None:
            self.disk_card.update("—", "no disk configured", active=False)
            self.disk_card.set_tooltip_text(None)
            self.disk_card.push_fraction(0.0)
            return
        self.disk_card.set_tooltip_text(str(disk))
        self._disk_stat_gen += 1
        gen = self._disk_stat_gen
        vm_id = self.vm.id
        disk_fmt = disk_cfg.format

        def measure() -> tuple[int, int | None]:
            try:
                size = disk.stat().st_size
            except OSError:
                return -1, None
            virtual = storage.qcow2_virtual_size(disk) if disk_fmt == "qcow2" else size
            return size, virtual

        def done(result: tuple[int, int | None]) -> None:
            if self.vm is None or self.vm.id != vm_id or self._disk_stat_gen != gen:
                return
            size, virtual = result
            if size < 0:
                self.disk_card.update("—", "disk missing (unmounted?)", active=False)
                self.disk_card.push_fraction(0.0)
                return
            if virtual and virtual > 0:
                fraction = min(1.0, size / virtual)
                self.disk_card.update(
                    f"{storage.format_bytes(size)} / {storage.format_bytes(virtual)}",
                    f"{disk.name} · on disk",
                    active=True,
                )
                self.disk_card.push_fraction(fraction)
            else:
                self.disk_card.update(
                    storage.format_bytes(size), f"{disk.name} · on disk", active=True
                )
                self.disk_card.push_fraction(0.0)

        def failed(_exc: BaseException) -> None:
            if self.vm is None or self.vm.id != vm_id or self._disk_stat_gen != gen:
                return
            self.disk_card.update("—", "disk missing (unmounted?)", active=False)
            self.disk_card.push_fraction(0.0)

        self.window.bridge.submit(asyncio.to_thread(measure), on_done=done, on_error=failed)

    def _runtime_hostfwds(self) -> list[dict[str, object]] | None:
        if self.vm is None or self.state not in (VmState.RUNNING, VmState.PAUSED):
            return None
        cache = self._runtime_hostfwd_cache
        if cache is not None and cache[0] == self.vm.id and cache[1] == self.state:
            return cache[2]
        runtime_state = self.window.store.read_state(self.vm.id)
        raw = runtime_state.get("hostfwd")
        result = raw if isinstance(raw, list) else None
        self._runtime_hostfwd_cache = (self.vm.id, self.state, result)
        return result

    def _net_label(self) -> str:
        if self.vm is None:
            return "None"
        if not self.vm.nics:
            return "None"
        nic = self.vm.nics[0]
        if nic.mode == "none":
            return "None"
        if nic.mode == "bridge":
            bridge = _("Bridge")
            return f"{bridge} · {nic.bridge}" if nic.bridge else bridge
        forward = ""
        runtime_fwds = self._runtime_hostfwds()
        if runtime_fwds:
            first = runtime_fwds[0]
            if isinstance(first, dict) and "host_port" in first and "guest_port" in first:
                forward = f" · {first['host_port']}→{first['guest_port']}"
        if not forward and nic.hostfwd:
            rule = nic.hostfwd[0]
            forward = f" · {rule.host_port}→{rule.guest_port}"
        return f"User{forward}"

    def _net_sub(self) -> str:
        if self.vm is not None and self.vm.nics and self.vm.nics[0].mode == "bridge":
            return _("bridged network")
        if self._guest_ip:
            return f"slirp · guest {self._guest_ip}"
        return "slirp · 10.0.2.0/24"

    def _fetch_guest_ip(self) -> None:
        """Probe the guest agent in the background for its status and IP."""
        if self.vm is None or self.state != VmState.RUNNING:
            return
        manager = self.window.bridge.manager
        if manager is None:
            return
        vm_id = self.vm.id
        self._guest_ip_gen += 1
        gen = self._guest_ip_gen

        self.window.bridge.submit(
            manager.guest_info(vm_id),
            on_done=lambda result: self._on_guest_info(gen, vm_id, *result),
            on_error=lambda _exc: self._on_guest_info(gen, vm_id, False, None),
        )

    def _on_guest_info(self, gen: int, vm_id: str, online: bool, ip: str | None) -> None:
        if gen != self._guest_ip_gen or self.vm is None or self.vm.id != vm_id:
            return
        changed = (online, ip) != (self._agent_online, self._guest_ip)
        self._agent_online = online
        self._guest_ip = ip
        if not changed or self.state != VmState.RUNNING:
            return
        self._rebuild_badges()
        self._update_ssh_button()
        self.net_card.update(self._net_label(), self._net_sub(), active=True)

    def _current_ssh_command(self) -> str | None:
        if self.vm is None:
            return None
        return network.ssh_command(self.vm, self._runtime_hostfwds(), self._guest_ip)

    def _update_ssh_button(self) -> None:
        cmd = self._current_ssh_command()
        if cmd is None:
            self._copy_ssh_btn.set_visible(False)
            return
        self._copy_ssh_btn.set_tooltip_text(_("Copy SSH command ({})").format(cmd))
        self._copy_ssh_btn.set_visible(True)

    def _copy_ssh_command(self) -> None:
        cmd = self._current_ssh_command()
        if not cmd:
            return
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set(cmd)
            self.window._toast(_("Copied: {}").format(cmd))

    def _rebuild_hardware(self) -> None:
        if self.vm is None:
            return
        self._clear(self._hardware_card)
        self._hardware_card.append(label(_("Hardware"), "card-title"))
        grid = Gtk.Grid()
        grid.set_column_homogeneous(True)
        grid.set_column_spacing(8)
        grid.set_row_spacing(8)
        use_gl = qemu_args.effective_gl(self.vm, self.window.gl_supported)
        if self.vm.system.arch == "aarch64":
            display_device = "virtio-gpu-gl-pci" if use_gl else "virtio-gpu-pci"
        else:
            display_device = "virtio-vga-gl" if use_gl else "virtio-vga"
        chips = [
            (
                f"{self.vm.cpu.count} vCPU",
                "virtio",
                "system",
                _("Open CPU and memory settings"),
            ),
            (
                f"{storage.format_bytes(self.vm.memory.mb * 1024 * 1024)} RAM",
                "balloon" if self.vm.extras.balloon else "static",
                "system",
                _("Open CPU and memory settings"),
            ),
            (
                self.vm.disks[0].path.split("/")[-1] if self.vm.disks else _("no disk"),
                "boot",
                "drives",
                _("Open drive settings"),
            ),
            (
                display_device,
                "3D GL" if use_gl else "2D",
                "display",
                _("Open display settings"),
            ),
            (
                self.vm.system.firmware.upper(),
                "firmware",
                "system",
                _("Open firmware settings"),
            ),
            (
                self.vm.nics[0].mode if self.vm.nics else "none",
                "network",
                "network",
                _("Open network settings"),
            ),
        ]
        enabled_shares = [s for s in self.vm.shares if s.enabled]
        if enabled_shares:
            count = len(enabled_shares)
            shares_label = ngettext("{} folder", "{} folders", count).format(count)
            chips.append(
                (shares_label, "virtiofs", "sharing", _("Open shared folder settings"))
            )
        for index, (key, value, target, tooltip) in enumerate(chips):
            chip = self._hardware_chip(key, value, target, tooltip)
            grid.attach(chip, index % 3, index // 3, 1, 1)
        self._hardware_card.append(grid)

    def _hardware_chip(self, key: str, value: str, target: str, tooltip: str) -> Gtk.Button:
        """A hardware summary chip that opens the matching settings page."""
        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        key_label = label(key, "chip-value")
        key_label.set_hexpand(True)
        key_label.set_halign(Gtk.Align.CENTER)
        value_label = label(value)
        value_label.set_halign(Gtk.Align.CENTER)
        content.append(key_label)
        content.append(value_label)
        chip = Gtk.Button()
        chip.add_css_class("chip")
        chip.add_css_class("chip-button")
        chip.set_hexpand(True)
        chip.set_tooltip_text(tooltip)
        chip.set_child(content)
        chip.connect(
            "clicked",
            lambda _b: self.window.activate_action("win.edit-page", GLib.Variant("s", target)),
        )
        return chip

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

    def _rebuild_notes(self) -> None:
        if self.vm is None:
            return
        self._clear(self._notes_card)
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        head.append(label(_("Notes"), "card-title"))
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        head.append(spacer)

        if self._notes_editing:
            cancel_btn = button(_("Cancel"), None, "small-button")
            cancel_btn.connect("clicked", lambda *_: self._set_notes_editing(False))
            save_btn = button(_("Save"), None, "small-button")
            head.append(cancel_btn)
            head.append(save_btn)
            self._notes_card.append(head)

            text_view = Gtk.TextView()
            text_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
            text_view.get_buffer().set_text(self.vm.notes)
            scroller = Gtk.ScrolledWindow()
            scroller.add_css_class("notes-editor")
            scroller.set_min_content_height(72)
            scroller.set_max_content_height(180)
            scroller.set_propagate_natural_height(True)
            scroller.set_child(text_view)
            self._notes_card.append(scroller)

            def on_save(*_args) -> None:
                if self.vm is None:
                    return
                buf = text_view.get_buffer()
                text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False).strip()
                previous = self.vm.notes
                self.vm.notes = text
                try:
                    self.window.store.save(self.vm)
                except (OSError, ValidationError) as exc:
                    self.vm.notes = previous
                    self.window._error_toast(_("Could not save notes: {}").format(exc), exc)
                    return
                self._notes_editing = False
                self._rebuild_notes()
                self.window._toast(_("Notes saved"))

            save_btn.connect("clicked", on_save)
            text_view.grab_focus()
        else:
            edit_btn = icon_button(
                "document-edit-symbolic",
                tooltip=_("Edit notes") if self.vm.notes.strip() else _("Add notes"),
            )
            edit_btn.connect("clicked", lambda *_: self._set_notes_editing(True))
            head.append(edit_btn)
            self._notes_card.append(head)

            notes_text = self.vm.notes.strip()
            if notes_text:
                body = label(notes_text, "notes-body")
                body.set_wrap(True)
                body.set_selectable(True)
                self._notes_card.append(body)
            else:
                empty = label(
                    _("No notes yet. Click edit to jot down credentials or setup details."),
                    "row-meta",
                )
                empty.set_wrap(True)
                self._notes_card.append(empty)

    def _set_notes_editing(self, editing: bool) -> None:
        self._notes_editing = editing
        if self.vm is not None:
            self._rebuild_notes()

    def _rebuild_logs(self) -> None:
        if self.vm is None:
            return
        self._clear(self._log_card)
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        head.append(label(_("QEMU output"), "card-title"))
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        head.append(spacer)
        copy_button = icon_button("edit-copy-symbolic", tooltip=_("Copy recent output"))
        copy_button.connect("clicked", lambda *_: self._copy_logs())
        head.append(copy_button)
        open_button = icon_button("folder-open-symbolic", tooltip=_("Open log folder"))
        open_button.connect("clicked", lambda *_: self.window.show_in_files())
        head.append(open_button)
        self._log_card.append(head)

        self._log_lines_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        self._log_lines_box.set_vexpand(True)
        self._log_card.append(self._log_lines_box)

        log_path = self.window.store.vm_dir(self.vm.id) / "logs" / "qemu.log"
        lines: list[str] = []
        try:
            with open(log_path, "rb") as handle:
                handle.seek(0, 2)
                size = handle.tell()
                handle.seek(max(0, size - 8192))
                lines = handle.read().decode("utf-8", "replace").splitlines()[-_MAX_LOG_LINES:]
        except OSError:
            lines = []
        self._log_lines = deque(lines, maxlen=_MAX_LOG_LINES)
        self._render_log_lines()

    def _make_log_label(self, line: str) -> Gtk.Label:
        lbl = label(line, "log-line")
        lbl.set_ellipsize(Pango.EllipsizeMode.END)
        lbl.set_hexpand(True)
        lbl.set_tooltip_text(line)
        return lbl

    def _render_log_lines(self) -> None:
        self._clear(self._log_lines_box)
        self._log_placeholder = None
        lines = list(self._log_lines)
        self._log_widgets = len(lines)
        if not lines:
            empty = label(_("No output yet. Run the VM to see QEMU's log here."), "log-line")
            empty.set_wrap(True)
            self._log_lines_box.append(empty)
            self._log_placeholder = empty
            return
        for line in lines:
            self._log_lines_box.append(self._make_log_label(line))

    def _copy_logs(self) -> None:
        if not self._log_lines:
            self.window._toast(_("No QEMU output to copy"))
            return
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set("\n".join(self._log_lines))
            self.window._toast(_("Copied QEMU output"))

    def _rebuild_snapshots(self) -> None:
        if self.vm is None:
            return
        self._clear(self._snapshots_card)
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        head.append(label(_("Snapshots"), "card-title"))
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        head.append(spacer)
        new_button = button(_("New Snapshot"), "list-add-symbolic", "small-button")
        new_button.set_sensitive(self.state == VmState.STOPPED)
        new_button.connect("clicked", lambda *_: self.window.activate_action("win.snapshot", None))
        head.append(new_button)
        self._snapshots_card.append(head)

        if self.state != VmState.STOPPED:
            hint = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
            hint.add_css_class("hint-row")
            hint.append(icon("dialog-information-symbolic", 13))
            hint_label = label(
                _("Restore or discard the saved state to manage snapshots.")
                if self.state == VmState.HIBERNATED
                else _("Shut down the VM to create or restore snapshots.")
            )
            hint_label.set_hexpand(True)
            hint.append(hint_label)
            self._snapshots_card.append(hint)

        self._snapshots_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self._snapshots_card.append(self._snapshots_list)
        empty = label(_("Loading…"), "row-meta")
        self._snapshots_list.append(empty)
        if not self.vm.disks:
            empty.set_text(_("No snapshots yet"))
            return
        disk = self.window.store.resolve_path(self.vm, self.vm.disks[0].path)
        vm_id = self.vm.id
        if not disk.is_file():
            empty.set_text(_("Disk image not available (unmounted?)"))
            return
        self._snapshots_gen += 1
        gen = self._snapshots_gen

        def done(snapshots: list[storage.SnapshotInfo]) -> None:
            if self.vm is None or self.vm.id != vm_id or self._snapshots_gen != gen:
                return
            self._render_snapshots(snapshots)

        def failed(_exc: BaseException) -> None:
            if self.vm is None or self.vm.id != vm_id or self._snapshots_gen != gen:
                return
            self._render_snapshots([])

        self.window.bridge.submit(storage.list_snapshots(disk), on_done=done, on_error=failed)

    def _render_snapshots(self, snapshots: list[storage.SnapshotInfo]) -> None:
        self._clear(self._snapshots_list)
        if not snapshots:
            self._snapshots_list.append(label(_("No snapshots yet"), "row-meta"))
            return
        stopped = self.state == VmState.STOPPED
        for snap in snapshots:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            row.add_css_class("snapshot-row")
            badge = Gtk.Box()
            badge.add_css_class("icon-badge")
            badge.set_valign(Gtk.Align.CENTER)
            badge.set_size_request(30, 30)
            badge.append(icon("camera-photo-symbolic", 14))
            row.append(badge)
            text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            text.set_hexpand(True)
            text.set_valign(Gtk.Align.CENTER)
            text.append(label(snap.tag, "snapshot-name"))
            text.append(label(snap.date or _("snapshot"), "row-meta"))
            row.append(text)

            restore_btn = icon_button(
                "edit-undo-symbolic", tooltip=_("Restore “{}”").format(snap.tag)
            )
            restore_btn.set_valign(Gtk.Align.CENTER)
            restore_btn.set_sensitive(stopped)
            restore_btn.connect("clicked", lambda _b, tag=snap.tag: self._confirm_restore(tag))
            row.append(restore_btn)

            delete_btn = icon_button(
                "user-trash-symbolic", "destructive-icon", tooltip=_("Delete “{}”").format(snap.tag)
            )
            delete_btn.set_valign(Gtk.Align.CENTER)
            delete_btn.set_sensitive(stopped)
            delete_btn.connect("clicked", lambda _b, tag=snap.tag: self._confirm_delete(tag))
            row.append(delete_btn)
            self._snapshots_list.append(row)

    def _confirm_restore(self, tag: str) -> None:
        if self.vm is None or not self.vm.disks:
            return
        vm = self.vm
        disk = self.window.store.resolve_path(vm, vm.disks[0].path)
        dialog = Adw.AlertDialog(
            heading=_("Restore snapshot “{}”?").format(tag),
            body=(
                _(
                    "The VM disk will revert to this snapshot. "
                    "Unsaved changes since then will be lost."
                )
            ),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("restore", _("Restore"))
        dialog.set_response_appearance("restore", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("cancel")

        def on_response(_d: Adw.AlertDialog, response: str) -> None:
            if response != "restore":
                return
            if self.window.states.get(vm.id, VmState.STOPPED) != VmState.STOPPED:
                self.window._toast(_("Shut down the VM to restore snapshots"))
                return
            self.window.bridge.submit(
                storage.restore_snapshot(disk, tag),
                on_done=lambda _r: self._after_snapshot_op(vm.id, _("Restored “{}”").format(tag)),
                on_error=lambda exc: self.window._error_toast(
                    _("Restore failed: {}").format(exc), exc
                ),
            )

        dialog.connect("response", on_response)
        dialog.present(self.window)

    def _confirm_delete(self, tag: str) -> None:
        if self.vm is None or not self.vm.disks:
            return
        vm = self.vm
        disk = self.window.store.resolve_path(vm, vm.disks[0].path)
        dialog = Adw.AlertDialog(
            heading=_("Delete snapshot “{}”?").format(tag),
            body=_("This snapshot will be permanently removed from the disk image."),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("delete", _("Delete"))
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")

        def on_response(_d: Adw.AlertDialog, response: str) -> None:
            if response != "delete":
                return
            if self.window.states.get(vm.id, VmState.STOPPED) != VmState.STOPPED:
                self.window._toast(_("Shut down the VM to delete snapshots"))
                return
            self.window.bridge.submit(
                storage.delete_snapshot(disk, tag),
                on_done=lambda _r: self._after_snapshot_op(vm.id, _("Deleted “{}”").format(tag)),
                on_error=lambda exc: self.window._error_toast(
                    _("Delete failed: {}").format(exc), exc
                ),
            )

        dialog.connect("response", on_response)
        dialog.present(self.window)

    def _after_snapshot_op(self, vm_id: str, message: str) -> None:
        self.window._toast(message)
        if self.vm is not None and self.vm.id == vm_id:
            self._rebuild_snapshots()
            self._update_disk_card()

    def _remove_unattend_media(self) -> None:
        if self.vm is None:
            return
        if self.state == VmState.HIBERNATED:
            self.window._toast(_("Restore or discard the saved state first"))
            return
        vm = self.vm
        iso_path = unattend.unattend_iso_path(self.window.store.vm_dir(vm.id))
        manager = self.window.bridge.manager
        if manager is not None and self.state in (VmState.RUNNING, VmState.PAUSED):

            async def _eject_then_unlink() -> None:
                try:
                    await manager.eject_cdrom(vm.id, device_id=unattend.UNATTEND_DEVICE_ID)
                except RuntimeError:
                    pass
                await asyncio.to_thread(iso_path.unlink, missing_ok=True)

            unattend.detach_unattend_iso(vm)
            try:
                self.window.store.save(vm)
            except (OSError, ValidationError) as exc:
                self.window._error_toast(_("Could not save VM: {}").format(exc), exc)
                return
            self._unattend_banner.set_visible(False)
            self.window.bridge.submit(_eject_then_unlink(), on_error=lambda _exc: None)
            self.window._toast(_("Removed unattended install media"))
            return

        unattend.detach_unattend_iso(vm, delete_file=iso_path)
        try:
            self.window.store.save(vm)
        except (OSError, ValidationError) as exc:
            self.window._error_toast(_("Could not save VM: {}").format(exc), exc)
            return
        self._unattend_banner.set_visible(False)
        self.window._toast(_("Removed unattended install media"))
