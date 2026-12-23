"""Design tokens and CSS loading.

One stylesheet template (`resources/style.css.in`) is rendered from the token
tables below for the light or dark palette and re-applied when the system color
scheme changes.
"""

from __future__ import annotations

from importlib import resources
from string import Template

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gtk  # noqa: E402

from runciter.ui.fonts import register_bundled_fonts  # noqa: E402

LIGHT = {
    "window": "#F5F5F8",
    "sidebar": "#ECECF1",
    "sidebar_border": "rgba(23, 24, 31, 0.08)",
    "card": "#FFFFFF",
    "card_hover": "#F8F8FC",
    "card_border": "rgba(23, 24, 31, 0.08)",
    "separator": "rgba(23, 24, 31, 0.07)",
    "text": "#17181F",
    "muted": "#646879",
    "faint": "#666A7B",
    "accent": "#5B5BD6",
    "accent_hover": "#4C4CC4",
    "accent_press": "#4040B0",
    "accent_fg": "#FFFFFF",
    "accent_soft": "rgba(91, 91, 214, 0.11)",
    "success": "#177951",
    "success_soft": "rgba(30, 156, 105, 0.13)",
    "warning": "#926210",
    "warning_soft": "rgba(183, 123, 20, 0.14)",
    "danger": "#C82E36",
    "danger_soft": "rgba(210, 59, 67, 0.11)",
    "info": "#2B76CF",
    "teal": "#14918F",
    "input_bg": "rgba(23, 24, 31, 0.055)",
    "row_hover": "rgba(23, 24, 31, 0.045)",
    "dot_off": "#B5B8C6",
    "shadow_card": "0 1px 2px rgba(20, 22, 40, 0.04), 0 6px 18px rgba(20, 22, 40, 0.05)",
    "shadow_selected": "0 1px 2px rgba(20, 22, 40, 0.05), 0 3px 8px rgba(20, 22, 40, 0.04)",
    "button_bg": "#FFFFFF",
    "button_hover": "#F6F6FB",
    "button_active": "#ECECF4",
    "scrollbar": "rgba(23, 24, 31, 0.20)",
    "tile_fg": "#FFFFFF",
    "tile_shadow": "0 2px 5px rgba(0, 0, 0, 0.18)",
    "preview_bg": "#0D0E12",
    "console_bg": "#000000",
    "console_fg": "#FFFFFF",
    "console_hint_bg": "rgba(20, 21, 26, 0.82)",
    "console_hint_fg": "#FFFFFF",
    "console_pause_scrim": "rgba(0, 0, 0, 0.30)",
}

DARK = {
    "window": "#14151A",
    "sidebar": "#1A1B22",
    "sidebar_border": "rgba(255, 255, 255, 0.08)",
    "card": "#20212A",
    "card_hover": "#282A35",
    "card_border": "rgba(255, 255, 255, 0.08)",
    "separator": "rgba(255, 255, 255, 0.08)",
    "text": "#F1F2F6",
    "muted": "#9DA1B4",
    "faint": "#85899A",
    "accent": "#9393FF",
    "accent_hover": "#9C9CFF",
    "accent_press": "#AEAEFF",
    "accent_fg": "#11122A",
    "accent_soft": "rgba(138, 138, 255, 0.16)",
    "success": "#3ECF8E",
    "success_soft": "rgba(62, 207, 142, 0.14)",
    "warning": "#E4AF47",
    "warning_soft": "rgba(228, 175, 71, 0.15)",
    "danger": "#FF6B72",
    "danger_soft": "rgba(255, 107, 114, 0.14)",
    "info": "#6FB1FF",
    "teal": "#3CC7C2",
    "input_bg": "rgba(255, 255, 255, 0.07)",
    "row_hover": "rgba(255, 255, 255, 0.055)",
    "dot_off": "#55596B",
    "shadow_card": "0 1px 2px rgba(0, 0, 0, 0.35), 0 8px 22px rgba(0, 0, 0, 0.22)",
    "shadow_selected": "0 1px 2px rgba(0, 0, 0, 0.4), 0 4px 10px rgba(0, 0, 0, 0.25)",
    "button_bg": "#252630",
    "button_hover": "#2D2F3B",
    "button_active": "#343645",
    "scrollbar": "rgba(255, 255, 255, 0.20)",
    "tile_fg": "#FFFFFF",
    "tile_shadow": "0 2px 5px rgba(0, 0, 0, 0.28)",
    "preview_bg": "#0D0E12",
    "console_bg": "#000000",
    "console_fg": "#FFFFFF",
    "console_hint_bg": "rgba(20, 21, 26, 0.82)",
    "console_hint_fg": "#FFFFFF",
    "console_pause_scrim": "rgba(0, 0, 0, 0.30)",
}

