"""Welcome screen shown when no virtual machines exist yet."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from runciter.core import host, presets  # noqa: E402
from runciter.i18n import _  # noqa: E402
from runciter.ui.widgets import (  # noqa: E402
    EmptyStateIllustration,
    button,
    guest_tile,
    icon,
    label,
    state_pill,
    text_pill,
)

if TYPE_CHECKING:
    from runciter.ui.main_window import MainWindow

_ISO_SUFFIXES = (".iso", ".img")
_DISK_SUFFIXES = (".qcow2", ".raw")


class WelcomePane(Gtk.ScrolledWindow):
    """Empty-state welcome view with quick-start templates, ISO drop, and host status."""

    def __init__(self, window: MainWindow) -> None:
        super().__init__()
        self.window = window
        self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.set_vexpand(True)
        self.set_hexpand(True)

        self._illustration = EmptyStateIllustration()

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=22)
        root.set_valign(Gtk.Align.CENTER)
        root.set_margin_top(24)
        root.set_margin_bottom(28)
        root.set_margin_start(28)
        root.set_margin_end(28)

        root.append(self._build_hero())
        root.append(self._build_templates())
        root.append(self._build_drop_bar())
        root.append(self._build_host_strip())

        clamp = Adw.Clamp()
        clamp.set_maximum_size(680)
        clamp.set_tightening_threshold(560)
        clamp.set_child(root)

        viewport_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        viewport_box.set_vexpand(True)
        viewport_box.set_valign(Gtk.Align.CENTER)
        viewport_box.append(clamp)
        self.set_child(viewport_box)

        drop = Gtk.DropTarget.new(Gio.File, Gdk.DragAction.COPY)
        drop.connect("enter", self._on_drag_enter)
        drop.connect("leave", self._on_drag_leave)
        drop.connect("drop", self._on_file_dropped)
        self.add_controller(drop)

    def refresh_theme(self, _palette: dict[str, str]) -> None:
        """Redraw Cairo illustration when light/dark theme changes."""
        self._illustration.queue_draw()

    # -- sections ------------------------------------------------------------

    def _build_hero(self) -> Gtk.Box:
        hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        hero.set_halign(Gtk.Align.CENTER)

        hero.append(self._illustration)

        title = Gtk.Label(label=_("Welcome to Runciter"))
        title.add_css_class("welcome-title")
        title.set_halign(Gtk.Align.CENTER)
        title.set_margin_top(4)
        hero.append(title)

        desc = Gtk.Label(
            label=_("Run Linux, Windows, and other operating systems locally with QEMU and KVM.")
        )
        desc.add_css_class("welcome-sub")
        desc.set_halign(Gtk.Align.CENTER)
        desc.set_justify(Gtk.Justification.CENTER)
        desc.set_wrap(True)
        desc.set_max_width_chars(50)
        hero.append(desc)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        actions.set_halign(Gtk.Align.CENTER)
        actions.set_margin_top(8)

        create_btn = button(
            _("Create Virtual Machine"),
            "list-add-symbolic",
            "primary-button",
            tooltip=_("Create a new virtual machine (Ctrl+N)"),
        )
        create_btn.connect("clicked", lambda *_: self.window.open_new_vm_wizard())
        actions.append(create_btn)

        import_btn = button(
            _("Import Disk…"),
            "drive-harddisk-symbolic",
            "action-button",
            tooltip=_("Create a VM from an existing .qcow2 or .raw disk image"),
        )
        import_btn.connect(
            "clicked", lambda *_: self.window.open_new_vm_wizard(use_existing_disk=True)
        )
        actions.append(import_btn)

        hero.append(actions)
        return hero

    def _build_templates(self) -> Gtk.Box:
        section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        header.append(label(_("QUICK START"), "section-caption"))
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        header.append(spacer)
        header.append(label(_("Pick a template to start"), "row-meta"))
        section.append(header)

        grid = Gtk.Grid()
        grid.set_column_homogeneous(True)
        grid.set_column_spacing(12)
        grid.set_row_spacing(12)

        for idx, preset in enumerate(presets.PRESETS.values()):
            grid.attach(self._build_template_card(preset), idx % 2, idx // 2, 1, 1)

        section.append(grid)
        return section

    def _build_template_card(self, preset: presets.Preset) -> Gtk.Button:
        card = Gtk.Button()
        card.add_css_class("welcome-template-card")
        card.set_hexpand(True)
        card.set_tooltip_text(preset.description)
        card.connect(
            "clicked", lambda _b, pid=preset.id: self.window.open_new_vm_wizard(preset_id=pid)
        )

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        tile = guest_tile(preset.label, preset.os_hint, 36)
        tile.set_hexpand(False)
        tile.set_vexpand(False)
        tile.set_halign(Gtk.Align.START)
        tile.set_valign(Gtk.Align.CENTER)
        top.append(tile)
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        top.append(spacer)
        if preset.experimental:
            top.append(text_pill(_("Experimental"), "pill-experimental"))
        else:
            arrow = icon("go-next-symbolic", 14, "welcome-card-arrow")
            arrow.set_valign(Gtk.Align.CENTER)
            top.append(arrow)
        body.append(top)

        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text_box.append(label(preset.label, "welcome-card-title"))
        ram_gb = preset.memory_mb // 1024
        specs = f"{ram_gb} GB RAM · {preset.cpus} vCPU · {preset.disk_gb} GB"
        text_box.append(label(specs, "welcome-card-meta"))
        body.append(text_box)

        card.set_child(body)
        return card

    def _build_drop_bar(self) -> Gtk.Button:
        bar = Gtk.Button()
        bar.add_css_class("welcome-drop-bar")
        bar.set_hexpand(True)
        bar.set_tooltip_text(_("Click to choose an ISO or disk image, or drag and drop one here"))
        bar.connect("clicked", lambda *_: self._choose_file())
        self._drop_bar = bar

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        row.set_valign(Gtk.Align.CENTER)

        badge = Gtk.Box()
        badge.add_css_class("icon-badge")
        badge.add_css_class("icon-badge-muted")
        badge.set_hexpand(False)
        badge.set_vexpand(False)
        badge.set_valign(Gtk.Align.CENTER)
        badge.set_halign(Gtk.Align.START)
        badge.set_size_request(34, 34)
        glyph = icon("media-optical-symbolic", 16)
        glyph.set_halign(Gtk.Align.CENTER)
        glyph.set_valign(Gtk.Align.CENTER)
        glyph.set_hexpand(True)
        glyph.set_vexpand(True)
        badge.append(glyph)
        row.append(badge)

        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        text_box.set_hexpand(True)
        text_box.set_valign(Gtk.Align.CENTER)
        text_box.append(label(_("Drop an ISO or disk image to get started"), "welcome-drop-title"))
        text_box.append(
            label(_("Supports .iso, .img, .qcow2, and .raw files — or click to browse"), "row-meta")
        )
        row.append(text_box)

        browse_pill = text_pill(_("Browse…"), "pill-neutral")
        row.append(browse_pill)

        bar.set_child(row)
        return bar

    def _build_host_strip(self) -> Gtk.Box:
        strip = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        strip.set_halign(Gtk.Align.CENTER)
        strip.set_margin_top(2)
        self._host_strip = strip
        strip.append(text_pill(_("Checking host…"), "pill-neutral"))
        self._load_host_summary()
        return strip

    def _load_host_summary(self) -> None:
        """Probe host capabilities off the GTK thread and fill the strip later.

        `host_summary` spawns QEMU subprocesses (display/audio backend probing),
        so running it inline would stall the welcome screen on every startup.
        """
        self.window.bridge.submit(
            asyncio.to_thread(host.host_summary),
            on_done=self._fill_host_strip,
            on_error=lambda _exc: self._fill_host_strip(None),
        )

    def _fill_host_strip(self, summary: dict[str, object] | None) -> None:
        strip = self._host_strip
        while (child := strip.get_first_child()) is not None:
            strip.remove(child)
        if summary is None:
            strip.append(text_pill(_("Host check unavailable"), "pill-neutral"))
            return

        kvm = bool(summary["kvm"])
        qemu = summary["qemu"]
        gl = bool(summary["gl"])
        firmware = summary["firmware"]
        arch = str(summary["arch"])
        cpus = host.host_cpu_count()
        ram_gb = round(host.host_memory_mb() / 1024, 1)

        if qemu is None:
            qemu_pill = state_pill("paused", _("QEMU Not Found"))
            qemu_pill.set_tooltip_text(_("Install qemu-system to run virtual machines"))
            strip.append(qemu_pill)
        elif kvm:
            kvm_pill = state_pill("running", _("KVM Ready"))
            kvm_pill.set_tooltip_text(_("Hardware virtualization (/dev/kvm) is available"))
            strip.append(kvm_pill)
        else:
            kvm_pill = state_pill("paused", _("TCG Software Mode"))
            kvm_pill.set_tooltip_text(
                _("KVM is not available; VMs will run using slower software emulation")
            )
            strip.append(kvm_pill)

        fw_pill = text_pill(
            _("UEFI") if firmware is not None else _("BIOS Only"),
            "pill-neutral" if firmware is not None else "pill-experimental",
        )
        fw_pill.set_tooltip_text(
            str(firmware.code) if firmware is not None else _("Install edk2-ovmf for UEFI support")
        )
        strip.append(fw_pill)

        gl_pill = text_pill(_("3D GL") if gl else _("CPU Scanout"), "pill-neutral")
        gl_pill.set_tooltip_text(
            _("DRM render node available for accelerated console scanout")
            if gl
            else _("No DRM render node found; console uses CPU scanout")
        )
        strip.append(gl_pill)

        host_pill = text_pill(
            _("{} · {} CPUs · {:g} GB").format(arch, cpus, ram_gb), "pill-neutral"
        )
        host_pill.set_tooltip_text(_("Host system resources"))
        strip.append(host_pill)

    # -- drag & drop / file picker -------------------------------------------

    def _on_drag_enter(self, *_args) -> Gdk.DragAction:
        self._drop_bar.add_css_class("drop-hover")
        return Gdk.DragAction.COPY

    def _on_drag_leave(self, *_args) -> None:
        self._drop_bar.remove_css_class("drop-hover")

    def _on_file_dropped(
        self, _target: Gtk.DropTarget, value: Gio.File, _x: float, _y: float
    ) -> bool:
        self._drop_bar.remove_css_class("drop-hover")
        raw_path = value.get_path()
        if raw_path is None:
            return False
        return self._handle_image_path(Path(raw_path))

    def _handle_image_path(self, path: Path) -> bool:
        suffix = path.suffix.lower()
        if suffix in _ISO_SUFFIXES:
            self.window.open_new_vm_wizard(iso_path=path)
            return True
        if suffix in _DISK_SUFFIXES:
            self.window.open_new_vm_wizard(existing_disk=path, use_existing_disk=True)
            return True
        self.window._toast(_("Unsupported file type — drop an .iso, .img, .qcow2, or .raw file"))
        return False

    def _choose_file(self) -> None:
        dialog = Gtk.FileDialog(title=_("Choose an ISO or disk image"))
        filters = Gio.ListStore.new(Gtk.FileFilter)
        img_filter = Gtk.FileFilter()
        img_filter.set_name(_("VM images (*.iso, *.img, *.qcow2, *.raw)"))
        for pattern in ("*.iso", "*.img", "*.qcow2", "*.raw"):
            img_filter.add_pattern(pattern)
        filters.append(img_filter)
        dialog.set_filters(filters)
        dialog.set_default_filter(img_filter)
        dialog.open(self.window, None, self._on_file_chosen)

    def _on_file_chosen(self, dialog: Gtk.FileDialog, result) -> None:
        try:
            file: Gio.File = dialog.open_finish(result)
        except GLib.Error:
            return
        raw_path = file.get_path()
        if raw_path:
            self._handle_image_path(Path(raw_path))
