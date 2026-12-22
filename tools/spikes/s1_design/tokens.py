"""Design tokens for the S1 static prototype (light + dark palettes).

In the app this lives in `runciter/ui/theme.py`; for the spike it is
self-contained so the prototype can be run without installing the package.
"""

from __future__ import annotations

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
    "faint": "#989BAA",
    "accent": "#5B5BD6",
    "accent_hover": "#4C4CC4",
    "accent_press": "#4040B0",
    "accent_fg": "#FFFFFF",
    "accent_soft": "rgba(91, 91, 214, 0.11)",
    "success": "#1E9C69",
    "success_soft": "rgba(30, 156, 105, 0.13)",
    "warning": "#B77B14",
    "warning_soft": "rgba(183, 123, 20, 0.14)",
    "danger": "#D23B43",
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
    "faint": "#6D7184",
    "accent": "#8A8AFF",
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
}

PALETTES = {"light": LIGHT, "dark": DARK}

# Guest tile gradients: (top-left, mid, bottom-right) shared across themes.
TILE_GRADIENTS = {
    "fedora": ("#5AA9FF", "#2B7DE9", "#1558C0"),
    "ubuntu": ("#FF9558", "#E95420", "#B93A0E"),
    "windows": ("#5BBCFF", "#1683DC", "#0A5AAE"),
    "alpine": ("#6AD0F7", "#2B96C9", "#176C9C"),
    "generic": ("#9A9DBA", "#6E7194", "#4C4F6E"),
}