# High-contrast overrides, layered on top of LIGHT/DARK when the system
# accessibility setting is on. Text-bearing tokens target WCAG AAA (7:1).
HIGH_CONTRAST_LIGHT = {
    "text": "#000000",
    "muted": "#3F4252",
    "faint": "#4A4E5D",
    "card_border": "rgba(0, 0, 0, 0.22)",
    "sidebar_border": "rgba(0, 0, 0, 0.22)",
    "separator": "rgba(0, 0, 0, 0.20)",
    "input_bg": "rgba(0, 0, 0, 0.09)",
    "row_hover": "rgba(0, 0, 0, 0.07)",
    "dot_off": "#5A5D6D",
    "accent": "#3F3FB8",
    "accent_hover": "#33339C",
    "accent_press": "#282880",
    "success": "#0A5C3B",
    "warning": "#6F4600",
    "danger": "#A31D25",
    "info": "#0F4C8F",
    "teal": "#0A5F5D",
    "button_hover": "#EFEFF5",
    "button_active": "#E2E2EC",
    "scrollbar": "rgba(0, 0, 0, 0.45)",
}

HIGH_CONTRAST_DARK = {
    "text": "#FFFFFF",
    "muted": "#D3D6E4",
    "faint": "#B9BDCE",
    "card_border": "rgba(255, 255, 255, 0.26)",
    "sidebar_border": "rgba(255, 255, 255, 0.26)",
    "separator": "rgba(255, 255, 255, 0.22)",
    "input_bg": "rgba(255, 255, 255, 0.12)",
    "row_hover": "rgba(255, 255, 255, 0.10)",
    "dot_off": "#9A9EB0",
    "accent": "#B9B9FF",
    "accent_hover": "#C9C9FF",
    "accent_press": "#D8D8FF",
    "accent_fg": "#0B0B1E",
    "success": "#7BE8B4",
    "warning": "#FFD479",
    "danger": "#FFA3A8",
    "info": "#A8CEFF",
    "teal": "#7BE0DC",
    "scrollbar": "rgba(255, 255, 255, 0.45)",
}

PALETTES = {"light": LIGHT, "dark": DARK}

# System accent colors, keyed by the Adw.AccentColor nick: (light, dark) base.
# The light variants are darkened until accent text reaches 4.5:1 on white, the
# dark ones lightened until dark foreground text does; tests/test_contrast.py
# verifies every accent. The app keeps its own indigo when the platform does
# not support accent colors.
ACCENT_COLORS: dict[str, tuple[str, str]] = {
    "blue": ("#1963BD", "#78AEED"),
    "teal": ("#196E7E", "#5FD3D8"),
    "green": ("#2D733A", "#57E389"),
    "yellow": ("#776400", "#F8E45C"),
    "orange": ("#A94700", "#FFA348"),
    "red": ("#C01C28", "#FF7B63"),
    "pink": ("#B22F6F", "#FF8EBB"),
    "purple": ("#9141AC", "#CF85D7"),
    "slate": ("#566776", "#B0C4D3"),
}


def _rgb_hex(color: str) -> tuple[int, int, int]:
    value = color.lstrip("#")
    r, g, b = (int(value[i : i + 2], 16) for i in (0, 2, 4))
    return r, g, b


def _mix(color: str, other: str, amount: float) -> str:
    """Blend `color` toward `other` (0 keeps `color`, 1 returns `other`)."""
    a, b = _rgb_hex(color), _rgb_hex(other)
    return "#{:02X}{:02X}{:02X}".format(
        *(round(x * (1 - amount) + y * amount) for x, y in zip(a, b, strict=True))
    )


def _rgba(color: str, alpha: float) -> str:
    r, g, b = _rgb_hex(color)
    return f"rgba({r}, {g}, {b}, {alpha})"


