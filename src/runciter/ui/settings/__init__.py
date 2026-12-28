"""Pages of the VM settings dialog (one Adw.PreferencesPage per category)."""

from __future__ import annotations

from runciter.ui.settings.base import SettingsPage
from runciter.ui.settings.display import DisplayPage
from runciter.ui.settings.drives import (
    DrivesPage,
    _format_compact_progress,
    _format_move_progress,
)
from runciter.ui.settings.general import GeneralPage
from runciter.ui.settings.logs import LogsPage
from runciter.ui.settings.network import NetworkPage
from runciter.ui.settings.sharing import SharingPage
from runciter.ui.settings.snapshots import SnapshotsPage
from runciter.ui.settings.system import SystemPage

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
