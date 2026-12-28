"""Cairo sparkline and meter widgets (no GTK theme dependency)."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_foreign("cairo")

import cairo  # noqa: E402
from gi.repository import Adw, Gtk  # noqa: E402

RGBA = tuple[float, float, float, float]


def _animations_enabled(widget: Gtk.Widget) -> bool:
    """Only animate mapped widgets, and honor the desktop's animation setting."""
    if not widget.get_mapped():
        return False
    settings = Gtk.Settings.get_default()
    return settings is None or bool(settings.get_property("gtk-enable-animations"))


def _tween(
    widget: Gtk.Widget,
    start: float,
    end: float,
    duration: int,
    callback: Callable[[float], None],
) -> Adw.TimedAnimation:
    """Run an eased value tween; the animation stays referenced by the caller."""
    animation = Adw.TimedAnimation(
        widget=widget,
        value_from=start,
        value_to=end,
        duration=duration,
        easing=Adw.Easing.EASE_OUT_CUBIC,
    )
    animation.connect("notify::value", lambda anim, _pspec: callback(float(anim.get_value())))
    animation.connect("done", lambda anim: callback(float(anim.get_value())))
    animation.play()
    return animation


def hex_rgba(value: str, alpha: float = 1.0) -> RGBA:
    value = value.lstrip("#")
    r, g, b = (int(value[i : i + 2], 16) / 255.0 for i in (0, 2, 4))
    return (r, g, b, alpha)


def rrect(cr: cairo.Context, x: float, y: float, w: float, h: float, r: float) -> None:
    r = min(r, w / 2, h / 2)
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


class Sparkline(Gtk.DrawingArea):
    """Smooth sparkline with a gradient fill."""

    def __init__(
        self,
        points: Sequence[float] | None = None,
        color: str = "#5B5BD6",
        width: int = 132,
        height: int = 44,
        active: bool = True,
    ) -> None:
        super().__init__()
        self._points = list(points or [0.0] * 12)
        self._target_points = list(self._points)
        self._from_points = list(self._points)
        self._animation: Adw.TimedAnimation | None = None
        self._rgba = hex_rgba(color)
        self._active = active
        self.set_content_width(width)
        self.set_content_height(height)
        self.set_hexpand(False)
        self.set_valign(Gtk.Align.CENTER)
        # Decorative: the numeric value is shown as text next to it.
        self.set_accessible_role(Gtk.AccessibleRole.PRESENTATION)
        self.set_draw_func(self._draw)
        # A running animation must not tick after its widget leaves the screen.
        self.connect("unmap", self._stop_animation)

    def _stop_animation(self, *_args: object) -> None:
        if self._animation is not None:
            self._animation.pause()
            self._animation = None

    def set_points(self, points: Sequence[float]) -> None:
        target = list(points)
        if not _animations_enabled(self) or len(target) != len(self._points):
            self._stop_animation()
            self._points = target
            self._target_points = list(target)
            self.queue_draw()
            return
        # Tween from whatever is currently drawn to the new sample so rapid
        # updates chain smoothly instead of fighting each other.
        self._from_points = list(self._points)
        self._target_points = target
        self._stop_animation()
        anim = _tween(self, 0.0, 1.0, 180, self._on_animation)
        anim.connect(
            "done", lambda a: setattr(self, "_animation", None) if self._animation is a else None
        )
        self._animation = anim

    def _on_animation(self, progress: float) -> None:
        self._points = [
            start + (end - start) * progress
            for start, end in zip(self._from_points, self._target_points, strict=True)
        ]
        self.queue_draw()

    def set_color(self, color: str) -> None:
        self._rgba = hex_rgba(color)
        self.queue_draw()

    def set_active(self, active: bool) -> None:
        self._active = active
        self.queue_draw()

    def _curve(self, cr: cairo.Context, xs: Sequence[float], ys: Sequence[float]) -> None:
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

    def _draw(self, _area: Gtk.DrawingArea, cr: cairo.Context, w: int, h: int) -> None:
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

        cr.save()
        self._curve(cr, xs, ys)
        cr.set_line_width(1.8)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        cr.set_source_rgba(r, g, b, line_alpha)
        cr.stroke()
        cr.restore()

        cr.arc(xs[-1], ys[-1], 4.2, 0, 2 * math.pi)
        cr.set_source_rgba(r, g, b, 0.22 if self._active else 0.12)
        cr.fill()
        cr.arc(xs[-1], ys[-1], 2.3, 0, 2 * math.pi)
        cr.set_source_rgba(r, g, b, line_alpha)
        cr.fill()


class MeterBar(Gtk.DrawingArea):
    """Thin rounded usage bar."""

    def __init__(self, fraction: float = 0.0, color: str = "#5B5BD6", height: int = 6) -> None:
        super().__init__()
        self._fraction = max(0.0, min(1.0, fraction))
        self._displayed = self._fraction
        self._animation: Adw.TimedAnimation | None = None
        self._rgba = hex_rgba(color)
        self.set_content_height(height)
        self.set_hexpand(True)
        self.set_accessible_role(Gtk.AccessibleRole.PRESENTATION)
        self.set_draw_func(self._draw)
        self.connect("unmap", self._stop_animation)

    def _stop_animation(self, *_args: object) -> None:
        if self._animation is not None:
            self._animation.pause()
            self._animation = None

    def set_fraction(self, fraction: float) -> None:
        target = max(0.0, min(1.0, fraction))
        self._fraction = target
        if not _animations_enabled(self) or abs(target - self._displayed) < 1e-4:
            self._stop_animation()
            self._displayed = target
            self.queue_draw()
            return
        self._stop_animation()
        anim = _tween(self, self._displayed, target, 220, self._on_animation)
        anim.connect(
            "done", lambda a: setattr(self, "_animation", None) if self._animation is a else None
        )
        self._animation = anim

    def _on_animation(self, value: float) -> None:
        self._displayed = float(value)
        self.queue_draw()

    def set_color(self, color: str) -> None:
        self._rgba = hex_rgba(color)
        self.queue_draw()

    def _draw(self, _area: Gtk.DrawingArea, cr: cairo.Context, w: int, h: int) -> None:
        r = h / 2.0
        cr.set_source_rgba(self._rgba[0], self._rgba[1], self._rgba[2], 0.16)
        rrect(cr, 0, 0, w, h, r)
        cr.fill()
        if self._displayed > 0:
            cr.set_source_rgba(*self._rgba[:3], 1.0)
            rrect(cr, 0, 0, max(h, w * self._displayed), h, r)
            cr.fill()
