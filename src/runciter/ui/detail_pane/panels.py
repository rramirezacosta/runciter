"""Detail pane secondary cards: notes, recent logs, snapshots, and unattend."""

from __future__ import annotations

import asyncio
import contextlib
from collections import deque

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Pango", "1.0")

from gi.repository import Adw, Gdk, Gtk, Pango  # noqa: E402

from runciter.core import storage, unattend  # noqa: E402
from runciter.core.events import VmState  # noqa: E402
from runciter.core.models import ValidationError  # noqa: E402
from runciter.i18n import _  # noqa: E402
from runciter.ui.detail_pane.hero import _MAX_LOG_LINES  # noqa: E402
from runciter.ui.widgets import button, icon, icon_button, label  # noqa: E402


class DetailPanelsMixin:
    """Notes editor, log tail card, snapshot list/dialogs, and unattend banner."""

    def _rebuild_notes(self) -> None:
        if self.vm is None:
            return
        self._clear(self._notes_card)
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        head.append(label(_("Notes"), "card-title"))
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        head.append(spacer)

        if self._notes_editing:
            cancel_btn = button(_("Cancel"), None, "small-button")
            cancel_btn.connect("clicked", lambda *_: self._set_notes_editing(False))
            save_btn = button(_("Save"), None, "small-button")
            head.append(cancel_btn)
            head.append(save_btn)
            self._notes_card.append(head)

            text_view = Gtk.TextView()
            text_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
            text_view.get_buffer().set_text(self.vm.notes)
            scroller = Gtk.ScrolledWindow()
            scroller.add_css_class("notes-editor")
            scroller.set_min_content_height(72)
            scroller.set_max_content_height(180)
            scroller.set_propagate_natural_height(True)
            scroller.set_child(text_view)
            self._notes_card.append(scroller)

            def on_save(*_args) -> None:
                if self.vm is None:
                    return
                buf = text_view.get_buffer()
                text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False).strip()
                previous = self.vm.notes
                self.vm.notes = text
                try:
                    self.window.store.save(self.vm)
                except (OSError, ValidationError) as exc:
                    self.vm.notes = previous
                    self.window._error_toast(_("Could not save notes: {}").format(exc), exc)
                    return
                self._notes_editing = False
                self._rebuild_notes()
                self.window._toast(_("Notes saved"))

            save_btn.connect("clicked", on_save)
            text_view.grab_focus()
        else:
            edit_btn = icon_button(
                "document-edit-symbolic",
                tooltip=_("Edit notes") if self.vm.notes.strip() else _("Add notes"),
            )
            edit_btn.connect("clicked", lambda *_: self._set_notes_editing(True))
            head.append(edit_btn)
            self._notes_card.append(head)

            notes_text = self.vm.notes.strip()
            if notes_text:
                body = label(notes_text, "notes-body")
                body.set_wrap(True)
                body.set_selectable(True)
                self._notes_card.append(body)
            else:
                empty = label(
                    _("No notes yet. Click edit to jot down credentials or setup details."),
                    "row-meta",
                )
                empty.set_wrap(True)
                self._notes_card.append(empty)

    def _set_notes_editing(self, editing: bool) -> None:
        self._notes_editing = editing
        if self.vm is not None:
            self._rebuild_notes()

    def _rebuild_logs(self) -> None:
        if self.vm is None:
            return
        self._clear(self._log_card)
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        head.append(label(_("QEMU output"), "card-title"))
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        head.append(spacer)
        copy_button = icon_button("edit-copy-symbolic", tooltip=_("Copy recent output"))
        copy_button.connect("clicked", lambda *_: self._copy_logs())
        head.append(copy_button)
        open_button = icon_button("folder-open-symbolic", tooltip=_("Open log folder"))
        open_button.connect("clicked", lambda *_: self.window.show_in_files())
        head.append(open_button)
        self._log_card.append(head)

        self._log_lines_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        self._log_lines_box.set_vexpand(True)
        self._log_card.append(self._log_lines_box)

        log_path = self.window.store.vm_dir(self.vm.id) / "logs" / "qemu.log"
        lines: list[str] = []
        try:
            with open(log_path, "rb") as handle:
                handle.seek(0, 2)
                size = handle.tell()
                handle.seek(max(0, size - 8192))
                lines = handle.read().decode("utf-8", "replace").splitlines()[-_MAX_LOG_LINES:]
        except OSError:
            lines = []
        self._log_lines = deque(lines, maxlen=_MAX_LOG_LINES)
        self._render_log_lines()

    def _make_log_label(self, line: str) -> Gtk.Label:
        lbl = label(line, "log-line")
        lbl.set_ellipsize(Pango.EllipsizeMode.END)
        lbl.set_hexpand(True)
        lbl.set_tooltip_text(line)
        return lbl

    def _render_log_lines(self) -> None:
        self._clear(self._log_lines_box)
        self._log_placeholder = None
        lines = list(self._log_lines)
        self._log_widgets = len(lines)
        if not lines:
            empty = label(_("No output yet. Run the VM to see QEMU's log here."), "log-line")
            empty.set_wrap(True)
            self._log_lines_box.append(empty)
            self._log_placeholder = empty
            return
        for line in lines:
            self._log_lines_box.append(self._make_log_label(line))

    def _copy_logs(self) -> None:
        if not self._log_lines:
            self.window._toast(_("No QEMU output to copy"))
            return
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set("\n".join(self._log_lines))
            self.window._toast(_("Copied QEMU output"))

    def _rebuild_snapshots(self) -> None:
        if self.vm is None:
            return
        self._clear(self._snapshots_card)
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        head.append(label(_("Snapshots"), "card-title"))
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        head.append(spacer)
        new_button = button(_("New Snapshot"), "list-add-symbolic", "small-button")
        new_button.set_sensitive(self.state == VmState.STOPPED)
        new_button.connect("clicked", lambda *_: self.window.activate_action("win.snapshot", None))
        head.append(new_button)
        self._snapshots_card.append(head)

        if self.state != VmState.STOPPED:
            hint = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
            hint.add_css_class("hint-row")
            hint.append(icon("dialog-information-symbolic", 13))
            hint_label = label(
                _("Restore or discard the saved state to manage snapshots.")
                if self.state == VmState.HIBERNATED
                else _("Shut down the VM to create or restore snapshots.")
            )
            hint_label.set_hexpand(True)
            hint.append(hint_label)
            self._snapshots_card.append(hint)

        self._snapshots_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self._snapshots_card.append(self._snapshots_list)
        empty = label(_("Loading…"), "row-meta")
        self._snapshots_list.append(empty)
        if not self.vm.disks:
            empty.set_text(_("No snapshots yet"))
            return
        disk = self.window.store.resolve_path(self.vm, self.vm.disks[0].path)
        vm_id = self.vm.id
        if not disk.is_file():
            empty.set_text(_("Disk image not available (unmounted?)"))
            return
        self._snapshots_gen += 1
        gen = self._snapshots_gen

        def done(snapshots: list[storage.SnapshotInfo]) -> None:
            if self.vm is None or self.vm.id != vm_id or self._snapshots_gen != gen:
                return
            self._render_snapshots(snapshots)

        def failed(_exc: BaseException) -> None:
            if self.vm is None or self.vm.id != vm_id or self._snapshots_gen != gen:
                return
            self._render_snapshots([])

        self.window.bridge.submit(storage.list_snapshots(disk), on_done=done, on_error=failed)

    def _render_snapshots(self, snapshots: list[storage.SnapshotInfo]) -> None:
        self._clear(self._snapshots_list)
        if not snapshots:
            self._snapshots_list.append(label(_("No snapshots yet"), "row-meta"))
            return
        stopped = self.state == VmState.STOPPED
        for snap in snapshots:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            row.add_css_class("snapshot-row")
            badge = Gtk.Box()
            badge.add_css_class("icon-badge")
            badge.set_valign(Gtk.Align.CENTER)
            badge.set_size_request(30, 30)
            badge.append(icon("camera-photo-symbolic", 14))
            row.append(badge)
            text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            text.set_hexpand(True)
            text.set_valign(Gtk.Align.CENTER)
            text.append(label(snap.tag, "snapshot-name"))
            text.append(label(snap.date or _("snapshot"), "row-meta"))
            row.append(text)

            restore_btn = icon_button(
                "edit-undo-symbolic", tooltip=_("Restore “{}”").format(snap.tag)
            )
            restore_btn.set_valign(Gtk.Align.CENTER)
            restore_btn.set_sensitive(stopped)
            restore_btn.connect("clicked", lambda _b, tag=snap.tag: self._confirm_restore(tag))
            row.append(restore_btn)

            delete_btn = icon_button(
                "user-trash-symbolic", "destructive-icon", tooltip=_("Delete “{}”").format(snap.tag)
            )
            delete_btn.set_valign(Gtk.Align.CENTER)
            delete_btn.set_sensitive(stopped)
            delete_btn.connect("clicked", lambda _b, tag=snap.tag: self._confirm_delete(tag))
            row.append(delete_btn)
            self._snapshots_list.append(row)

    def _confirm_restore(self, tag: str) -> None:
        if self.vm is None or not self.vm.disks:
            return
        vm = self.vm
        disk = self.window.store.resolve_path(vm, vm.disks[0].path)
        dialog = Adw.AlertDialog(
            heading=_("Restore snapshot “{}”?").format(tag),
            body=(
                _(
                    "The VM disk will revert to this snapshot. "
                    "Unsaved changes since then will be lost."
                )
            ),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("restore", _("Restore"))
        dialog.set_response_appearance("restore", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("cancel")

        def on_response(_d: Adw.AlertDialog, response: str) -> None:
            if response != "restore":
                return
            if self.window.states.get(vm.id, VmState.STOPPED) != VmState.STOPPED:
                self.window._toast(_("Shut down the VM to restore snapshots"))
                return
            self.window.bridge.submit(
                storage.restore_snapshot(disk, tag),
                on_done=lambda _r: self._after_snapshot_op(vm.id, _("Restored “{}”").format(tag)),
                on_error=lambda exc: self.window._error_toast(
                    _("Restore failed: {}").format(exc), exc
                ),
            )

        dialog.connect("response", on_response)
        dialog.present(self.window)

    def _confirm_delete(self, tag: str) -> None:
        if self.vm is None or not self.vm.disks:
            return
        vm = self.vm
        disk = self.window.store.resolve_path(vm, vm.disks[0].path)
        dialog = Adw.AlertDialog(
            heading=_("Delete snapshot “{}”?").format(tag),
            body=_("This snapshot will be permanently removed from the disk image."),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("delete", _("Delete"))
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")

        def on_response(_d: Adw.AlertDialog, response: str) -> None:
            if response != "delete":
                return
            if self.window.states.get(vm.id, VmState.STOPPED) != VmState.STOPPED:
                self.window._toast(_("Shut down the VM to delete snapshots"))
                return
            self.window.bridge.submit(
                storage.delete_snapshot(disk, tag),
                on_done=lambda _r: self._after_snapshot_op(vm.id, _("Deleted “{}”").format(tag)),
                on_error=lambda exc: self.window._error_toast(
                    _("Delete failed: {}").format(exc), exc
                ),
            )

        dialog.connect("response", on_response)
        dialog.present(self.window)

    def _after_snapshot_op(self, vm_id: str, message: str) -> None:
        self.window._toast(message)
        if self.vm is not None and self.vm.id == vm_id:
            self._rebuild_snapshots()
            self._update_disk_card()

    def _remove_unattend_media(self) -> None:
        if self.vm is None:
            return
        if self.state == VmState.HIBERNATED:
            self.window._toast(_("Restore or discard the saved state first"))
            return
        vm = self.vm
        iso_path = unattend.unattend_iso_path(self.window.store.vm_dir(vm.id))
        manager = self.window.bridge.manager
        if manager is not None and self.state in (VmState.RUNNING, VmState.PAUSED):

            async def _eject_then_unlink() -> None:
                with contextlib.suppress(RuntimeError):
                    await manager.eject_cdrom(vm.id, device_id=unattend.UNATTEND_DEVICE_ID)
                await asyncio.to_thread(iso_path.unlink, missing_ok=True)

            unattend.detach_unattend_iso(vm)
            try:
                self.window.store.save(vm)
            except (OSError, ValidationError) as exc:
                self.window._error_toast(_("Could not save VM: {}").format(exc), exc)
                return
            self._unattend_banner.set_visible(False)
            self.window.bridge.submit(_eject_then_unlink(), on_error=lambda _exc: None)
            self.window._toast(_("Removed unattended install media"))
            return

        unattend.detach_unattend_iso(vm, delete_file=iso_path)
        try:
            self.window.store.save(vm)
        except (OSError, ValidationError) as exc:
            self.window._error_toast(_("Could not save VM: {}").format(exc), exc)
            return
        self._unattend_banner.set_visible(False)
        self.window._toast(_("Removed unattended install media"))
