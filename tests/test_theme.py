"""Design-token and stylesheet integrity tests (no display required)."""

from __future__ import annotations

import re

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import Gtk  # noqa: E402

from runciter.ui.theme import (  # noqa: E402
    ACCENT_COLORS,
    COLOR_TAG_COLORS,
    DARK,
    LIGHT,
    METRICS,
    TILE_GRADIENTS,
    palette,
    render_css,
)

_UNRESOLVED_TOKEN = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*")
_RAW_COLOR = re.compile(r"#[0-9A-Fa-f]{3,8}\b|rgba?\(")


def _parse_errors(css: str) -> list[str]:
    provider = Gtk.CssProvider()
    errors: list[str] = []

    def on_error(_provider: Gtk.CssProvider, section: object, error: object) -> None:
        errors.append(f"{section.to_string()}: {error.message}")  # type: ignore[attr-defined]

    provider.connect("parsing-error", on_error)
    provider.load_from_string(css)
    return errors


def test_both_palettes_render_and_parse() -> None:
    for dark, high_contrast in ((False, False), (True, False), (False, True), (True, True)):
        css = render_css(dark, high_contrast)
        assert not _UNRESOLVED_TOKEN.findall(css), "unresolved $token left in stylesheet"
        assert _parse_errors(css) == []


def test_light_and_dark_define_the_same_tokens() -> None:
    assert set(LIGHT) == set(DARK)


def test_stylesheet_template_has_no_raw_colors() -> None:
    """All colors live in the token tables, not in the stylesheet template."""
    from importlib import resources

    template = (
        resources.files("runciter.resources").joinpath("style.css.in").read_text(encoding="utf-8")
    )
    assert _RAW_COLOR.findall(template) == []


def test_every_tile_gradient_is_rendered() -> None:
    css = render_css(False)
    for badge in TILE_GRADIENTS:
        assert f".tile-{badge} {{" in css


def test_every_color_tag_is_rendered() -> None:
    for dark in (False, True):
        css = render_css(dark)
        for tag in COLOR_TAG_COLORS:
            assert f".tag-color-{tag} {{" in css


def test_every_system_accent_renders_and_parses() -> None:
    for accent in ACCENT_COLORS:
        for dark in (False, True):
            css = render_css(dark, accent=accent)
            assert not _UNRESOLVED_TOKEN.findall(css), f"unresolved token for {accent}"
            assert _parse_errors(css) == [], f"CSS parse error for {accent}"


def test_modern_css_is_gated_by_gtk_version(monkeypatch) -> None:
    """GTK < 4.20 rejects @media and GTK < 4.22 lacks prefers-reduced-motion."""
    monkeypatch.setattr(Gtk, "get_major_version", lambda: 4)
    monkeypatch.setattr(Gtk, "get_minor_version", lambda: 16)
    css = render_css(False)
    assert "@media" not in css
    assert "0%," not in css  # keyframe selector lists confuse older parsers
    assert _parse_errors(css) == []

    monkeypatch.setattr(Gtk, "get_minor_version", lambda: 24)
    assert "@media (prefers-reduced-motion: reduce)" in render_css(False)


def test_system_accent_keeps_the_palette_shape() -> None:
    for accent in ACCENT_COLORS:
        assert set(palette(False, accent=accent)) == set(LIGHT)
        assert set(palette(True, accent=accent)) == set(DARK)


def test_unknown_accent_falls_back_to_the_default() -> None:
    assert palette(False, accent="chartreuse") == LIGHT


def test_metrics_are_substituted() -> None:
    css = render_css(False)
    assert METRICS["radius_card"] in css
    assert METRICS["duration_base"] in css


def test_console_pause_styles_are_rendered() -> None:
    css = render_css(False)
    assert ".console-view.is-paused" in css
    assert "filter: grayscale(1)" in css
    assert ".console-pause-badge" in css


def test_vm_list_uses_gtk4_list_node_and_error_styles() -> None:
    css = render_css(False)
    assert "listbox.vm-list" not in css
    assert "list.vm-list > row.vm-row:selected" in css
    assert ".dot-error" in css
    assert ".vm-sub-error" in css
