"""Compatibility re-exports for the modularized `runciter.ui.settings` package."""

from __future__ import annotations

from runciter.ui.settings import (
    DisplayPage,
    DrivesPage,
    GeneralPage,
    LogsPage,
    NetworkPage,
    SettingsPage,
    SharingPage,
    SnapshotsPage,
    SystemPage,
    _format_compact_progress,
    _format_move_progress,
)

__all__ = [
    "DisplayPage",
    "DrivesPage",
    "GeneralPage",
    "LogsPage",
    "NetworkPage",
    "SettingsPage",
    "SharingPage",
    "SnapshotsPage",
    "SystemPage",
    "_format_compact_progress",
    "_format_move_progress",
]