def accent_tokens(name: str, dark: bool) -> dict[str, str]:
    """The accent token set for a system accent color."""
    base = ACCENT_COLORS[name][1 if dark else 0]
    if dark:
        return {
            "accent": base,
            "accent_hover": _mix(base, "#FFFFFF", 0.12),
            "accent_press": _mix(base, "#FFFFFF", 0.22),
            "accent_fg": "#11122A",
            "accent_soft": _rgba(base, 0.16),
        }
    return {
        "accent": base,
        "accent_hover": _mix(base, "#000000", 0.10),
        "accent_press": _mix(base, "#000000", 0.20),
        "accent_fg": "#FFFFFF",
        "accent_soft": _rgba(base, 0.11),
    }


def system_accent(manager: Adw.StyleManager | None = None) -> str | None:
    """The desktop's accent color name, or None when it isn't supported."""
    manager = manager if manager is not None else Adw.StyleManager.get_default()
    getter = getattr(manager, "get_accent_color", None)
    supports = getattr(manager, "get_system_supports_accent_colors", None)
    if getter is None or supports is None or not supports():
        return None
    nick = str(getattr(getter(), "value_nick", ""))
    return nick if nick in ACCENT_COLORS else None


def palette(dark: bool, high_contrast: bool = False, accent: str | None = None) -> dict[str, str]:
    """The token table for a color scheme, optionally in high-contrast mode."""
    base = DARK if dark else LIGHT
    tokens = dict(base)
    if accent is not None and accent in ACCENT_COLORS:
        tokens.update(accent_tokens(accent, dark))
    if not high_contrast:
        return tokens
    return {**tokens, **(HIGH_CONTRAST_DARK if dark else HIGH_CONTRAST_LIGHT)}


# Theme-independent design tokens: spacing, radii, type sizes and motion.
METRICS = {
    "space_1": "4px",
    "space_2": "8px",
    "space_3": "12px",
    "space_4": "16px",
    "space_5": "24px",
    "space_6": "32px",
    "radius_control": "8px",
    "radius_card": "12px",
    "radius_panel": "14px",
    "radius_window": "16px",
    "duration_fast": "120ms",
    "duration_base": "180ms",
    "duration_slow": "240ms",
    "ease_out": "cubic-bezier(0.22, 1, 0.36, 1)",
}

# Guest tile gradients keyed by OS badge id: (top-left, mid, bottom-right).
# The stylesheet's .tile-* rules are generated from this table so Python and
# CSS can never disagree about a guest's colors.
TILE_GRADIENTS = {
    "fedora": ("#5AA9FF", "#2B7DE9", "#1558C0"),
    "ubuntu": ("#FF9558", "#E95420", "#B93A0E"),
    "windows": ("#5BBCFF", "#1683DC", "#0A5AAE"),
    "alpine": ("#6AD0F7", "#2B96C9", "#176C9C"),
    # Omarchy: Tokyo Night green (#9ECE6A) shading into its dark purple.
    "omarchy": ("#9ECE6A", "#6F9B3F", "#414868"),
    "arch": ("#4DC0F5", "#1793D1", "#0E6694"),
    "debian": ("#F55B8E", "#D70A53", "#9B073B"),
    "nixos": ("#7E9FE0", "#5277C3", "#365496"),
    "opensuse": ("#88C545", "#65A320", "#457A0F"),
    "mint": ("#81C35A", "#5FA439", "#3E751F"),
    "manjaro": ("#57C676", "#2FA952", "#1B7C37"),
    "kali": ("#5AA0FF", "#2673E8", "#1449A8"),
    "rhel": ("#F04848", "#CC0000", "#8F0000"),
    "freebsd": ("#DE5B57", "#AB2B28", "#751816"),
    # Haiku: golden leaf (#F1CB2B) with the pink accent (#D62B5F).
    "haiku": ("#F2CE4A", "#B8860B", "#C23A63"),
    "popos": ("#6FD6DE", "#2A8C99", "#175E68"),
    "elementary": ("#7FC0F2", "#3A7FC0", "#225A8C"),
    "zorin": ("#5CC8EE", "#0F7FA8", "#08516B"),
    "gentoo": ("#8E7DC4", "#54487A", "#332B4D"),
    "void": ("#5FC98A", "#24804A", "#124A2A"),
    "raspbian": ("#F06292", "#C51A4A", "#8A0F33"),
    "android": ("#6FE0A2", "#1F9E5A", "#0F6236"),
    "macos": ("#B8BEC9", "#6B7482", "#3F4652"),
    "chromeos": ("#7FA8FF", "#2F6BD6", "#1A418C"),
    "solaris": ("#E8A65C", "#B5651A", "#7A3F0B"),
    "linux": ("#DCB35C", "#C6861A", "#9C6914"),
    "generic": ("#9A9DBA", "#6E7194", "#4C4F6E"),
}

