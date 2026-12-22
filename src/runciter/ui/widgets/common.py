"""Small shared widget builders for the Runciter UI."""

from __future__ import annotations

from importlib import resources
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Pango", "1.0")

from gi.repository import Gtk, Pango  # noqa: E402

from runciter.core.os_detect import resolve_badge  # noqa: E402


def tile_key(os_hint: str, name: str = "") -> str:
    return resolve_badge(os_hint, name).id


def os_svg_path(badge_id: str) -> Path | None:
    """Path to the bundled SVG emblem for `badge_id`, if present."""
    candidate = resources.files("runciter.resources").joinpath("icons", "os", f"{badge_id}.svg")
    path = Path(str(candidate))
    return path if path.is_file() else None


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


def button(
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


def icon_button(icon_name: str, *classes: str, tooltip: str | None = None) -> Gtk.Button:
    btn = Gtk.Button()
    btn.set_child(icon(icon_name, 16))
    btn.add_css_class("icon-button")
    for css in classes:
        btn.add_css_class(css)
    if tooltip:
        btn.set_tooltip_text(tooltip)
        btn.update_property([Gtk.AccessibleProperty.LABEL], [tooltip])
    return btn


def guest_tile(name: str, os_hint: str, size: int = 36) -> Gtk.Box:
    badge = resolve_badge(os_hint, name)
    box = Gtk.Box()
    box.add_css_class("tile")
    box.add_css_class(f"tile-{size}")
    box.add_css_class(f"tile-{badge.id}")
    box.set_size_request(size, size)
    box.set_hexpand(False)
    box.set_vexpand(False)
    box.set_halign(Gtk.Align.CENTER)
    box.set_valign(Gtk.Align.CENTER)
    box.set_overflow(Gtk.Overflow.HIDDEN)
    box.set_accessible_role(Gtk.AccessibleRole.IMG)
    box.update_property([Gtk.AccessibleProperty.LABEL], [badge.label])
    if badge.id != "generic":
        box.set_tooltip_text(badge.label)

    svg = os_svg_path(badge.id) if badge.has_svg else None
    if svg is not None:
        glyph_px = 36 if size >= 64 else 20
        pic = Gtk.Picture.new_for_filename(str(svg))
        pic.set_content_fit(Gtk.ContentFit.CONTAIN)
        pic.set_can_shrink(True)
        pic.set_size_request(glyph_px, glyph_px)
        pic.set_halign(Gtk.Align.CENTER)
        pic.set_valign(Gtk.Align.CENTER)
        box.append(pic)
        return box

    # Generic tiles fall back to the VM's initial; a named OS badge without an
    # SVG should still read as that OS, so it uses its own label's initial.
    source = name if badge.id == "generic" else badge.label
    lbl = Gtk.Label(label=(source.strip() or "?")[0].upper())
    lbl.add_css_class(f"tile-label-{size}")
    # Fill the tile and center the glyph inside it. With halign/valign CENTER
    # GtkBox gives the label only its natural width at the start edge, which
    # pins the letter to the left of the badge.
    lbl.set_halign(Gtk.Align.FILL)
    lbl.set_valign(Gtk.Align.FILL)
    lbl.set_xalign(0.5)
    lbl.set_yalign(0.5)
    lbl.set_hexpand(True)
    lbl.set_vexpand(True)
    box.append(lbl)
    return box


def status_dot(state: str, small: bool = False) -> Gtk.Box:
    dot = Gtk.Box()
    # Purely decorative: the state is always repeated as text next to it.
    dot.set_accessible_role(Gtk.AccessibleRole.PRESENTATION)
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


def ellipsize(lbl: Gtk.Label, mode: Pango.EllipsizeMode = Pango.EllipsizeMode.END) -> Gtk.Label:
    lbl.set_ellipsize(mode)
    return lbl
