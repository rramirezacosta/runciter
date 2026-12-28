"""Main window sidebar list: reconciliation, engine events, sort, and search."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import Gio, GLib, Gtk  # noqa: E402

from runciter.core import os_detect  # noqa: E402
from runciter.core.events import (  # noqa: E402
    ErrorEvent,
    Event,
    LogLine,
    OsDetected,
    StateChanged,
    StatsTick,
    VmState,
)
from runciter.core.models import VmConfig, utc_now  # noqa: E402
from runciter.i18n import _, ngettext  # noqa: E402
from runciter.ui.main_window.dialogs import _RUNNING_STATES, _first_line  # noqa: E402
from runciter.ui.widgets import VmRow, label  # noqa: E402


class WindowSidebarMixin:
    """VM library sidebar population, sorting, filtering, selection, and events."""

    def _reconcile(self) -> None:
        manager = self.bridge.manager
        if manager is None:
            return
        self.bridge.submit(
            manager.reconcile(),
            on_done=self._on_reconciled,
            on_error=lambda exc: self._error_toast(
                _("Could not restore running VMs: {}").format(_first_line(exc)), exc
            ),
        )

    def _on_reconciled(self, attached: list[str]) -> None:
        # attach() publishes StateChanged events, and the bridge delivers them
        # to _apply_state: nothing is read from the engine thread here.
        if attached:
            self._toast(
                ngettext(
                    "Re-attached to {} running VM",
                    "Re-attached to {} running VMs",
                    len(attached),
                ).format(len(attached))
            )

    def _on_engine_event(self, event: Event) -> None:
        if isinstance(event, StateChanged):
            self._apply_state(event.vm_id, event.state, event.detail)
            if event.state == VmState.ERROR:
                row = self.rows.get(event.vm_id)
                name = row.vm.name if row is not None else _("VM")
                detail_line = (
                    event.detail.strip().splitlines()[0] if event.detail.strip() else _("error")
                )
                self._toast(f"{name}: {detail_line}")
        elif isinstance(event, StatsTick):
            self._last_stats[event.vm_id] = event
            if event.vm_id == self.selected_id and self._mode == "detail" and self.is_visible():
                self.detail.update_stats(event)
        elif isinstance(event, ErrorEvent):
            self._surface_error(event)
        elif isinstance(event, OsDetected):
            self._apply_os_detected(event.vm_id, event.os_hint, event.version)
        elif isinstance(event, LogLine) and event.vm_id == self.selected_id:
            self.detail.append_log(event.line)

    def _apply_state(self, vm_id: str, state: VmState, detail: str = "") -> None:
        self.states[vm_id] = state
        if state in (VmState.STOPPED, VmState.ERROR, VmState.HIBERNATED):
            self._last_stats.pop(vm_id, None)
        row = self.rows.get(vm_id)
        if row is not None:
            row.set_state(state, detail)
        if state in (VmState.STOPPED, VmState.HIBERNATED):
            self._close_popout_console(vm_id)
        if state in (VmState.STOPPED, VmState.ERROR, VmState.HIBERNATED) and (
            self._mode != "console" or self.selected_id != vm_id
        ):
            self._dispose_console_view(vm_id)
        if vm_id == self.selected_id:
            self.detail.update_state(state, detail)
        if state == VmState.RUNNING:
            self._schedule_os_detect(vm_id)
        self._invalidate_rows()

    def _invalidate_rows(self) -> None:
        """Recompute the cached running flag, then resort and rebuild headers once.

        `_update_row_header` runs per row, so recomputing the running flag
        there would make every invalidation quadratic in the VM count.
        """
        self._any_running = any(state in _RUNNING_STATES for state in self.states.values())
        self.listbox.invalidate_sort()
        self.listbox.invalidate_headers()

    # -- VM list ---------------------------------------------------------

    def reload_vms(self) -> None:
        vms = self.store.list_vms()
        by_id = {vm.id: vm for vm in vms}
        current = set(self.rows)
        wanted = set(by_id)
        for vm_id in current - wanted:
            self.listbox.remove(self.rows.pop(vm_id))
        for vm in vms:
            row = self.rows.get(vm.id)
            if row is None:
                row = VmRow(vm, on_action=self._on_row_action)
                self.rows[vm.id] = row
                self.listbox.append(row)
                row.set_state(self.states.get(vm.id, VmState.STOPPED))
            else:
                row.vm = vm
                row.title_label.set_text(vm.name)
                row.refresh_tile()
            row.set_tooltip_text(self._last_used_tooltip(vm))
        self.count_label.set_text(str(len(vms)))
        self._invalidate_rows()
        self._filter_rows()

        if vms and self.selected_id not in wanted:
            row = self.rows[vms[0].id]
            self.listbox.select_row(row)
            row.grab_focus()
        elif not vms:
            self.selected_id = None
            self.detail.set_visible(False)
            self._set_mode("empty")
            self.window_title.set_title(_("Runciter"))
            self.window_title.set_subtitle(_("No virtual machines"))
            self.edit_button.set_sensitive(False)

    def _sort_rows(self, row_a: VmRow, row_b: VmRow) -> int:
        if self._sort_mode == "name":
            ka, kb = row_a.vm.name.lower(), row_b.vm.name.lower()
            return (ka > kb) - (ka < kb)
        if self._sort_mode == "recent":
            ka, kb = self._last_used_value(row_a.vm), self._last_used_value(row_b.vm)
            # Newest first: the list only sorts ascending.
            return (kb > ka) - (kb < ka)

        def key(row: VmRow) -> tuple[int, str]:
            running = self.states.get(row.vm.id) in _RUNNING_STATES
            return (0 if running else 1, row.vm.name.lower())

        ka, kb = key(row_a), key(row_b)
        return (ka > kb) - (ka < kb)

    def _on_sort_mode(self, action: Gio.SimpleAction, param: GLib.Variant | None) -> None:
        if param is None:
            return
        mode = param.get_string()
        if mode not in ("running", "name", "recent"):
            return
        self._sort_mode = mode
        action.set_state(param)
        self.app.settings["sidebar_sort"] = mode
        self.app.store.save_settings(self.app.settings)
        self._invalidate_rows()

    def _last_used_value(self, vm: VmConfig) -> str:
        used = self.app.settings.get("last_used")
        if isinstance(used, dict):
            value = used.get(vm.id)
            if isinstance(value, str) and value:
                return value
        return vm.modified

    def _last_used_tooltip(self, vm: VmConfig) -> str:
        used = self.app.settings.get("last_used")
        tracked = used.get(vm.id) if isinstance(used, dict) else None
        if isinstance(tracked, str) and tracked:
            return _("Last used {}").format(tracked[:10])
        return _("Modified {}").format(vm.modified[:10])

    def _update_row_header(self, row: VmRow, before: VmRow | None) -> None:
        if self._sort_mode != "running" or not self._any_running:
            row.set_header(None)
            return
        row_running = self.states.get(row.vm.id) in _RUNNING_STATES
        before_running = (
            self.states.get(before.vm.id) in _RUNNING_STATES if before is not None else None
        )
        if before is None:
            row.set_header(
                label(_("RUNNING") if row_running else _("STOPPED"), "sidebar-group-header")
            )
        elif row_running != before_running:
            row.set_header(label(_("STOPPED"), "sidebar-group-header"))
        else:
            row.set_header(None)

    def _filter_rows(self) -> None:
        needle = self.search_entry.get_text().strip().lower()
        self._search_empty.set_text(
            _("No VMs match “{}”").format(self.search_entry.get_text().strip())
            if needle
            else _("No VMs yet")
        )
        # Only swap the filter function when the query changes; otherwise just
        # re-run it over the (possibly changed) row set.
        if needle != self._filter_needle:
            self._filter_needle = needle
            self.listbox.set_filter_func(self._row_visible if needle else None)
        self.listbox.invalidate_filter()
        self.listbox.invalidate_headers()
        if needle:
            visible = sum(1 for row in self.rows.values() if self._row_visible(row))
            self.count_label.set_text(f"{visible}/{len(self.rows)}")
        else:
            self.count_label.set_text(str(len(self.rows)))

    def _on_search_stopped(self, *_args) -> None:
        self.search_entry.set_text("")
        self.listbox.grab_focus()

    def _row_visible(self, row: VmRow) -> bool:
        needle = self._filter_needle or ""
        if not needle:
            return True
        vm = row.vm
        badge_label = os_detect.resolve_badge(vm.os_hint, vm.name).label.lower()
        return (
            needle in vm.name.lower()
            or needle in vm.os_hint.lower()
            or needle in badge_label
            or needle in vm.notes.lower()
        )

    def _on_row_action(self, vm_id: str, action: str) -> None:
        self.select_vm(vm_id)
        self.activate_action(f"win.{action}", None)

    def _on_detail_scrolled(self, adj: Gtk.Adjustment) -> None:
        if self._mode == "console" or self.selected_id is None:
            self._title_revealer.set_reveal_child(True)
            return
        self._title_revealer.set_reveal_child(adj.get_value() > 56)

    def _on_row_selected(self, _listbox: Gtk.ListBox, row: VmRow | None) -> None:
        if row is None:
            return
        for candidate in self.rows.values():
            candidate.set_selected(candidate is row)
        prev_view = self._active_console_view()
        if prev_view is not None:
            prev_view.capture_thumbnail()
        prev_id = self.selected_id
        try:
            vm = self.store.load(row.vm.id)
        except (OSError, ValueError):
            return
        self.selected_id = vm.id
        self.app.settings["selected_vm"] = vm.id
        used = self.app.settings.get("last_used")
        used = dict(used) if isinstance(used, dict) else {}
        used[vm.id] = utc_now()
        # Drop entries for VMs that no longer exist.
        self.app.settings["last_used"] = {
            vm_id: stamp for vm_id, stamp in used.items() if vm_id in self.rows
        }
        self.app.store.save_settings(self.app.settings)
        row.set_tooltip_text(self._last_used_tooltip(vm))
        state = self.states.get(vm.id, VmState.STOPPED)
        self.detail.load(vm, state)
        self._detail_scroll.get_vadjustment().set_value(0)
        self.window_title.set_title(vm.name)
        self.edit_button.set_sensitive(True)

        if (
            prev_id is not None
            and prev_id != vm.id
            and self.states.get(prev_id)
            in (
                VmState.STOPPED,
                VmState.ERROR,
                VmState.HIBERNATED,
            )
        ):
            self._dispose_console_view(prev_id)

        if self._mode == "console" and vm.id in self._console_views:
            view = self._console_views[vm.id]
            self._console_stack.set_visible_child_name(vm.id)
            self._set_mode("console")
            self._sync_console_controls(view)
            view.focus_display()
        else:
            self.window_title.set_subtitle(_("Overview"))
            self._set_mode("detail")

    def _selected_vm(self) -> VmConfig | None:
        if self.selected_id is None:
            self._toast(_("Select a VM first"))
            return None
        try:
            return self.store.load(self.selected_id)
        except (OSError, ValueError):
            return None

    def select_vm(self, vm_id: str) -> None:
        row = self.rows.get(vm_id)
        if row is not None:
            self.listbox.select_row(row)

    def refresh_vm(self, vm_id: str) -> None:
        """Re-read one VM from disk after settings changed."""
        try:
            vm = self.store.load(vm_id)
        except (OSError, ValueError):
            return
        row = self.rows.get(vm_id)
        if row is not None:
            row.vm = vm
            row.title_label.set_text(vm.name)
            row.refresh_tile()
            row.set_state(self.states.get(vm_id, VmState.STOPPED))
        if vm_id == self.selected_id:
            self.window_title.set_title(vm.name)
            self.detail.load(vm, self.states.get(vm_id, VmState.STOPPED))
        self._invalidate_rows()

    def _apply_os_detected(self, vm_id: str, os_hint: str, version: str) -> None:
        """Persist an OS badge detected by the guest agent and refresh the UI."""
        try:
            vm = self.store.load(vm_id)
        except (OSError, ValueError):
            return
        if vm.os_hint == os_hint and vm.os_version == version:
            return
        vm.os_hint = os_hint
        vm.os_version = version
        try:
            self.store.save(vm)
        except (OSError, ValueError):
            return
        self.refresh_vm(vm_id)

    def _schedule_os_detect(self, vm_id: str) -> None:
        """Ask the guest agent for the real OS once per running session."""
        if vm_id in self._os_detect_pending:
            return
        try:
            vm = self.store.load(vm_id)
        except (OSError, ValueError):
            return
        current = os_detect.resolve_badge(vm.os_hint, vm.name)
        if current.id not in ("generic", "linux"):
            return
        if self.bridge.manager is None:
            return
        self._os_detect_pending.add(vm_id)

        async def detect() -> str | None:
            manager = self.bridge.manager
            if manager is None:
                return None
            return await manager.instance(vm_id).detect_guest_os()

        def finish(_result: object) -> None:
            self._os_detect_pending.discard(vm_id)

        self.bridge.submit(detect(), on_done=finish, on_error=finish)
