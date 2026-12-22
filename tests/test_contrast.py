"""WCAG contrast checks for the design tokens.

Text tokens must reach 4.5:1 on the surfaces they are used on (small UI text),
and the guest tile glyphs need 3:1 against their gradient (non-text contrast).
"""

from __future__ import annotations

import re

import pytest

from runciter.ui.theme import (
    ACCENT_COLORS,
    DARK,
    HIGH_CONTRAST_DARK,
    HIGH_CONTRAST_LIGHT,
    LIGHT,
    TILE_GRADIENTS,
    palette,
)

_RGBA = re.compile(r"rgba?\(([^)]+)\)")


def _rgb(color: str) -> tuple[float, float, float, float]:
    """Parse '#RRGGBB' or 'rgba(r, g, b, a)' into 0-1 floats."""
    match = _RGBA.match(color)
    if match:
        parts = [p.strip() for p in match.group(1).split(",")]
        r, g, b = (float(p) / 255 for p in parts[:3])
        a = float(parts[3]) if len(parts) > 3 else 1.0
        return (r, g, b, a)
    value = color.lstrip("#")
    r, g, b = (int(value[i : i + 2], 16) / 255 for i in (0, 2, 4))
    return (r, g, b, 1.0)


def _over(fg: str, bg: str) -> tuple[float, float, float]:
    """Composite `fg` (possibly translucent) over opaque `bg`."""
    fr, fg_, fb, fa = _rgb(fg)
    br, bg_, bb, _ = _rgb(bg)
    return (
        fr * fa + br * (1 - fa),
        fg_ * fa + bg_ * (1 - fa),
        fb * fa + bb * (1 - fa),
    )


def _luminance(rgb: tuple[float, ...]) -> float:
    def linear(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (linear(c) for c in rgb[:3])
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(fg: str, bg: str) -> float:
    fg_rgb = _over(fg, bg) if _rgb(fg)[3] < 1 else _rgb(fg)
    la, lb = sorted((_luminance(fg_rgb), _luminance(_rgb(bg))), reverse=True)
    return (la + 0.05) / (lb + 0.05)


@pytest.mark.parametrize("palette", [LIGHT, DARK], ids=["light", "dark"])
@pytest.mark.parametrize("surface", ["window", "card", "sidebar"])
def test_text_tokens_on_surfaces(palette: dict[str, str], surface: str) -> None:
    for token in ("text", "muted", "faint"):
        ratio = contrast(palette[token], palette[surface])
        assert ratio >= 4.5, f"{token} on {surface}: {ratio:.2f}"


@pytest.mark.parametrize("palette", [LIGHT, DARK], ids=["light", "dark"])
def test_pill_text_on_soft_backgrounds(palette: dict[str, str]) -> None:
    for name in ("success", "warning", "danger", "accent"):
        background = palette["card"]
        soft = palette[f"{name}_soft"]
        # The soft tint is drawn over the card background.
        composite = "rgb({}, {}, {})".format(*(round(c * 255) for c in _over(soft, background)))
        ratio = contrast(palette[name], composite)
        assert ratio >= 4.5, f"{name} on {name}_soft: {ratio:.2f}"


@pytest.mark.parametrize("palette", [LIGHT, DARK], ids=["light", "dark"])
def test_text_on_input_background(palette: dict[str, str]) -> None:
    background = "rgb({}, {}, {})".format(
        *(round(c * 255) for c in _over(palette["input_bg"], palette["window"]))
    )
    for token in ("text", "muted"):
        ratio = contrast(palette[token], background)
        assert ratio >= 4.5, f"{token} on input_bg: {ratio:.2f}"
    assert contrast(palette["accent_fg"], palette["accent"]) >= 4.5


@pytest.mark.parametrize("accent", sorted(ACCENT_COLORS))
@pytest.mark.parametrize("dark", [False, True], ids=["light", "dark"])
def test_system_accents_keep_text_contrast(accent: str, dark: bool) -> None:
    tokens = palette(dark, accent=accent)
    for background in ("accent", "accent_hover", "accent_press"):
        ratio = contrast(tokens["accent_fg"], tokens[background])
        assert ratio >= 4.5, f"{accent} fg on {background}: {ratio:.2f}"
    for surface in ("window", "card", "sidebar"):
        ratio = contrast(tokens["accent"], tokens[surface])
        assert ratio >= 4.5, f"{accent} on {surface}: {ratio:.2f}"
    composite = "rgb({}, {}, {})".format(
        *(round(c * 255) for c in _over(tokens["accent_soft"], tokens["card"]))
    )
    ratio = contrast(tokens["accent"], composite)
    assert ratio >= 4.5, f"{accent} on accent_soft: {ratio:.2f}"


def test_guest_tile_glyphs_have_non_text_contrast() -> None:
    for badge, (_top, mid, _bottom) in TILE_GRADIENTS.items():
        ratio = contrast(LIGHT["tile_fg"], mid)
        assert ratio >= 3.0, f"tile {badge}: {ratio:.2f}"


@pytest.mark.parametrize(
    ("base", "overrides"),
    [(LIGHT, HIGH_CONTRAST_LIGHT), (DARK, HIGH_CONTRAST_DARK)],
    ids=["light", "dark"],
)
@pytest.mark.parametrize("surface", ["window", "card", "sidebar"])
def test_high_contrast_text_tokens_reach_aaa(
    base: dict[str, str], overrides: dict[str, str], surface: str
) -> None:
    tokens = palette(dark=base is DARK, high_contrast=True)
    for token in ("text", "muted", "faint"):
        ratio = contrast(tokens[token], tokens[surface])
        assert ratio >= 7.0, f"HC {token} on {surface}: {ratio:.2f}"


def test_high_contrast_overrides_are_known_tokens() -> None:
    assert set(HIGH_CONTRAST_LIGHT) <= set(LIGHT)
    assert set(HIGH_CONTRAST_DARK) <= set(DARK)
