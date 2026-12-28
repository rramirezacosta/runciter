"""Reusable VM console widget: the guest screen via libmks (QEMU D-Bus display)."""

from __future__ import annotations

from runciter.ui.console_view.helpers import (
    _MKS_ERROR,
    Mks,
    _animations_enabled,
    _first_line,
    _save_texture_png,
    build_send_key_button,
    grab_hint,
    send_key_combos,
)
from runciter.ui.console_view.view import ConsoleView

__all__ = [
    "ConsoleView",
    "Mks",
    "_MKS_ERROR",
    "_animations_enabled",
    "_first_line",
    "_save_texture_png",
    "build_send_key_button",
    "grab_hint",
    "send_key_combos",
]
