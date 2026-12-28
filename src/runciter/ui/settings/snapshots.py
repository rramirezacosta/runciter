"""Snapshots settings page: create, restore, and delete qcow2 snapshots."""

from __future__ import annotations

from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gtk  # noqa: E402

from runciter.core import storage  # noqa: E402
from runciter.i18n import _  # noqa: E402
from runciter.ui.settings.base import SettingsPage, _clear_rows  # noqa: E402


class SnapshotsPage(SettingsPage):
    title = "Snapshots"
    icon_name = "camera-photo-symbolic"

    def build(self) -> None:
        self._snapshot_rows: list[Gtk.Widget] = []
        self._snapshots_gen = 0
        create = self.group(_("Create snapshot"))
        self.name_row = Adw.EntryRow(title=_("Snapshot name"))
        create_button = self.button(_("Create"), None)
        create_button.connect("clicked", lambda *_: self._create_snapshot())
        self.name_row.add_suffix(create_button)
        self._locked += [self.name_row, create_button]
        create.add(self.name_row)

        self.list_group = self.group(_("Snapshots"))
        self.refresh_button = self.button(None, "view-refresh-symbolic")
        self.refresh_button.set_tooltip_text(_("Refresh"))
        self.refresh_button.connect("clicked", lambda *_: self._reload())
        self.list_group.set_header_suffix(self.refresh_button)
        self._reload()

    def _disk(self) -> Path | None:
        if not self.vm.disks:
            return None
        return self.store.resolve_path(self.vm, self.vm.disks[0].path)

    def _reload(self) -> None:
        _clear_rows(self.list_group, self._snapshot_rows)
        self._locked = [w for w in self._locked if w.get_parent() is not None]
        loading = self.action(_("Loading…"))
        self.list_group.add(loading)
        self._snapshot_rows.append(loading)
        disk = self._disk()
        if disk is None:
            _clear_rows(self.list_group, self._snapshot_rows)
            no_disk = self.action(_("No disk"), _("This VM has no disk to snapshot"))
            self.list_group.add(no_disk)
            self._snapshot_rows.append(no_disk)
            return
        self._snapshots_gen += 1
        gen = self._snapshots_gen

        def done(snapshots: list[storage.SnapshotInfo]) -> None:
            if self.dialog._closed or gen != self._snapshots_gen:
                return
            _clear_rows(self.list_group, self._snapshot_rows)
            self._locked = [w for w in self._locked if w.get_parent() is not None]
            if not snapshots:
                empty = self.action(
                    _("No snapshots yet"),
                    _("Snapshots capture the disk while the VM is stopped"),
                )
                self.list_group.add(empty)
                self._snapshot_rows.append(empty)
            for snap in snapshots:
                row = Adw.ActionRow(
                    title=snap.tag, subtitle=snap.date or _("snapshot"), use_markup=False
                )
                restore = self.button(None, "edit-undo-symbolic")
                restore.set_tooltip_text(_("Restore this snapshot"))
                restore.connect("clicked", lambda _b, name=snap.tag: self._restore_snapshot(name))
                delete = self.button(None, "user-trash-symbolic")
                delete.set_tooltip_text(_("Delete this snapshot"))
                delete.connect("clicked", lambda _b, name=snap.tag: self._delete_snapshot(name))
                row.add_suffix(restore)
                row.add_suffix(delete)
                self._locked += [restore, delete]
                self.list_group.add(row)
                self._snapshot_rows.append(row)
            self.update_lock()

        def failed(exc: BaseException) -> None:
            if self.dialog._closed or gen != self._snapshots_gen:
                return
            _clear_rows(self.list_group, self._snapshot_rows)
            row = self.action(_("Could not list snapshots"), str(exc))
            self.list_group.add(row)
            self._snapshot_rows.append(row)

        self.bridge.submit(storage.list_snapshots(disk), on_done=done, on_error=failed)

    def _create_snapshot(self) -> None:
        name = self.name_row.get_text().strip()
        disk = self._disk()
        if not name or disk is None:
            self.toast(_("Enter a snapshot name first"))
            return

        def done(_result: object) -> None:
            if self.dialog._closed:
                return
            self.toast(_("Created snapshot {!r}").format(name))
            self.name_row.set_text("")
            self._reload()
            self.dialog.window.refresh_vm(self.vm.id)

        def failed(exc: BaseException) -> None:
            if not self.dialog._closed:
                self.toast(_("Snapshot failed: {}").format(exc))

        self.bridge.submit(storage.create_snapshot(disk, name), on_done=done, on_error=failed)

    def _restore_snapshot(self, name: str) -> None:
        disk = self._disk()
        if disk is None or self.dialog.running:
            return
        dialog = Adw.AlertDialog(
            heading=_("Restore snapshot “{}”?").format(name),
            body=_(
                "The VM disk will revert to this snapshot. Unsaved changes since then will be lost."
            ),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("restore", _("Restore"))
        dialog.set_response_appearance("restore", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("cancel")

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            if response != "restore" or self.dialog.running:
                return
            self.restore_snapshot_now(name)

        dialog.connect("response", on_response)
        dialog.present(self.dialog)

    def restore_snapshot_now(self, name: str) -> None:
        disk = self._disk()
        if disk is None:
            return

        def done(_result: object) -> None:
            if self.dialog._closed:
                return
            self.toast(_("Restored snapshot {!r}").format(name))
            self._reload()
            self.dialog.window.refresh_vm(self.vm.id)

        def failed(exc: BaseException) -> None:
            if not self.dialog._closed:
                self.toast(_("Restore failed: {}").format(exc))

        self.bridge.submit(storage.restore_snapshot(disk, name), on_done=done, on_error=failed)

    def _delete_snapshot(self, name: str) -> None:
        disk = self._disk()
        if disk is None or self.dialog.running:
            return
        dialog = Adw.AlertDialog(heading=_("Delete snapshot {!r}?").format(name))
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("delete", _("Delete"))
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            if response == "delete" and not self.dialog.running:
                self.delete_snapshot_now(name)

        dialog.connect("response", on_response)
        dialog.present(self.dialog)

    def delete_snapshot_now(self, name: str) -> None:
        disk = self._disk()
        if disk is None:
            return

        def done(_result: object) -> None:
            if self.dialog._closed:
                return
            self.toast(_("Deleted snapshot {!r}").format(name))
            self._reload()
            self.dialog.window.refresh_vm(self.vm.id)

        def failed(exc: BaseException) -> None:
            if not self.dialog._closed:
                self.toast(_("Delete failed: {}").format(exc))

        self.bridge.submit(storage.delete_snapshot(disk, name), on_done=done, on_error=failed)
