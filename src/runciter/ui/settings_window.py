"""Settings dialog: categories, instant apply, stopped-only editing.

Extends the Phase 2 edit dialog into the Phase 5 settings surface. Pages live
in `settings_pages.py`; every change is validated and saved immediately.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw  # noqa: E402

from runciter.core.events import StateChanged, VmState  # noqa: E402
from runciter.core.models import ValidationError, VmConfig  # noqa: E402
from runciter.i18n import _  # noqa: E402
from runciter.ui.settings_pages import (  # noqa: E402
    DisplayPage,
    DrivesPage,
    GeneralPage,
    LogsPage,
    NetworkPage,
    SharingPage,
    SnapshotsPage,
    SystemPage,
)

if TYPE_CHECKING:
    from runciter.ui.main_window import MainWindow

_LOCKED_STATES = (
    VmState.RUNNING,
    VmState.PAUSED,
    VmState.STARTING,
    VmState.STOPPING,
    VmState.HIBERNATED,
)

log = logging.getLogger(__name__)


class SettingsDialog(Adw.PreferencesDialog):
    """Full VM settings with a page per category."""

    __gtype_name__ = "RunciterSettingsDialog"

    def __init__(self, window: MainWindow, vm: VmConfig, initial_page: str | None = None) -> None:
        super().__init__()
        self.window = window
        self.store = window.store
        self.bridge = window.bridge
        self.vm = vm
        state = window.states.get(vm.id)
        self.running = state in _LOCKED_STATES
        self.live = state == VmState.RUNNING
        self.hibernated = state == VmState.HIBERNATED
        self._closed = False
        self.set_title(_("Settings · {}").format(vm.name))

        self._pages: list = []
        self._pages_by_name: dict[str, Adw.PreferencesPage] = {}
        for name, page_class in (
            ("general", GeneralPage),
            ("system", SystemPage),
            ("drives", DrivesPage),
            ("sharing", SharingPage),
            ("network", NetworkPage),
            ("display", DisplayPage),
            ("snapshots", SnapshotsPage),
            ("logs", LogsPage),
        ):
            page = page_class(self)
            self._pages.append(page)
            self._pages_by_name[name] = page
            self.add(page)
        if initial_page is not None and initial_page in self._pages_by_name:
            self.set_visible_page(self._pages_by_name[initial_page])

        window.bridge.subscribe(self._on_engine_event)
        self.connect("closed", self._on_closed)

    def _on_closed(self, *_args) -> None:
        self._closed = True
        self.bridge.unsubscribe(self._on_engine_event)

    # -- helpers used by the pages ------------------------------------

    def save(self) -> bool:
        """Validate and persist the current VM config."""
        try:
            self.store.save(self.vm)
        except ValidationError as exc:
            self.show_error(str(exc))
            return False
        except OSError as exc:
            self.show_error(_("Could not save: {}").format(exc))
            return False
        for page in self._pages:
            clear_err = getattr(page, "clear_error", None)
            if clear_err is not None:
                clear_err()
        self.window.refresh_vm(self.vm.id)
        return True

    def show_error(self, message: str) -> None:
        log.error("Settings [%s]: %s", self.vm.name, message)
        for page in self._pages:
            show_err = getattr(page, "show_error", None)
            if show_err is not None:
                show_err(message)
        toast = Adw.Toast(title=message)
        toast.set_use_markup(False)
        self.add_toast(toast)

    def update_lock(self) -> None:
        for page in self._pages:
            page.update_lock()

    def _on_engine_event(self, event: object) -> None:
        if self._closed or not isinstance(event, StateChanged) or event.vm_id != self.vm.id:
            return
        running = event.state in _LOCKED_STATES
        live = event.state == VmState.RUNNING
        hibernated = event.state == VmState.HIBERNATED
        if running != self.running or live != self.live or hibernated != self.hibernated:
            self.running = running
            self.live = live
            self.hibernated = hibernated
            self.update_lock()
