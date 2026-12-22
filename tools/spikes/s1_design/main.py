#!/usr/bin/env python3
"""Runciter — Spike S1: static GTK4/libadwaita design prototype.

Renders the main window (VM library + selected VM overview) with the Runciter
design tokens, Inter typography, light/dark palettes and mock data. No engine
or QEMU is involved.

Usage:
    python3 main.py                          # interactive prototype
    python3 main.py --scheme dark            # force dark palette
    python3 main.py --vm alpine --scheme light --screenshot out.png
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, field
from pathlib import Path
from string import Template

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")

from gi.repository import Adw, Gdk, GLib, Graphene, Gtk, Pango  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))

from tokens import PALETTES  # noqa: E402
from widgets import ConsolePreview, MeterBar, Sparkline  # noqa: E402

HERE = Path(__file__).resolve().parent


@dataclass
class Snapshot:
    name: str
    when: str
    size: str


@dataclass
class VM:
    id: str
    name: str
    os_label: str
    state: str  # running | paused | stopped
    tile: str
    vcpu: int
    ram_gb: float
    ram_used_gb: float
    disk_used_gb: float
    disk_total_gb: float
    disk_name: str
    firmware: str
    arch: str
    accel: str
    network: str
    network_sub: str
    cpu_points: list[float]
    mem_points: list[float]
    net_points: list[float]
    snapshots: list[Snapshot] = field(default_factory=list)
    logs: list[str] = field(default_factory=list)
    experimental: bool = False
    display_device: str = "virtio-vga-gl"

    @property
    def state_title(self) -> str:
        return {"running": "Running", "paused": "Paused", "stopped": "Stopped"}[self.state]


VMS: list[VM] = [
    VM(
        id="fedora",
        name="Fedora Workstation",
        os_label="Fedora 43 · Workstation",
        state="running",
        tile="fedora",
        vcpu=2,
        ram_gb=8,
        ram_used_gb=3.1,
        disk_used_gb=12.4,
        disk_total_gb=64,
        disk_name="disk0.qcow2",
        firmware="UEFI",
        arch="x86_64",
        accel="KVM",
        network="User · ssh 2222 → 22",
        network_sub="10.0.2.15 · 1.8 MB/s ↓",
        cpu_points=[18, 24, 21, 33, 29, 42, 38, 47, 36, 33, 31, 34],
        mem_points=[2.2, 2.3, 2.4, 2.4, 2.7, 2.9, 3.0, 3.1, 3.0, 3.1, 3.1, 3.1],
        net_points=[0.2, 0.4, 0.3, 0.9, 0.6, 1.1, 0.8, 1.6, 1.2, 1.8, 1.4, 1.8],
        snapshots=[
            Snapshot("Before kernel update", "2 days ago", "12.4 GB"),
            Snapshot("Clean install", "Dec 10", "8.1 GB"),
        ],
        logs=[
            "qemu-system-x86_64 11.1.3 · kvm · q35 · UEFI",
            "virtio-vga-gl · virglrenderer 1.3.0 (dma-buf)",
            "QMP connected · user net 10.0.2.0/24 · ssh 2222→22",
        ],
    ),
    VM(
        id="ubuntu",
        name="Ubuntu 24.04",
        os_label="Ubuntu 24.04 LTS · Noble Numbat",
        state="stopped",
        tile="ubuntu",
        vcpu=2,
        ram_gb=4,
        ram_used_gb=0,
        disk_used_gb=6.2,
        disk_total_gb=32,
        disk_name="disk0.qcow2",
        firmware="UEFI",
        arch="x86_64",
        accel="KVM",
        network="User · ssh 2222 → 22",
        network_sub="10.0.2.15 · idle",
        cpu_points=[0] * 12,
        mem_points=[0] * 12,
        net_points=[0] * 12,
        snapshots=[Snapshot("After first boot", "Dec 12", "6.2 GB")],
        logs=[
            "qemu-system-x86_64 11.1.3 · kvm · q35 · UEFI",
            "virtio-vga-gl · virglrenderer 1.3.0 (dma-buf)",
            "QEMU exited cleanly (code 0) · 4 minutes ago",
        ],
    ),
    VM(
        id="windows",
        name="Windows 11",
        os_label="Windows 11 · Secure Boot + vTPM",
        state="paused",
        tile="windows",
        vcpu=4,
        ram_gb=8,
        ram_used_gb=2.4,
        disk_used_gb=38.6,
        disk_total_gb=64,
        disk_name="disk0.qcow2",
        firmware="UEFI",
        arch="x86_64",
        accel="KVM",
        network="User · rdp 3389 → 3389",
        network_sub="10.0.2.15 · 0.4 MB/s ↓",
        cpu_points=[12, 18, 26, 22, 34, 41, 30, 24, 16, 12, 8, 4],
        mem_points=[1.6, 1.8, 2.0, 2.1, 2.2, 2.3, 2.4, 2.4, 2.4, 2.4, 2.4, 2.4],
        net_points=[0.1, 0.2, 0.3, 0.2, 0.4, 0.5, 0.4, 0.3, 0.2, 0.2, 0.2, 0.2],
        snapshots=[Snapshot("Before updates", "Yesterday", "38.6 GB")],
        logs=[
            "qemu-system-x86_64 11.1.3 · kvm · q35 · UEFI Secure Boot",
            "swtpm 0.10.1 · vTPM 2.0 · virtio-vga-gl",
            "QMP paused (system_pause) · pid 48112",
        ],
        experimental=True,
    ),
    VM(
        id="alpine",
        name="Alpine Test",
        os_label="Alpine Linux 3.25 · virt",
        state="stopped",
        tile="alpine",
        vcpu=1,
        ram_gb=1,
        ram_used_gb=0,
        disk_used_gb=0.6,
        disk_total_gb=8,
        disk_name="disk0.qcow2",
        firmware="BIOS",
        arch="x86_64",
        accel="KVM",
        network="User · ssh 2222 → 22",
        network_sub="10.0.2.15 · idle",
        cpu_points=[0] * 12,
        mem_points=[0] * 12,
        net_points=[0] * 12,
        snapshots=[],
        logs=[
            "qemu-system-x86_64 11.1.3 · kvm · q35 · BIOS",
            "virtio-vga-gl · alpine-virt-3.25.1-x86_64.iso",
            "QEMU exited cleanly (code 0) · yesterday",
        ],
    ),
]


# ---------------------------------------------------------------------------
# small widget helpers
# ---------------------------------------------------------------------------


def label(text: str, *classes: str, xalign: float = 0.0) -> Gtk.Label:
    lbl = Gtk.Label(label=text)
    lbl.set_xalign(xalign)
    lbl.set_halign(Gtk.Align.START if xalign == 0.0 else Gtk.Align.FILL)
    for name in classes:
        lbl.add_css_class(name)
    return lbl


def icon(name: str, size: int = 16, *classes: str) -> Gtk.Image:
    img = Gtk.Image.new_from_icon_name(name)
    img.set_pixel_size(size)
    for css in classes:
        img.add_css_class(css)
    return img


def make_button(
    text: str | None,
    icon_name: str | None = None,
    *classes: str,
    tooltip: str | None = None,
) -> Gtk.Button:
    btn = Gtk.Button()
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
    box.set_halign(Gtk.Align.CENTER)
    box.set_valign(Gtk.Align.CENTER)
    if icon_name is not None:
        box.append(icon(icon_name, 15))
    if text is not None:
        box.append(Gtk.Label(label=text))
    btn.set_child(box)
    for css in classes:
        btn.add_css_class(css)
    btn.set_valign(Gtk.Align.CENTER)
    if tooltip:
        btn.set_tooltip_text(tooltip)
    return btn


def make_icon_button(icon_name: str, *classes: str, tooltip: str | None = None) -> Gtk.Button:
    btn = Gtk.Button()
    btn.set_child(icon(icon_name, 16))
    btn.add_css_class("icon-button")
    for css in classes:
        btn.add_css_class(css)
    if tooltip:
        btn.set_tooltip_text(tooltip)
    return btn


def guest_tile(vm: VM, size: int = 36) -> Gtk.Box:
    box = Gtk.Box()
    box.add_css_class("tile")
    box.add_css_class(f"tile-{size}")
    box.add_css_class(f"tile-{vm.tile}")
    box.set_halign(Gtk.Align.CENTER)
    box.set_valign(Gtk.Align.CENTER)

    lbl = Gtk.Label(label=vm.name[0].upper())
    lbl.add_css_class(f"tile-label-{size}")
    lbl.set_halign(Gtk.Align.CENTER)
    lbl.set_valign(Gtk.Align.CENTER)
    lbl.set_hexpand(True)
    lbl.set_vexpand(True)
    box.append(lbl)
    return box


def status_dot(state: str, small: bool = False) -> Gtk.Box:
    dot = Gtk.Box()
    dot.add_css_class("dot")
    dot.add_css_class(f"dot-{state}")
    if small:
        dot.add_css_class("dot-small")
        dot.set_size_request(6, 6)
    else:
        dot.set_size_request(8, 8)
    dot.set_halign(Gtk.Align.CENTER)
    dot.set_valign(Gtk.Align.CENTER)
    return dot


def state_pill(state: str, text: str) -> Gtk.Box:
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    box.add_css_class("pill")
    box.add_css_class(f"pill-{state}")
    box.set_valign(Gtk.Align.CENTER)
    box.append(status_dot(state, small=True))
    box.append(Gtk.Label(label=text))
    return box


def text_pill(text: str, css: str) -> Gtk.Box:
    box = Gtk.Box()
    box.add_css_class("pill")
    box.add_css_class(css)
    box.set_valign(Gtk.Align.CENTER)
    box.append(Gtk.Label(label=text))
    return box


class VMRow(Gtk.ListBoxRow):
    """ListBox row carrying its VM id (keeps wrapper attributes simple)."""

    __gtype_name__ = "RunciterSpikeVMRow"

    def __init__(self, vm_id: str) -> None:
        super().__init__()
        self.vm_id = vm_id


# ---------------------------------------------------------------------------
# main window
# ---------------------------------------------------------------------------


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application, palette: dict[str, str], initial_vm: str) -> None:
        super().__init__(application=app)
        self.palette = palette
        self.initial_vm = initial_vm
        self.rows: dict[str, Gtk.ListBoxRow] = {}
        self._selected_id = initial_vm

        self.set_title("Runciter")
        self.add_css_class("s1")

        self._build_ui()

    # -- sidebar ---------------------------------------------------------

    def _build_brand(self) -> Gtk.Box:
        brand = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        brand.set_valign(Gtk.Align.CENTER)
        logo = Gtk.Picture.new_for_filename(str(HERE / "logo.svg"))
        logo.set_size_request(24, 24)
        logo.set_can_shrink(True)
        brand.append(logo)
        brand.append(label("Runciter", "brand-title"))
        return brand

    def _build_sidebar(self) -> Adw.ToolbarView:
        tv = Adw.ToolbarView()
        tv.add_css_class("sidebar-pane")

        header = Adw.HeaderBar()
        header.add_css_class("sidebar-header")
        header.set_show_title(False)
        header.pack_start(self._build_brand())
        tv.add_top_bar(header)

        side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        search = Gtk.SearchEntry()
        search.add_css_class("sidebar-search")
        search.set_placeholder_text("Search VMs")
        search.set_margin_start(12)
        search.set_margin_end(12)
        search.set_margin_top(4)
        search.set_margin_bottom(12)
        side.append(search)

        caption_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        caption_row.set_margin_start(16)
        caption_row.set_margin_end(16)
        caption_row.set_margin_bottom(4)
        caption_row.append(label("VIRTUAL MACHINES", "section-caption"))
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        caption_row.append(spacer)
        caption_row.append(label(str(len(VMS)), "sidebar-count"))
        side.append(caption_row)

        self.listbox = Gtk.ListBox()
        self.listbox.add_css_class("vm-list")
        self.listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.listbox.set_activate_on_single_click(True)
        for vm in VMS:
            row = self._build_vm_row(vm)
            self.rows[vm.id] = row
            self.listbox.append(row)
        self.listbox.connect("row-selected", self._on_row_selected)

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
        new_btn = make_button("New VM", "list-add-symbolic", "new-vm-button")
        new_btn.set_hexpand(True)
        footer.append(new_btn)
        side.append(footer)

        tv.set_content(side)
        return tv

    def _build_vm_row(self, vm: VM) -> Gtk.ListBoxRow:
        row = VMRow(vm.id)
        row.add_css_class("vm-row")

        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        box.add_css_class("vm-row-inner")
        box.append(guest_tile(vm, 36))

        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text.set_hexpand(True)
        text.set_valign(Gtk.Align.CENTER)
        name = label(vm.name, "vm-name")
        name.set_ellipsize(Pango.EllipsizeMode.END)
        subtitle = f"{vm.state_title} · {vm.vcpu} vCPU · {vm.ram_gb:g} GB"
        if vm.experimental:
            subtitle = f"{vm.state_title} · Experimental"
        sub = label(subtitle, "vm-sub")
        sub.set_ellipsize(Pango.EllipsizeMode.END)
        text.append(name)
        text.append(sub)
        box.append(text)
        box.append(status_dot(vm.state))
        row.set_child(box)
        return row

    # -- content pane ----------------------------------------------------

    def _build_content(self) -> Adw.ToolbarView:
        tv = Adw.ToolbarView()
        tv.add_css_class("content-pane")

        header = Adw.HeaderBar()
        header.add_css_class("content-header")
        self.window_title = Adw.WindowTitle(title="", subtitle="Overview")
        header.set_title_widget(self.window_title)
        header.pack_end(make_button("Edit", "emblem-system-symbolic", "pill-button"))
        header.pack_end(make_icon_button("open-menu-symbolic", tooltip="Main menu"))
        tv.add_top_bar(header)

        self.content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        self.content_box.set_margin_start(26)
        self.content_box.set_margin_end(26)
        self.content_box.set_margin_top(14)
        self.content_box.set_margin_bottom(28)
        self.content_box.set_valign(Gtk.Align.START)

        clamp = Adw.Clamp()
        clamp.set_maximum_size(980)
        clamp.set_tightening_threshold(820)
        clamp.set_child(self.content_box)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_vexpand(True)
        scrolled.set_child(clamp)
        tv.set_content(scrolled)
        return tv

    def _build_ui(self) -> None:
        split = Adw.OverlaySplitView()
        split.set_show_sidebar(True)
        split.set_sidebar_width_fraction(0.235)
        split.set_min_sidebar_width(272)
        split.set_max_sidebar_width(300)
        split.set_sidebar(self._build_sidebar())
        split.set_content(self._build_content())
        self.set_content(split)

        row = self.rows.get(self.initial_vm) or self.rows["fedora"]
        self.listbox.select_row(row)

    def _on_row_selected(self, _listbox: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if row is None:
            return
        vm_id = getattr(row, "vm_id", None)
        vm = next((v for v in VMS if v.id == vm_id), None)
        if vm is None or (
            vm.id == self._selected_id and self.content_box.get_first_child() is not None
        ):
            return
        self._selected_id = vm.id
        self._populate_detail(vm)

    # -- detail pane -----------------------------------------------------

    def _populate_detail(self, vm: VM) -> None:
        while (child := self.content_box.get_first_child()) is not None:
            self.content_box.remove(child)
        self.window_title.set_title(vm.name)
        self.window_title.set_subtitle("Overview")

        self.content_box.append(self._build_hero(vm))
        self.content_box.append(self._build_actions(vm))
        self.content_box.append(self._build_stats(vm))
        self.content_box.append(self._build_bottom(vm))

    def _build_hero(self, vm: VM) -> Gtk.Box:
        hero = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        tile = guest_tile(vm, 64)
        tile.set_valign(Gtk.Align.CENTER)
        hero.append(tile)

        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        col.set_hexpand(True)
        col.set_valign(Gtk.Align.CENTER)
        col.append(label(vm.name, "hero-title"))

        badges = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
        badges.append(state_pill(vm.state, vm.state_title))
        badges.append(text_pill(vm.firmware, "pill-neutral"))
        badges.append(text_pill(vm.arch, "pill-neutral"))
        badges.append(text_pill(vm.accel, "pill-neutral"))
        if vm.experimental:
            badges.append(text_pill("Experimental", "pill-experimental"))
        col.append(badges)
        col.append(label(vm.os_label, "hero-sub"))
        hero.append(col)
        return hero

    def _build_actions(self, vm: VM) -> Gtk.Box:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        if vm.state == "running":
            row.append(make_button("Stop", "media-playback-stop-symbolic", "action-button"))
            row.append(make_button("Pause", "media-playback-pause-symbolic", "action-button"))
            row.append(make_button("Open Console", "utilities-terminal-symbolic", "primary-button"))
        elif vm.state == "paused":
            row.append(make_button("Resume", "media-playback-start-symbolic", "primary-button"))
            row.append(make_button("Stop", "media-playback-stop-symbolic", "action-button"))
            row.append(make_button("Open Console", "utilities-terminal-symbolic", "action-button"))
        else:
            row.append(make_button("Run", "media-playback-start-symbolic", "primary-button"))
            row.append(make_button("New Snapshot", "camera-photo-symbolic", "action-button"))
            row.append(make_button("Show in Files", "folder-symbolic", "action-button"))
        return row

    def _stat_card(
        self,
        caption: str,
        value: str,
        sub: str,
        *,
        spark: Gtk.Widget | None = None,
        meter: Gtk.Widget | None = None,
    ) -> Gtk.Box:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=9)
        card.add_css_class("card")
        card.set_hexpand(True)
        card.append(label(caption, "stat-caption"))

        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        body.set_valign(Gtk.Align.CENTER)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text.set_hexpand(True)
        text.append(label(value, "stat-value"))
        text.append(label(sub, "stat-sub"))
        body.append(text)
        if spark is not None:
            body.append(spark)
        card.append(body)
        if meter is not None:
            card.append(meter)
        return card

    def _build_stats(self, vm: VM) -> Gtk.Grid:
        pal = self.palette
        grid = Gtk.Grid()
        grid.set_column_homogeneous(True)
        grid.set_column_spacing(14)
        grid.set_row_spacing(14)

        running = vm.state == "running"
        paused = vm.state == "paused"
        live = running or paused

        if running:
            cpu_value, cpu_sub = "34%", f"{vm.vcpu} vCPU · {vm.accel}"
            cpu_color = pal["accent"]
        elif paused:
            cpu_value, cpu_sub = "0%", f"{vm.vcpu} vCPU · Paused"
            cpu_color = pal["warning"]
        else:
            cpu_value, cpu_sub = "—", "VM is not running"
            cpu_color = pal["dot_off"]
        cpu_points = vm.cpu_points if live else [0] * 12
        cpu_card = self._stat_card(
            "CPU",
            cpu_value,
            cpu_sub,
            spark=Sparkline(cpu_points, cpu_color, active=running),
        )

        ram_pct = round(vm.ram_used_gb / vm.ram_gb * 100) if vm.ram_gb else 0
        if running:
            mem_value = f"{vm.ram_used_gb:.1f} / {vm.ram_gb:g} GB"
            mem_sub = f"{ram_pct}% used"
            mem_color = pal["info"]
        elif paused:
            mem_value = f"{vm.ram_used_gb:.1f} / {vm.ram_gb:g} GB"
            mem_sub = "Held in RAM · paused"
            mem_color = pal["warning"]
        else:
            mem_value, mem_sub = f"0 / {vm.ram_gb:g} GB", "VM is not running"
            mem_color = pal["dot_off"]
        mem_points = vm.mem_points if live else [0] * 12
        mem_card = self._stat_card(
            "Memory",
            mem_value,
            mem_sub,
            spark=Sparkline(mem_points, mem_color, active=running),
        )

        disk_frac = vm.disk_used_gb / vm.disk_total_gb
        disk_pct = round(disk_frac * 100)
        disk_card = self._stat_card(
            "Storage",
            f"{vm.disk_used_gb:g} / {vm.disk_total_gb:g} GB",
            f"{vm.disk_name} · {disk_pct}% used",
            meter=MeterBar(disk_frac, pal["accent"]),
        )

        net_card = self._stat_card(
            "Network",
            vm.network,
            vm.network_sub if live else vm.network_sub.replace("10.0.2.15 · ", ""),
            spark=Sparkline(vm.net_points, pal["teal"], active=running),
        )

        grid.attach(cpu_card, 0, 0, 1, 1)
        grid.attach(mem_card, 1, 0, 1, 1)
        grid.attach(disk_card, 0, 1, 1, 1)
        grid.attach(net_card, 1, 1, 1, 1)
        return grid

    def _build_bottom(self, vm: VM) -> Gtk.Box:
        pal = self.palette
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)

        # left column: snapshots + hardware summary
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        left.set_hexpand(True)
        left.append(self._build_snapshots_card(vm))
        left.append(self._build_hardware_card(vm))
        row.append(left)

        # right column: console preview + recent output
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        right.set_size_request(330, -1)

        preview_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        preview_card.add_css_class("card")
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        head.append(label("Console", "card-title"))
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        head.append(spacer)
        preview_meta = {
            "running": "Live preview",
            "paused": "Paused · live preview",
            "stopped": "Last frame",
        }[vm.state]
        head.append(label(preview_meta, "card-meta"))
        preview_card.append(head)
        preview = ConsolePreview(active=vm.state != "stopped", accent=pal["accent"])
        preview.set_content_height(160)
        preview_card.append(preview)
        right.append(preview_card)

        log_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        log_card.add_css_class("card")
        log_head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        log_head.append(label("QEMU output", "card-title"))
        log_spacer = Gtk.Box()
        log_spacer.set_hexpand(True)
        log_head.append(log_spacer)
        log_head.append(make_icon_button("document-open-symbolic", tooltip="Open log"))
        log_card.append(log_head)
        for line in vm.logs:
            lbl = label(line, "log-line")
            lbl.set_ellipsize(Pango.EllipsizeMode.END)
            lbl.set_hexpand(True)
            log_card.append(lbl)
        right.append(log_card)

        row.append(right)
        return row

    def _build_snapshots_card(self, vm: VM) -> Gtk.Box:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=9)
        card.add_css_class("card")

        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        head.append(label("Snapshots", "card-title"))
        head.append(label(str(len(vm.snapshots)), "card-meta"))
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        head.append(spacer)
        snapshot_btn = make_button(
            "New Snapshot",
            "list-add-symbolic",
            "small-button",
            tooltip="Create a snapshot of the stopped VM" if vm.state == "stopped" else None,
        )
        snapshot_btn.set_sensitive(vm.state == "stopped")
        head.append(snapshot_btn)
        card.append(head)

        if vm.state != "stopped":
            hint = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
            hint.add_css_class("hint-row")
            hint.append(icon("dialog-information-symbolic", 13))
            hint_lbl = Gtk.Label(label="Shut down the VM to create or restore snapshots.")
            hint_lbl.set_xalign(0.0)
            hint_lbl.set_hexpand(True)
            hint.append(hint_lbl)
            card.append(hint)

        if not vm.snapshots:
            empty = label("No snapshots yet", "row-meta")
            empty.set_margin_top(2)
            empty.set_margin_bottom(2)
            card.append(empty)
        else:
            for snap in vm.snapshots:
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
                row.add_css_class("snapshot-row")
                badge = Gtk.Box()
                badge.add_css_class("icon-badge")
                badge.set_halign(Gtk.Align.CENTER)
                badge.set_valign(Gtk.Align.CENTER)
                badge.set_size_request(30, 30)
                badge.append(icon("camera-photo-symbolic", 14))
                row.append(badge)

                text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
                text.set_hexpand(True)
                text.set_valign(Gtk.Align.CENTER)
                text.append(label(snap.name, "snapshot-name"))
                text.append(label(f"{snap.when} · {snap.size}", "row-meta"))
                row.append(text)

                row.append(make_icon_button("view-more-symbolic", tooltip="Snapshot actions"))
                card.append(row)
        return card

    def _build_hardware_card(self, vm: VM) -> Gtk.Box:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        card.add_css_class("card")
        card.append(label("Hardware", "card-title"))

        grid = Gtk.Grid()
        grid.set_column_homogeneous(True)
        grid.set_column_spacing(8)
        grid.set_row_spacing(8)

        disk_label = "BOOT"
        chips = [
            (f"{vm.vcpu} vCPU", "virtio"),
            (f"{vm.ram_gb:g} GB RAM", "balloon"),
            (f"{vm.disk_total_gb:g} GB disk", disk_label),
            (vm.display_device, "3D GL"),
            (vm.firmware, "firmware"),
            ("User", "virtio-net"),
        ]
        for idx, (key, value) in enumerate(chips):
            chip = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            chip.add_css_class("chip")
            chip.set_hexpand(True)
            k = label(key, "chip-value")
            v = label(value)
            k.set_hexpand(True)
            k.set_halign(Gtk.Align.CENTER)
            v.set_halign(Gtk.Align.CENTER)
            chip.append(k)
            chip.append(v)
            grid.attach(chip, idx % 3, idx // 3, 1, 1)
        card.append(grid)
        return card


# ---------------------------------------------------------------------------
# application
# ---------------------------------------------------------------------------


def render_css(scheme: str) -> str:
    template = Template((HERE / "style.css.in").read_text(encoding="utf-8"))
    return template.safe_substitute(PALETTES[scheme])


class SpikeApp(Adw.Application):
    def __init__(self, args: argparse.Namespace) -> None:
        super().__init__(application_id="io.github.rramirezacosta.runciter.SpikeS1")
        self.cli = args

    def do_activate(self) -> None:  # noqa: N802
        scheme = self.cli.scheme
        style_manager = Adw.StyleManager.get_default()
        style_manager.set_color_scheme(
            Adw.ColorScheme.FORCE_DARK if scheme == "dark" else Adw.ColorScheme.FORCE_LIGHT
        )

        display = Gdk.Display.get_default()
        assert display is not None
        provider = Gtk.CssProvider()
        provider.load_from_string(render_css(scheme))
        Gtk.StyleContext.add_provider_for_display(
            display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

        win = MainWindow(self, PALETTES[scheme], self.cli.vm)
        width, height = (int(x) for x in self.cli.size.lower().split("x"))
        win.set_default_size(width, height)
        win.present()

        if self.cli.screenshot:
            out = Path(self.cli.screenshot).expanduser().resolve()
            out.parent.mkdir(parents=True, exist_ok=True)
            GLib.timeout_add(self.cli.delay, self._capture, win, out)

    def _capture(self, win: Gtk.Window, out: Path) -> bool:
        width, height = win.get_width(), win.get_height()
        paintable = Gtk.WidgetPaintable.new(win)
        snapshot = Gtk.Snapshot.new()
        paintable.snapshot(snapshot, width, height)
        node = snapshot.to_node()
        renderer = win.get_native().get_renderer()
        rect = Graphene.Rect().init(0, 0, width, height)
        texture = renderer.render_texture(node, rect)
        texture.save_to_png(str(out))
        print(f"captured {out} ({width}x{height})")
        GLib.idle_add(self.quit)
        return GLib.SOURCE_REMOVE


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Runciter S1 design prototype")
    parser.add_argument("--scheme", choices=("light", "dark"), default="light")
    parser.add_argument("--vm", choices=tuple(v.id for v in VMS), default="fedora")
    parser.add_argument("--size", default="1240x820")
    parser.add_argument("--screenshot", metavar="PATH", help="render the window to PNG and exit")
    parser.add_argument("--delay", type=int, default=900, help="ms to wait before screenshot")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    app = SpikeApp(args)
    return app.run([sys.argv[0]])


if __name__ == "__main__":
    raise SystemExit(main())
