"""Stat card with a value, subtitle and optional sparkline/meter."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import Gtk  # noqa: E402

from runciter.ui.widgets.common import label  # noqa: E402
from runciter.ui.widgets.sparkline import MeterBar, Sparkline  # noqa: E402

HISTORY = 12


class StatCard(Gtk.Box):
    """A card showing one live metric."""

    def __init__(
        self,
        caption: str,
        color: str,
        *,
        spark: bool = True,
        meter: bool = False,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=9)
        self.add_css_class("card")
        self.set_hexpand(True)
        self._color = color
        self._history = [0.0] * HISTORY

        self._header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._header.set_valign(Gtk.Align.CENTER)
        caption_lbl = label(caption.upper(), "stat-caption")
        caption_lbl.set_hexpand(True)
        self._header.append(caption_lbl)
        self._header_action: Gtk.Widget | None = None
        self.append(self._header)

        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        body.set_valign(Gtk.Align.CENTER)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text.set_hexpand(True)
        self.value_label = label("", "stat-value")
        self.sub_label = label("", "stat-sub")
        text.append(self.value_label)
        text.append(self.sub_label)
        body.append(text)

        self.spark: Sparkline | None = None
        self.meter: MeterBar | None = None
        if spark:
            self.spark = Sparkline(self._history, color, active=False)
            body.append(self.spark)
        self.append(body)
        if meter:
            self.meter = MeterBar(0.0, color)
            self.append(self.meter)

    def update(self, value: str, sub: str, *, active: bool = True) -> None:
        self.value_label.set_text(value)
        self.sub_label.set_text(sub)
        if self.spark is not None:
            self.spark.set_active(active)
            self.spark.set_visible(active)
        if active:
            self.remove_css_class("card-idle")
        else:
            self.add_css_class("card-idle")

    def set_color(self, color: str) -> None:
        self._color = color
        if self.spark is not None:
            self.spark.set_color(color)
        if self.meter is not None:
            self.meter.set_color(color)

    def push(self, sample: float) -> None:
        self._history = self._history[1:] + [sample]
        if self.spark is not None:
            self.spark.set_points(self._history)

    def push_fraction(self, fraction: float) -> None:
        if self.meter is not None:
            self.meter.set_fraction(fraction)

    def set_header_action(self, widget: Gtk.Widget | None) -> None:
        if self._header_action is not None:
            self._header.remove(self._header_action)
            self._header_action = None
        if widget is not None:
            self._header.append(widget)
            self._header_action = widget

    def reset(self) -> None:
        self._history = [0.0] * HISTORY
        if self.spark is not None:
            self.spark.set_points(self._history)
            self.spark.set_active(False)
            self.spark.set_visible(False)
