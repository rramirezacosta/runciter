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

    def __init__(self, width: int = 196, height: int = 124) -> None:
        super().__init__()
        self.set_content_width(width)
        self.set_content_height(height)
        self.set_halign(Gtk.Align.CENTER)
        self.set_accessible_role(Gtk.AccessibleRole.PRESENTATION)
        self.set_draw_func(self._draw)

    def _draw(self, _area: Gtk.DrawingArea, cr: cairo.Context, w: int, h: int) -> None:
        if self.get_direction() == Gtk.TextDirection.RTL:
            # Mirror the whole composition in right-to-left layouts.
            cr.save()
            cr.translate(w, 0)
            cr.scale(-1, 1)
            self._paint(cr, w, h)
            cr.restore()
        else:
            self._paint(cr, w, h)

    def _paint(self, cr: cairo.Context, w: int, h: int) -> None:
        palette = current_palette()
        accent = palette["accent"]
        accent_press = palette["accent_press"]
        accent_fg = palette["accent_fg"]
        success = palette["success"]
        card = palette["card"]

        def fill(
            color: str, alpha: float, x: float, y: float, rw: float, rh: float, r: float
        ) -> None:
            cr.set_source_rgba(*hex_rgba(color, alpha))
            rrect(cr, x, y, rw, rh, r)
            cr.fill()

        # Center the 176x116 composition cleanly within (w, h).
        ox = (w - 176) / 2.0
        oy = (h - 116) / 2.0

        # Two cards peeking out symmetrically behind the main window.
        fill(accent, 0.10, ox + 20, oy + 0, 136, 86, 13)
        fill(accent, 0.17, ox + 10, oy + 10, 156, 90, 14)

        # Front window with an accent gradient and a card-colored title bar.
        x, y, fw, fh = ox + 0, oy + 20, 176, 94
        grad = cairo.LinearGradient(x, y, x + fw, y + fh)
        grad.add_color_stop_rgba(0, *hex_rgba(accent, 1.0))
        grad.add_color_stop_rgba(1, *hex_rgba(accent_press, 1.0))
        cr.set_source(grad)
        rrect(cr, x, y, fw, fh, 15)
        cr.fill()

        cr.set_source_rgba(*hex_rgba(card, 0.96))
        rrect(cr, x + 8, y + 8, fw - 16, 17, 7)
        cr.fill()
        for index in range(3):
            cr.set_source_rgba(*hex_rgba(accent, 0.60 - index * 0.14))
            cr.arc(x + 19 + index * 9, y + 16.5, 2.4, 0, 2 * math.pi)
            cr.fill()

        # Play glyph in accent_fg for crisp contrast in both light and dark themes.
        cx, cy, size = x + fw / 2.0, y + 51, 13.5
        cr.set_source_rgba(*hex_rgba(accent_fg, 0.95))
        cr.move_to(cx - size * 0.42, cy - size * 0.68)
        cr.line_to(cx + size * 0.72, cy)
        cr.line_to(cx - size * 0.42, cy + size * 0.68)
        cr.close_path()
        cr.fill()

        # Subtle terminal/progress bars on the bottom-left, well clear of the status dot.
        cr.set_source_rgba(*hex_rgba(accent_fg, 0.40))
        rrect(cr, x + 16, y + 76, 68, 4, 2)
        cr.fill()
        cr.set_source_rgba(*hex_rgba(accent_fg, 0.22))
        rrect(cr, x + 90, y + 76, 28, 4, 2)
        cr.fill()

        # Live status dot on the bottom-right.
        dot_x, dot_y = x + fw - 18, y + 78
        cr.set_source_rgba(*hex_rgba(success, 0.30))
        cr.arc(dot_x, dot_y, 7.5, 0, 2 * math.pi)
        cr.fill()
        cr.set_source_rgba(*hex_rgba(success, 1.0))
        cr.arc(dot_x, dot_y, 3.6, 0, 2 * math.pi)
        cr.fill()
