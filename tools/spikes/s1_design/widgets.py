"""Custom-drawn widgets for the Runciter S1 prototype (Cairo / Gsk)."""

from __future__ import annotations

import math
from collections.abc import Sequence

import gi

gi.require_version("Gtk", "4.0")
gi.require_foreign("cairo")

import cairo  # noqa: E402
from gi.repository import Gtk  # noqa: E402

RGBA = tuple[float, float, float, float]


def hex_rgba(value: str, alpha: float = 1.0) -> RGBA:
    value = value.lstrip("#")
    r, g, b = (int(value[i : i + 2], 16) / 255.0 for i in (0, 2, 4))
    return (r, g, b, alpha)


def rrect(cr: cairo.Context[cairo.Context], x: float, y: float, w: float, h: float, r: float) -> None:
    """Rounded rectangle path."""
    r = min(r, w / 2, h / 2)
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


def rounded_clip(cr: cairo.Context[cairo.Context], x: float, y: float, w: float, h: float, r: float) -> None:
    rrect(cr, x, y, w, h, r)
    cr.clip()


class Sparkline(Gtk.DrawingArea):
    """Smooth 1 Hz sparkline with gradient fill."""

    def __init__(
        self,
        points: Sequence[float],
        color: str,
        width: int = 132,
        height: int = 44,
        active: bool = True,
    ) -> None:
        super().__init__()
        self._points = list(points)
        self._rgba = hex_rgba(color)
        self._active = active
        self.set_content_width(width)
        self.set_content_height(height)
        self.set_hexpand(False)
        self.set_valign(Gtk.Align.CENTER)
        self.set_draw_func(self._draw)

    def _curve(
        self,
        cr: cairo.Context[cairo.Context],
        xs: Sequence[float],
        ys: Sequence[float],
    ) -> None:
        n = len(xs)
        cr.move_to(xs[0], ys[0])
        for i in range(n - 1):
            p0 = (xs[i - 1], ys[i - 1]) if i > 0 else (xs[i], ys[i])
            p1 = (xs[i], ys[i])
            p2 = (xs[i + 1], ys[i + 1])
            p3 = (xs[i + 2], ys[i + 2]) if i + 2 < n else p2
            c1 = (p1[0] + (p2[0] - p0[0]) / 6.0, p1[1] + (p2[1] - p0[1]) / 6.0)
            c2 = (p2[0] - (p3[0] - p1[0]) / 6.0, p2[1] - (p3[1] - p1[1]) / 6.0)
            cr.curve_to(c1[0], c1[1], c2[0], c2[1], p2[0], p2[1])

    def _draw(self, _area: Gtk.DrawingArea, cr: cairo.Context[cairo.Context], w: int, h: int) -> None:
        pts = self._points
        n = len(pts)
        if n < 2:
            return
        pad_x, pad_y = 5.0, 6.0
        lo, hi = min(pts), max(pts)
        if hi - lo < 1e-9:
            hi = lo + 1.0
        xs = [pad_x + i * (w - 2 * pad_x) / (n - 1) for i in range(n)]
        ys = [h - pad_y - (v - lo) / (hi - lo) * (h - 2 * pad_y) for v in pts]
        r, g, b, _ = self._rgba
        line_alpha = 1.0 if self._active else 0.55

        # gradient fill below the curve
        cr.save()
        self._curve(cr, xs, ys)
        cr.line_to(xs[-1], h)
        cr.line_to(xs[0], h)
        cr.close_path()
        grad = cairo.LinearGradient(0, pad_y, 0, h)
        grad.add_color_stop_rgba(0, r, g, b, 0.24 if self._active else 0.09)
        grad.add_color_stop_rgba(1, r, g, b, 0.0)
        cr.set_source(grad)
        cr.fill()
        cr.restore()

        # stroke
        cr.save()
        self._curve(cr, xs, ys)
        cr.set_line_width(1.8)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        cr.set_source_rgba(r, g, b, line_alpha)
        cr.stroke()
        cr.restore()

        # endpoint dot with halo
        cr.arc(xs[-1], ys[-1], 4.2, 0, 2 * math.pi)
        cr.set_source_rgba(r, g, b, 0.22 if self._active else 0.12)
        cr.fill()
        cr.arc(xs[-1], ys[-1], 2.3, 0, 2 * math.pi)
        cr.set_source_rgba(r, g, b, line_alpha)
        cr.fill()


class MeterBar(Gtk.DrawingArea):
    """Thin rounded usage bar."""

    def __init__(self, fraction: float, color: str, height: int = 6) -> None:
        super().__init__()
        self._fraction = max(0.0, min(1.0, fraction))
        self._rgba = hex_rgba(color)
        self._height = height
        self.set_content_height(height)
        self.set_hexpand(True)
        self.set_draw_func(self._draw)

    def _draw(self, _area: Gtk.DrawingArea, cr: cairo.Context[cairo.Context], w: int, h: int) -> None:
        r = h / 2.0
        cr.set_source_rgba(self._rgba[0], self._rgba[1], self._rgba[2], 0.16)
        rrect(cr, 0, 0, w, h, r)
        cr.fill()
        fill_w = max(h, w * self._fraction) if self._fraction > 0 else 0.0
        if fill_w > 0:
            cr.set_source_rgba(*self._rgba[:3], 1.0)
            rrect(cr, 0, 0, min(w, fill_w), h, r)
            cr.fill()


