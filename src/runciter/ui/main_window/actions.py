"""Main window VM actions: start/stop/hibernate, settings, delete, snapshots."""

from __future__ import annotations

import asyncio
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from runciter.core import storage  # noqa: E402
from runciter.core.events import VmState  # noqa: E402
from runciter.core.models import VmConfig  # noqa: E402
from runciter.i18n import _, ngettext  # noqa: E402
from runciter.ui.main_window.dialogs import (  # noqa: E402
    _RUNNING_STATES,
    Gdk_CURRENT_TIME,
    _first_line,
)


class WindowActionsMixin:
    """GAction installation and VM lifecycle/management command handlers."""

    def _install_actions(self) -> None:
        group = Gio.SimpleActionGroup()
        for name in (
            "new-vm",
            "start",
            "stop",
            "force-stop",
            "pause",
            "resume",
            "hibernate",
            "restore-hibernate",
            "discard-hibernate",
            "toggle-run",
            "console",
            "edit",
            "delete",
            "snapshot",
            "show-files",
            "search",
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", getattr(self, f"_act_{name.replace('-', '_')}"))
            group.add_action(action)
        edit_page = Gio.SimpleAction.new("edit-page", GLib.VariantType.new("s"))
        edit_page.connect("activate", self._act_edit_page)
        group.add_action(edit_page)
        self._sort_action = Gio.SimpleAction.new_stateful(
            "sort", GLib.VariantType.new("s"), GLib.Variant("s", self._sort_mode)
        )
        self._sort_action.connect("activate", self._on_sort_mode)
        group.add_action(self._sort_action)
        self.insert_action_group("win", group)

    def open_new_vm_wizard(
        self,
        *,
        preset_id: str | None = None,
        iso_path: Path | None = None,
        existing_disk: Path | None = None,
        use_existing_disk: bool = False,
    ) -> None:
        from runciter.ui.wizard import NewVmWizard

        NewVmWizard(
            self,
            preset_id=preset_id,
            iso_path=iso_path,
            existing_disk=existing_disk,
            use_existing_disk=use_existing_disk,
        ).present(self)

    def _act_new_vm(self, *_args) -> None:
        self.open_new_vm_wizard()

    def _act_start(self, *_args) -> None:
        vm = self._selected_vm()
        if vm is None or self.bridge.manager is None:
            return
        if self.states.get(vm.id) == VmState.HIBERNATED:
            self._toast(_("Resume the VM from disk, or discard its saved state"))
            return
        self.bridge.submit(
            self.bridge.manager.start(vm.id),
            on_error=lambda exc: self._error_toast(
                _("Could not start {}: {}").format(vm.name, _first_line(exc)), exc
            ),
        )

    def _act_stop(self, *_args) -> None:
        vm = self._selected_vm()
        if vm is None or self.bridge.manager is None:
            return
        self.bridge.submit(
            self.bridge.manager.stop(vm.id),
            on_error=lambda exc: self._error_toast(
                _("Could not stop {}: {}").format(vm.name, _first_line(exc)), exc
            ),
        )

    def _act_force_stop(self, *_args) -> None:
        vm = self._selected_vm()
        if vm is None or self.bridge.manager is None:
            return
        dialog = Adw.AlertDialog(
            heading=_("Force stop “{}”?").format(vm.name),
            body=(
                _(
                    "This terminates QEMU immediately, like pulling the power cord. "
                    "Unsaved data in the guest may be lost."
                )
            ),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("force", _("Force Stop"))
        dialog.set_response_appearance("force", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")

        def on_response(_d: Adw.AlertDialog, response: str) -> None:
            if response != "force" or self.bridge.manager is None:
                return
            self.bridge.submit(
                self.bridge.manager.stop(vm.id, force=True),
                on_error=lambda exc: self._error_toast(
                    _("Could not force stop {}: {}").format(vm.name, _first_line(exc)), exc
                ),
            )

        dialog.connect("response", on_response)
        dialog.present(self)

    def _act_pause(self, *_args) -> None:
        vm = self._selected_vm()
        if vm is None or self.bridge.manager is None:
            return
        self.bridge.submit(
            self.bridge.manager.pause(vm.id),
            on_error=lambda exc: self._error_toast(
                _("Could not pause {}: {}").format(vm.name, _first_line(exc)), exc
            ),
        )

    def _act_resume(self, *_args) -> None:
        vm = self._selected_vm()
        if vm is None or self.bridge.manager is None:
            return
        self.bridge.submit(
            self.bridge.manager.resume(vm.id),
            on_error=lambda exc: self._error_toast(
                _("Could not resume {}: {}").format(vm.name, _first_line(exc)), exc
            ),
        )

    def _act_toggle_run(self, *_args) -> None:
        vm = self._selected_vm()
        if vm is None:
            return
        state = self.states.get(vm.id)
        if state in (VmState.RUNNING, VmState.PAUSED):
            self._act_stop()
        elif state == VmState.HIBERNATED:
            self._act_restore_hibernate()
        else:
            self._act_start()

    def _act_hibernate(self, *_args) -> None:
        vm = self._selected_vm()
        if vm is None or self.bridge.manager is None:
            return
        if self.states.get(vm.id) not in (VmState.RUNNING, VmState.PAUSED):
            self._toast(_("Hibernate needs a running VM"))
            return
        if self.store.read_state(vm.id).get("gl"):
            self._toast(_("Hibernate needs 3D acceleration off; restart the VM with GL off"))
            return
        dialog = Adw.AlertDialog(
            heading=_("Hibernate “{}”?").format(vm.name),
            body=_(
                "The VM will be paused, its memory written to disk, and QEMU will exit. "
                "The saved state contains guest memory, so protect it like a disk image."
            ),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("hibernate", _("Hibernate"))
        dialog.set_response_appearance("hibernate", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("cancel")

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            if response != "hibernate" or self.bridge.manager is None:
                return
            self.bridge.submit(
                self.bridge.manager.hibernate(vm.id),
                on_error=lambda exc: self._error_toast(
                    _("Could not hibernate {}: {}").format(vm.name, _first_line(exc)), exc
                ),
            )

        dialog.connect("response", on_response)
        dialog.present(self)

    def _act_restore_hibernate(self, *_args) -> None:
        vm = self._selected_vm()
        if vm is None or self.bridge.manager is None:
            return
        self.bridge.submit(
            self.bridge.manager.restore(vm.id),
            on_error=lambda exc: self._error_toast(
                _("Could not resume {}: {}").format(vm.name, _first_line(exc)), exc
            ),
        )

    def _act_discard_hibernate(self, *_args) -> None:
        vm = self._selected_vm()
        if vm is None or self.bridge.manager is None:
            return
        dialog = Adw.AlertDialog(
            heading=_("Discard the saved state of “{}”?").format(vm.name),
            body=_("The VM will boot normally afterwards. This cannot be undone."),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("discard", _("Discard"))
        dialog.set_response_appearance("discard", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            if response != "discard" or self.bridge.manager is None:
                return
            self.bridge.submit(
                self.bridge.manager.discard_hibernate(vm.id),
                on_error=lambda exc: self._error_toast(
                    _("Could not discard the saved state: {}").format(_first_line(exc)), exc
                ),
            )

        dialog.connect("response", on_response)
        dialog.present(self)

    def _act_console(self, *_args) -> None:
        vm = self._selected_vm()
        if vm is None:
            return
        self.open_console_for(vm.id)

    def _act_edit(self, *_args) -> None:
        self._open_settings()

    def _act_edit_page(self, _action: Gio.SimpleAction, param: GLib.Variant) -> None:
        self._open_settings(param.get_string())

    def _open_settings(self, page: str | None = None) -> None:
        vm = self._selected_vm()
        if vm is None:
            return
        from runciter.ui.settings_window import SettingsDialog

        SettingsDialog(self, vm, initial_page=page).present(self)

    def _act_delete(self, *_args) -> None:
        vm = self._selected_vm()
        if vm is None:
            return
        if self.states.get(vm.id) in _RUNNING_STATES:
            self._toast(_("Stop the VM before deleting it"))
            return
        external = self.store.external_disk_paths(vm)
        body = _("The VM configuration, internal disks and snapshots will be permanently deleted.")
        if self.store.vm_dir(vm.id).joinpath("hibernate").is_dir():
            body += " " + _("Its saved hibernation state will also be deleted.")
        if external:
            paths_text = "\n".join(f"• {p}" for p, _managed in external)
            body += "\n\n" + _("External disk images:\n{}").format(paths_text)
        dialog = Adw.AlertDialog(heading=_("Delete “{}”?").format(vm.name), body=body)
        delete_ext_check: Gtk.CheckButton | None = None
        if external:
            delete_ext_check = Gtk.CheckButton(
                label=ngettext(
                    "Also delete the external disk image",
                    "Also delete {} external disk images",
                    len(external),
                ).format(len(external))
            )
            delete_ext_check.set_active(all(managed for _p, managed in external))
            dialog.set_extra_child(delete_ext_check)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("delete", _("Delete"))
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            if response != "delete":
                return
            if self.states.get(vm.id) in _RUNNING_STATES:
                self._toast(_("Stop the VM before deleting it"))
                return
            self._dispose_console_view(vm.id)
            self._close_popout_console(vm.id)
            remove_ext = delete_ext_check.get_active() if delete_ext_check is not None else False
            # Deleting external disk images cannot be undone, so those
            # deletions stay permanent; everything else gets an undo toast.
            if remove_ext:
                self._delete_vm_permanently(vm, remove_external_disks=True)
            else:
                self._delete_vm_with_undo(vm)

        dialog.connect("response", on_response)
        dialog.present(self)

    def _delete_vm_permanently(self, vm: VmConfig, *, remove_external_disks: bool) -> None:
        async def delete_vm() -> None:
            # Removing multi-GB disk images must stay off the GTK thread,
            # and the engine registry is owned by the engine loop.
            await asyncio.to_thread(
                self.store.delete, vm.id, remove_external_disks=remove_external_disks
            )
            manager = self.bridge.manager
            if manager is not None:
                manager.forget(vm.id)

        def deleted(_result: object) -> None:
            if self.selected_id == vm.id:
                self.selected_id = None
            self.reload_vms()
            self._toast(_("Deleted {}").format(vm.name))

        self.bridge.submit(
            delete_vm(),
            on_done=deleted,
            on_error=lambda exc: self._error_toast(
                _("Could not delete {}: {}").format(vm.name, _first_line(exc)), exc
            ),
        )

    def _delete_vm_with_undo(self, vm: VmConfig) -> None:
        """Hide the VM now and finish deleting it when the undo toast expires."""
        try:
            self.store.stage_delete(vm.id)
        except OSError as exc:
            self._error_toast(_("Could not delete {}: {}").format(vm.name, _first_line(exc)), exc)
            return
        manager = self.bridge.manager
        if manager is not None:
            self.bridge.submit(manager.forget_vm(vm.id))
        if self.selected_id == vm.id:
            self.selected_id = None
        self.reload_vms()

        toast = Adw.Toast(title=_("Deleted {}").format(vm.name))
        toast.set_use_markup(False)
        toast.set_button_label(_("Undo"))
        toast.set_timeout(8)
        undone = False

        def undo(*_args) -> None:
            nonlocal undone
            undone = True
            try:
                self.store.unstage_delete(vm.id)
            except OSError as exc:
                self._error_toast(
                    _("Could not restore {}: {}").format(vm.name, _first_line(exc)), exc
                )
                return
            self.reload_vms()
            self.select_vm(vm.id)

        def dismissed(*_args) -> None:
            if undone:
                return
            self.bridge.submit(
                asyncio.to_thread(self.store.delete, vm.id),
                on_error=lambda exc: self._error_toast(
                    _("Could not delete {}: {}").format(vm.name, _first_line(exc)), exc
                ),
            )

        toast.connect("button-clicked", undo)
        toast.connect("dismissed", dismissed)
        self.toast_overlay.add_toast(toast)

    def _act_snapshot(self, *_args) -> None:
        vm = self._selected_vm()
        if vm is None:
            return
        if self.states.get(vm.id) in _RUNNING_STATES:
            self._toast(_("Shut down the VM to create a snapshot"))
            return
        if self.states.get(vm.id) == VmState.HIBERNATED:
            self._toast(_("Restore or discard the saved state before creating a snapshot"))
            return
        if not vm.disks:
            return
        dialog = Adw.AlertDialog(heading=_("New snapshot"), body=_("Name for this snapshot:"))
        entry = Gtk.Entry()
        entry.set_placeholder_text(_("e.g. Before upgrade"))
        entry.set_activates_default(True)
        dialog.set_extra_child(entry)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("create", _("Create"))
        dialog.set_response_appearance("create", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("create")

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            name = entry.get_text().strip()
            if response != "create" or not name:
                return
            if self.states.get(vm.id) in _RUNNING_STATES:
                self._toast(_("Shut down the VM to create a snapshot"))
                return
            if self.states.get(vm.id) == VmState.HIBERNATED:
                self._toast(_("Restore or discard the saved state before creating a snapshot"))
                return
            disk = self.store.resolve_path(vm, vm.disks[0].path)
            self.bridge.submit(
                storage.create_snapshot(disk, name),
                on_done=lambda _r: self._after_snapshot(vm),
                on_error=lambda exc: self._error_toast(
                    _("Snapshot failed: {}").format(_first_line(exc)), exc
                ),
            )

        dialog.connect("response", on_response)
        dialog.present(self)

    def _after_snapshot(self, vm: VmConfig) -> None:
        self._toast(_("Snapshot created"))
        if self.selected_id == vm.id:
            self.detail.load(vm, self.states.get(vm.id, VmState.STOPPED))

    def _act_show_files(self, *_args) -> None:
        self.show_in_files()

    def show_in_files(self) -> None:
        vm = self._selected_vm()
        if vm is None:
            return
        folder = self.store.vm_dir(vm.id)
        try:
            Gtk.show_uri(self, folder.as_uri(), Gdk_CURRENT_TIME())
        except Exception:
            self._toast(_("VM folder: {}").format(folder))

    def _act_search(self, *_args) -> None:
        self.search_entry.grab_focus()
