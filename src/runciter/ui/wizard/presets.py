"""OS preset traits and selectable preset card widget for the New VM wizard."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import Gtk  # noqa: E402

from runciter.core import presets  # noqa: E402
from runciter.i18n import _  # noqa: E402
from runciter.ui.widgets import guest_tile, icon, label, text_pill  # noqa: E402


def _preset_traits(preset_id: str, fallback: str) -> str:
    traits = {
        "linux": _("UEFI · VirtIO · 3D GL"),
        "freebsd": _("UEFI · VirtIO · 2D display"),
        "windows11": _("UEFI · Secure Boot · vTPM · NVMe"),
        "generic": _("UEFI · Standard hardware"),
    }
    return traits.get(preset_id, fallback)


class _PresetCard(Gtk.ToggleButton):
    def __init__(self, preset: presets.Preset, group: _PresetCard | None = None) -> None:
        super().__init__()
        self.preset = preset
        if group is not None:
            self.set_group(group)
        self.add_css_class("preset-card")
        self.set_hexpand(True)
        self.set_tooltip_text(preset.description)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        body.set_hexpand(True)
        body.set_halign(Gtk.Align.FILL)
        body.set_margin_top(14)
        body.set_margin_bottom(14)
        body.set_margin_start(14)
        body.set_margin_end(14)

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        top.set_hexpand(True)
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
            exp_pill = text_pill(_("Experimental"), "pill-experimental")
            exp_pill.set_valign(Gtk.Align.CENTER)
            top.append(exp_pill)

        check = Gtk.Box()
        check.add_css_class("preset-check")
        check.set_hexpand(False)
        check.set_vexpand(False)
        check.set_halign(Gtk.Align.END)
        check.set_valign(Gtk.Align.CENTER)
        check_icon = icon("object-select-symbolic", 12, "preset-check-icon")
        check_icon.set_halign(Gtk.Align.CENTER)
        check_icon.set_valign(Gtk.Align.CENTER)
        check_icon.set_hexpand(True)
        check_icon.set_vexpand(True)
        check.append(check_icon)
        top.append(check)
        body.append(top)

        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        text_box.append(label(preset.label, "preset-title"))
        traits = _preset_traits(preset.id, preset.description)
        desc = label(traits, "preset-desc")
        desc.set_wrap(True)
        text_box.append(desc)
        body.append(text_box)

        ram_gb = preset.memory_mb // 1024
        specs = f"{ram_gb} GB RAM · {preset.cpus} vCPU · {preset.disk_gb} GB"
        body.append(label(specs, "preset-specs"))

        self.set_child(body)
