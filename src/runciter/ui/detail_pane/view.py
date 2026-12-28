"""VM detail pane container: lifecycle, state updates, and stat/log feeds."""

from __future__ import annotations

import time
from collections import deque
from typing import TYPE_CHECKING

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Pango", "1.0")

from gi.repository import GLib, Gtk, Pango  # noqa: E402

from runciter.core import storage, unattend  # noqa: E402
from runciter.core.events import StatsTick, VmState  # noqa: E402
from runciter.core.models import VmConfig  # noqa: E402
from runciter.i18n import _  # noqa: E402
from runciter.ui.detail_pane.hero import _MAX_LOG_LINES, DetailHeroMixin  # noqa: E402
from runciter.ui.detail_pane.panels import DetailPanelsMixin  # noqa: E402
from runciter.ui.detail_pane.stats import DetailStatsMixin  # noqa: E402
from runciter.ui.theme import current_palette  # noqa: E402
from runciter.ui.widgets import (  # noqa: E402
    StatCard,
    button,
    guest_tile,
    icon,
    icon_button,
    label,
)

if TYPE_CHECKING:
    from runciter.ui.main_window import MainWindow


class VmDetail(DetailHeroMixin, DetailStatsMixin, DetailPanelsMixin, Gtk.Box):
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