# Per-VM color tag palette: tag id -> (light hex, dark hex).
COLOR_TAG_COLORS: dict[str, tuple[str, str]] = {
    "indigo": ("#5B5BD6", "#8E8EFF"),
    "blue": ("#2B76CF", "#6FB1FF"),
    "teal": ("#14918F", "#3CC7C2"),
    "green": ("#1E8E5A", "#3ECF8E"),
    "amber": ("#C48212", "#E4AF47"),
    "orange": ("#D95B26", "#FF8B58"),
    "red": ("#C82E36", "#FF6B72"),
    "purple": ("#8E4EC6", "#BC8CFF"),
}


def color_tag_css(dark: bool) -> str:
    """The .tag-color-<id> rules, generated from COLOR_TAG_COLORS."""
    idx = 1 if dark else 0
    rules = []
    for tag, pair in COLOR_TAG_COLORS.items():
        rules.append(f"  .tag-color-{tag} {{\n    background-color: {pair[idx]};\n  }}")
    return "\n".join(rules)


def tile_css() -> str:
    """The .tile-<badge> rules, generated from TILE_GRADIENTS."""
    rules = []
    for badge, (top, mid, bottom) in TILE_GRADIENTS.items():
        rules.append(
            f"  .tile-{badge} {{\n"
            f"    background-color: {mid};\n"
            f"    background-image: linear-gradient(145deg, {top}, {mid} 52%, {bottom});\n"
            f"  }}"
        )
    return "\n".join(rules)


def reduced_motion_css() -> str:
    """The prefers-reduced-motion block, for GTK versions that can parse it.

    Media queries arrived in GTK 4.20 and prefers-reduced-motion in 4.22.
    Older releases reject the whole @media rule as unknown, so the block is
    omitted there instead of breaking the rest of the stylesheet.
    """
    if (Gtk.get_major_version(), Gtk.get_minor_version()) < (4, 22):
        return ""
    return """@media (prefers-reduced-motion: reduce) {
  .dot-running,
  .dot-paused,
  .dot-busy {
    animation: none;
  }

  button,
  row,
  .card,
  searchentry.sidebar-search,
  .snapshot-row,
  .step-dot {
    transition: none;
  }
}"""


def render_css(dark: bool, high_contrast: bool = False, accent: str | None = None) -> str:
    template_text = (
        resources.files("runciter.resources").joinpath("style.css.in").read_text(encoding="utf-8")
    )
    tokens = palette(dark, high_contrast, accent)
    return Template(template_text).substitute(
        {
            **tokens,
            **METRICS,
            "tile_css": tile_css(),
            "color_tag_css": color_tag_css(dark),
            "reduced_motion_css": reduced_motion_css(),
        }
    )


def current_palette() -> dict[str, str]:
    """Return the active token table (color scheme, accent and high contrast)."""
    manager = Adw.StyleManager.get_default()
    return palette(manager.get_dark(), manager.get_high_contrast(), system_accent(manager))


class ThemeLoader:
    """Owns the app CSS provider and keeps it in sync with the color scheme."""

    def __init__(self) -> None:
        register_bundled_fonts()
        self.provider = Gtk.CssProvider()
        self._listeners: list = []
        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, self.provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )
        style_manager = Adw.StyleManager.get_default()
        style_manager.connect("notify::dark", self._on_scheme_changed)
        style_manager.connect("notify::high-contrast", self._on_scheme_changed)
        if "accent-color" in {prop.name for prop in style_manager.list_properties()}:
            style_manager.connect("notify::accent-color", self._on_scheme_changed)
        self.apply(
            style_manager.get_dark(),
            style_manager.get_high_contrast(),
            system_accent(style_manager),
        )

    def subscribe(self, callback) -> None:
        self._listeners.append(callback)

    def _on_scheme_changed(self, manager: Adw.StyleManager, _pspec: object) -> None:
        dark = manager.get_dark()
        high_contrast = manager.get_high_contrast()
        accent = system_accent(manager)
        self.apply(dark, high_contrast, accent)
        active = palette(dark, high_contrast, accent)
        for callback in list(self._listeners):
            callback(active)

    def apply(self, dark: bool, high_contrast: bool = False, accent: str | None = None) -> None:
        self.provider.load_from_string(render_css(dark, high_contrast, accent))