class ConsolePreview(Gtk.DrawingArea):
    """Stylised console preview (stand-in for a captured guest frame)."""

    def __init__(self, active: bool = True, accent: str = "#8A8AFF") -> None:
        super().__init__()
        self._active = active
        self._accent = hex_rgba(accent)
        self.set_content_height(156)
        self.set_content_width(300)
        self.set_hexpand(True)
        self.set_draw_func(self._draw)

    def _draw(self, _area: Gtk.DrawingArea, cr: cairo.Context[cairo.Context], w: int, h: int) -> None:
        W, H = float(w), float(h)
        cr.save()
        rounded_clip(cr, 0, 0, W, H, 10)

        # dark guest desktop background
        bg = cairo.LinearGradient(0, 0, W, H)
        bg.add_color_stop_rgb(0, 0.055, 0.075, 0.13)
        bg.add_color_stop_rgb(0.55, 0.09, 0.10, 0.18)
        bg.add_color_stop_rgb(1, 0.13, 0.09, 0.20)
        cr.set_source(bg)
        cr.paint()

        # soft ambient glows
        for cx, cy, rad, col in (
            (W * 0.16, H * 0.16, H * 0.75, (0.24, 0.42, 0.95)),
            (W * 0.88, H * 0.92, H * 0.85, (0.55, 0.32, 0.95)),
        ):
            glow = cairo.RadialGradient(cx, cy, 0, cx, cy, rad)
            glow.add_color_stop_rgba(0, col[0], col[1], col[2], 0.28)
            glow.add_color_stop_rgba(1, col[0], col[1], col[2], 0.0)
            cr.set_source(glow)
            cr.paint()

        # guest desktop top bar
        cr.set_source_rgba(1, 1, 1, 0.06)
        cr.rectangle(0, 0, W, H * 0.085)
        cr.fill()
        for i, cx in enumerate((W * 0.045, W * 0.045 + 11, W * 0.045 + 22)):
            cr.arc(cx, H * 0.0425, 2.2, 0, 2 * math.pi)
            cr.set_source_rgba(1, 1, 1, 0.32 - i * 0.06)
            cr.fill()

        # centered terminal window
        tw, th = W * 0.72, H * 0.68
        tx, ty = (W - tw) / 2, H * 0.19
        # window shadow
        cr.set_source_rgba(0, 0, 0, 0.35)
        rrect(cr, tx + 2, ty + 5, tw, th, 9)
        cr.fill()
        # window body
        cr.set_source_rgba(0.035, 0.045, 0.075, 0.94)
        rrect(cr, tx, ty, tw, th, 9)
        cr.fill_preserve()
        cr.set_source_rgba(1, 1, 1, 0.10)
        cr.set_line_width(1.0)
        cr.stroke()
        # title bar
        cr.save()
        rrect(cr, tx, ty, tw, th, 9)
        cr.clip()
        cr.set_source_rgba(1, 1, 1, 0.055)
        cr.rectangle(tx, ty, tw, 20)
        cr.fill()
        cr.restore()
        for i, col in enumerate(((0.96, 0.42, 0.40), (0.96, 0.74, 0.30), (0.37, 0.80, 0.48))):
            cr.arc(tx + 12 + i * 10, ty + 10, 3.0, 0, 2 * math.pi)
            cr.set_source_rgba(*col, 0.85 if self._active else 0.45)
            cr.fill()

        # terminal text lines
        lines = [
            (0.58, 0.72, 0.98, 0.34),
            (0.42, 0.84, 0.65, 0.56),
            (0.68, 0.68, 0.82, 0.22),
            (0.34, 0.86, 0.58, 0.46),
            (0.50, 0.72, 0.98, 0.30),
            (0.26, 0.78, 0.62, 0.14),
        ]
        line_h = th * 0.105
        y = ty + 36
        for idx, (frac, r, g, b) in enumerate(lines):
            cr.set_source_rgba(r, g, b, 0.72 if self._active else 0.34)
            rrect(cr, tx + 16, y, (tw - 32) * frac, 5.0, 2.5)
            cr.fill()
            y += line_h
            if y > ty + th - 16:
                break
        # prompt block + cursor
        if y <= ty + th - 12:
            cr.set_source_rgba(*self._accent[:3], 0.95 if self._active else 0.5)
            rrect(cr, tx + 16, y, 7.0, 9.0, 1.5)
            cr.fill()
            cr.set_source_rgba(1, 1, 1, 0.55 if self._active else 0.25)
            rrect(cr, tx + 27, y + 1.5, 24.0, 6.0, 2.0)
            cr.fill()

        if not self._active:
            # dim + pause glyph overlay for paused/stopped previews
            cr.set_source_rgba(0.03, 0.04, 0.07, 0.42)
            cr.paint()
            cx, cy, rad = W / 2, H / 2, 17.0
            cr.arc(cx, cy, rad, 0, 2 * math.pi)
            cr.set_source_rgba(1, 1, 1, 0.14)
            cr.fill()
            cr.set_source_rgba(1, 1, 1, 0.80)
            rrect(cr, cx - 6.5, cy - 7, 4.4, 14, 1.6)
            cr.fill()
            rrect(cr, cx + 2.1, cy - 7, 4.4, 14, 1.6)
            cr.fill()

        cr.restore()
