"""Detail pane: hero, action cluster, live stat cards, snapshots and logs."""

from __future__ import annotations

from runciter.ui.detail_pane.hero import _format_uptime, _state_title
from runciter.ui.detail_pane.view import VmDetail

__all__ = ["VmDetail", "_format_uptime", "_state_title"]
