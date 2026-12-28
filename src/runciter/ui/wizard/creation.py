"""Wizard VM creation, disk import, VirtIO download, and unattended ISO build."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import GLib, Gtk  # noqa: E402

from runciter.core import network, presets, storage, unattend, virtio  # noqa: E402
from runciter.core.models import SharedDirConfig  # noqa: E402
from runciter.i18n import _  # noqa: E402

log = logging.getLogger(__name__)


class WizardCreationMixin:
    """Asynchronous VM build pipeline triggered by the wizard's Create button."""

    def _create(self) -> None:
        use_existing = self.use_existing_disk.get_active()
        if use_existing and (self.existing_disk is None or not self.existing_disk.is_file()):
            self.window._toast(_("Choose an existing disk image first"))
            return

        name = self.name_row.get_text().strip() or _("New VM")
        iso = None if self.install_later.get_active() else self.iso_path
        arch = self._selected_arch()
        try:
            vm = presets.build_vm(
                name,
                preset_id=self.preset_id,
                arch=arch,
                iso_path=iso,
                cpus=int(self.cpus_row.get_value()),
                memory_mb=int(self.memory_row.get_value()),
            )
        except Exception as exc:  # noqa: BLE001 - surfaced in a toast
            log.exception("Wizard: could not build VM %r", name)
            self.window._toast(_("Could not create the VM: {}").format(exc))
            return

        vm.os_hint = self._effective_os_hint()
        vm.shares = [
            SharedDirConfig(
                id=share.id,
                path=share.path,
                tag=share.tag,
                read_only=share.read_only,
                enabled=share.enabled,
            )
            for share in self.shares
        ]
        if vm.nics and vm.nics[0].mode == "user" and vm.nics[0].hostfwd:
            used_ports = network.configured_host_ports(self.window.store.list_vms())
            rule = vm.nics[0].hostfwd[0]
            rule.host_port = network.pick_free_port(rule.proto, rule.host_port, reserved=used_ports)
        disk = self._target_disk_path(vm.id)
        convert = use_existing and self._needs_import_conversion()
        encrypt = not use_existing and self.encrypt_disk.get_active()
        import_source = self.existing_disk
        vm.disks[0].path = self.window.store.relative_path(vm, disk)
        if convert:
            vm.disks[0].format = "qcow2"
            vm.disks[0].managed = True
        elif use_existing:
            vm.disks[0].format = storage.detect_disk_format(disk)
            vm.disks[0].managed = False
        else:
            vm.disks[0].encrypted = encrypt

        wants_virtio = self._wants_virtio_drivers()
        cached_virtio = virtio.find_virtio_iso(self.window.store.paths) if wants_virtio else None
        if cached_virtio is not None:
            virtio.attach_virtio_iso(vm, cached_virtio)
        needs_virtio_download = wants_virtio and cached_virtio is None

        unattend_cfg: unattend.UnattendConfig | None = None
        if self._wants_unattend():
            try:
                username = unattend.validate_username(self.unattend_user.get_text())
            except ValueError as exc:
                self.window._toast(str(exc))
                return
            unattend_cfg = unattend.UnattendConfig(
                username=username,
                password=self.unattend_password.get_text(),
                computer_name=vm.name,
                locale=self._selected_unattend_locale(),
                product_key=self.unattend_key.get_text().strip(),
                firmware=vm.system.firmware,
                arch=arch,
                auto_logon=self.unattend_autologin.get_active(),
                bypass_checks=not (vm.system.tpm and vm.system.secure_boot),
                install_virtio_tools=wants_virtio,
            )
            unattend.attach_unattend_iso(vm, unattend.UNATTEND_FILENAME)

        disk_gb = int(self.disk_row.get_value())

        def done(_result: object) -> None:
            self.set_can_close(True)
            self.window.reload_vms()
            self.window.select_vm(vm.id)
            self.window._toast(_("Created {}").format(vm.name))
            with contextlib.suppress(Exception):
                self.close()
            manager = self.window.bridge.manager
            if self.run_after.get_active() and manager is not None:
                self.window.bridge.submit(
                    manager.start(vm.id),
                    on_done=lambda _result: self.window.open_console_for(vm.id),
                    on_error=lambda exc: self.window._toast(
                        _("Could not start {}: {}").format(vm.name, exc)
                    ),
                )

        def failed(exc: BaseException) -> None:
            self.set_can_close(True)
            self.back_button.set_sensitive(True)
            self.next_button.set_sensitive(True)
            self.next_button.set_child(None)
            self.next_button.set_label(_("Create"))
            self.window._toast(_("Could not create the VM: {}").format(exc))

        if use_existing and not convert and not needs_virtio_download and unattend_cfg is None:
            try:
                self.window.store.create(vm)
            except Exception as exc:  # noqa: BLE001
                log.exception("Wizard: could not save VM %r", vm.name)
                self.window._toast(_("Could not save the VM: {}").format(exc))
                return
            done(None)
            return

        self.set_can_close(False)
        self.back_button.set_sensitive(False)
        self.next_button.set_sensitive(False)
        busy = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
        busy.append(Gtk.Spinner(spinning=True))
        busy_label = Gtk.Label(
            label=_("Downloading VirtIO drivers…") if needs_virtio_download else _("Creating…")
        )
        busy.append(busy_label)
        self.next_button.set_child(busy)

        last_pct = -1
        cancel_download = threading.Event()
        self.connect("closed", lambda *_: cancel_download.set())

        def on_progress(downloaded: int, total: int | None) -> None:
            nonlocal last_pct
            if total and total > 0:
                pct = min(100, int(downloaded * 100 / total))
                if pct == last_pct:
                    return
                last_pct = pct
                text = _("Downloading VirtIO drivers… %d%%") % pct
            else:
                text = _("Downloading VirtIO drivers… %s") % storage.format_bytes(downloaded)
            GLib.idle_add(busy_label.set_label, text)

        async def prepare() -> None:
            if needs_virtio_download:
                iso_path = await virtio.ensure_virtio_iso(
                    self.window.store.paths,
                    on_progress=on_progress,
                    cancel_event=cancel_download,
                )
                virtio.attach_virtio_iso(vm, iso_path)
                GLib.idle_add(busy_label.set_label, _("Creating…"))
            await asyncio.to_thread(self.window.store.create, vm)
            try:
                if unattend_cfg is not None:
                    await asyncio.to_thread(
                        unattend.build_unattend_iso,
                        unattend.unattend_iso_path(self.window.store.vm_dir(vm.id)),
                        unattend_cfg,
                    )
                if not use_existing:
                    if encrypt:
                        key_path = storage.disk_key_path(
                            self.window.store.vm_dir(vm.id), vm.disks[0].id
                        )
                        await storage.create_encrypted_disk(disk, disk_gb, key_path)
                    else:
                        await storage.create_disk(disk, disk_gb)
                elif convert:
                    GLib.idle_add(busy_label.set_label, _("Importing disk image…"))
                    if import_source is None:
                        raise RuntimeError("no disk image selected to import")
                    await storage.import_disk(import_source, disk)
            except BaseException:
                # Roll back the half-created VM; a freshly written disk is ours
                # to delete, an imported/existing one is handled the same way.
                await asyncio.to_thread(
                    self.window.store.delete,
                    vm.id,
                    remove_files=True,
                    remove_external_disks=not use_existing or convert,
                )
                raise

        self.window.bridge.submit(prepare(), on_done=done, on_error=failed)
