"""Empty-state illustration drawn with Cairo, in the app's accent colors."""

from __future__ import annotations

import math

import gi

gi.require_version("Gtk", "4.0")
gi.require_foreign("cairo")

import cairo  # noqa: E402
from gi.repository import Gtk  # noqa: E402

from runciter.ui.theme import current_palette  # noqa: E402
from runciter.ui.widgets.sparkline import hex_rgba, rrect  # noqa: E402


class EmptyStateIllustration(Gtk.DrawingArea):
    """Stacked VM windows with a play glyph; recolors with the active theme."""

    def __init__(self, width: int = 200, height: int = 132) -> None:
        super().__init__()
        self.set_content_width(width)
        self.set_content_height(height)
        self.set_draw_func(self._draw)

    def _draw(self, _area: Gtk.DrawingArea, cr: cairo.Context, w: int, h: int) -> None:
        palette = current_palette()
        accent = palette["accent"]
        accent_press = palette["accent_press"]
        success = palette["success"]
        card = palette["card"]

        def fill(
            color: str, alpha: float, x: float, y: float, rw: float, rh: float, r: float
        ) -> None:
            cr.set_source_rgba(*hex_rgba(color, alpha))
            rrect(cr, x, y, rw, rh, r)
            cr.fill()

        # Two cards peeking out behind the main window.
        fill(accent, 0.10, 34, 4, 152, 96, 14)
        fill(accent, 0.17, 20, 16, 156, 98, 14)

        # Front window with an accent gradient and a card-colored title bar.
        x, y, fw, fh = 6, 30, 162, 98
        grad = cairo.LinearGradient(x, y, x + fw, y + fh)
        grad.add_color_stop_rgba(0, *hex_rgba(accent, 1.0))
        grad.add_color_stop_rgba(1, *hex_rgba(accent_press, 1.0))
        cr.set_source(grad)
        rrect(cr, x, y, fw, fh, 16)
        cr.fill()

        cr.set_source_rgba(*hex_rgba(card, 0.96))
        rrect(cr, x + 8, y + 8, fw - 16, 18, 8)
        cr.fill()
        for index in range(3):
            cr.set_source_rgba(*hex_rgba(accent, 0.55 - index * 0.12))
            cr.arc(x + 20 + index * 10, y + 17, 2.6, 0, 2 * math.pi)
            cr.fill()

        # Play glyph.
        cx, cy, size = x + fw / 2, y + 56, 15
        cr.set_source_rgba(1, 1, 1, 0.96)
        cr.move_to(cx - size * 0.45, cy - size * 0.7)
        cr.line_to(cx + size * 0.75, cy)
        cr.line_to(cx - size * 0.45, cy + size * 0.7)
        cr.close_path()
        cr.fill()

        # Progress line and a live status dot.
        cr.set_source_rgba(1, 1, 1, 0.42)
        rrect(cr, x + 20, y + 78, 78, 4, 2)
        cr.fill()
        cr.set_source_rgba(1, 1, 1, 0.24)
        rrect(cr, x + 104, y + 78, 34, 4, 2)
        cr.fill()

        dot_x, dot_y = x + fw - 18, y + fh - 16
        cr.set_source_rgba(*hex_rgba(success, 0.28))
        cr.arc(dot_x, dot_y, 7, 0, 2 * math.pi)
        cr.fill()
        cr.set_source_rgba(*hex_rgba(success, 1.0))
        cr.arc(dot_x, dot_y, 3.6, 0, 2 * math.pi)
        cr.fill()
