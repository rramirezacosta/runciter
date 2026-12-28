"""System settings page: CPU, memory, firmware, TPM, and USB passthrough."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gtk  # noqa: E402

from runciter.core import host, usb  # noqa: E402
from runciter.core.models import UsbDeviceConfig  # noqa: E402
from runciter.i18n import _  # noqa: E402
from runciter.ui.settings.base import SettingsPage, _first_line  # noqa: E402


class SystemPage(SettingsPage):
    title = "System"
    icon_name = "emblem-system-symbolic"

    def build(self) -> None:
        firmware = self.group(_("Firmware"))
        self.firmware_row = self.combo(
            firmware,
            _("Firmware"),
            ["UEFI", "BIOS"],
            0 if self.vm.system.firmware == "uefi" else 1,
            self._set_firmware,
            subtitle=_("UEFI is required for Secure Boot and vTPM"),
        )
        if self.vm.system.arch == "aarch64":
            self.firmware_row.set_sensitive(False)
            self._locked.remove(self.firmware_row)
        self.secure_row = self.switch(
            firmware,
            _("Secure Boot"),
            _("Requires UEFI firmware"),
            self.vm.system.secure_boot,
            lambda value: setattr(self.vm.system, "secure_boot", value),
        )
        self.switch(
            firmware,
            _("Virtual TPM (vTPM)"),
            _("TPM 2.0 via swtpm; Windows 11 needs it (experimental)"),
            self.vm.system.tpm,
            lambda value: setattr(self.vm.system, "tpm", value),
        )

        compute = self.group(_("Compute"))
        self.spin(
            compute,
            _("vCPUs"),
            1,
            64,
            1,
            self.vm.cpu.count,
            lambda value: setattr(self.vm.cpu, "count", int(value)),
            default=2,
        )
        can_balloon = self.dialog.live and self.vm.extras.balloon
        self.memory_row = self.spin(
            compute,
            _("Memory (MB)"),
            256,
            131072,
            256,
            self.vm.memory.mb,
            lambda value: setattr(self.vm.memory, "mb", int(value)),
            subtitle=(
                _("Applies to the running guest via the memory balloon") if can_balloon else None
            ),
            lock=not can_balloon,
            default=4096,
            live=self._apply_live_memory if can_balloon else None,
        )
        self.switch(
            compute,
            _("Preallocate memory"),
            _("Reserve guest RAM up front for steadier performance"),
            self.vm.memory.prealloc,
            lambda value: setattr(self.vm.memory, "prealloc", value),
        )
        hugepages_row = self.switch(
            compute,
            _("Use huge pages"),
            _("Requires HugePages reserved on the host"),
            self.vm.memory.hugepages,
            lambda value: setattr(self.vm.memory, "hugepages", value),
        )
        if host.hugepages_free_mb() <= 0:
            hugepages_row.set_sensitive(False)
            if hugepages_row in self._locked:
                self._locked.remove(hugepages_row)
        self.combo(
            compute,
            _("CPU model"),
            ["host", "max"],
            0 if self.vm.cpu.model == "host" else 1,
            lambda index: setattr(self.vm.cpu, "model", "host" if index == 0 else "max"),
            subtitle=_("host passes through the CPU features (KVM)"),
            default=0,
        )

        power = self.group(_("Power"))
        self.spin(
            power,
            _("Shutdown timeout"),
            0,
            600,
            1,
            self.vm.power.shutdown_timeout_s,
            lambda value: setattr(self.vm.power, "shutdown_timeout_s", int(value)),
            subtitle=_("Seconds to wait for a graceful guest shutdown"),
            default=10,
        )

        extras = self.group(_("Extras"))
        self.switch(
            extras,
            _("Random number generator"),
            _("virtio-rng backed by the host"),
            self.vm.extras.rng,
            lambda value: setattr(self.vm.extras, "rng", value),
        )
        self.switch(
            extras,
            _("Memory balloon"),
            _("Lets the guest return unused memory"),
            self.vm.extras.balloon,
            lambda value: setattr(self.vm.extras, "balloon", value),
        )

        advanced = self.group(_("Advanced"))
        advanced.add(self.action(_("Architecture"), self.vm.system.arch))
        advanced.add(self.action(_("Machine type"), self.vm.system.machine))
        advanced.add(self.action(_("Config schema"), str(self.vm.schema_version)))

        self._usb_group = self.group(_("USB passthrough"))
        self._usb_rows: list[Gtk.Widget] = []
        self._rebuild_usb()

    # -- USB passthrough ------------------------------------------------

    def _apply_live_memory(self, value: float) -> None:
        """Balloon the running guest to `value` MB without touching its config."""
        manager = self.bridge.manager
        if manager is None or not self.dialog.live:
            return
        mb = int(value)
        self.bridge.submit(
            manager.set_balloon(self.vm.id, mb),
            on_done=lambda _r: (
                None
                if self.dialog._closed
                else self.toast(_("Guest memory target: {} MB").format(mb))
            ),
            on_error=lambda exc: (
                None
                if self.dialog._closed
                else self.toast(_("Could not change guest memory: {}").format(_first_line(exc)))
            ),
        )

    def _rebuild_usb(self) -> None:
        self._locked = [w for w in self._locked if w.get_parent() is not None]
        for row in self._usb_rows:
            self._usb_group.remove(row)
        self._usb_rows.clear()
        usb_editable = not self.dialog.hibernated and (not self.dialog.running or self.dialog.live)
        for device in self.vm.usb_devices:
            title = device.label or f"{device.vendor_id}:{device.product_id}"
            row = Adw.ActionRow(
                title=title,
                subtitle=f"{device.vendor_id}:{device.product_id}",
                use_markup=False,
            )
            remove = self.button(None, "user-trash-symbolic")
            remove.set_tooltip_text(_("Remove this USB device"))
            remove.set_sensitive(usb_editable)
            remove.connect("clicked", lambda _b, d=device: self._remove_usb(d))
            row.add_suffix(remove)
            self._usb_group.add(row)
            self._usb_rows.append(row)
        add_row = Adw.ActionRow(
            title=_("Add USB device…"),
            subtitle=_("Pass a host USB device through (needs /dev/bus/usb access)"),
            use_markup=False,
        )
        add_button = self.button(None, "list-add-symbolic")
        add_button.set_sensitive(usb_editable)
        add_button.connect("clicked", lambda *_: self._pick_usb())
        add_row.add_suffix(add_button)
        self._usb_group.add(add_row)
        self._usb_rows.append(add_row)
        self.update_lock()

    def _next_usb_id(self) -> str:
        used = {device.id for device in self.vm.usb_devices}
        index = len(used)
        while f"usb{index}" in used:
            index += 1
        return f"usb{index}"

    def _pick_usb(self) -> None:
        existing = {(d.vendor_id, d.product_id) for d in self.vm.usb_devices}
        available = [
            device
            for device in usb.list_host_usb_devices()
            if (device.vendor_id, device.product_id) not in existing
        ]
        if not available:
            self.toast(_("No new USB devices found"))
            return
        dialog = Adw.AlertDialog(
            heading=_("Add USB device"),
            body=_("Choose a host USB device to pass through to this VM:"),
        )
        listbox = Gtk.ListBox()
        listbox.add_css_class("boxed-list")
        for device in available:
            row = Gtk.ListBoxRow()
            row.set_child(Gtk.Label(label=device.display_name, xalign=0))
            listbox.append(row)
        listbox.select_row(listbox.get_row_at_index(0))
        dialog.set_extra_child(listbox)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("add", _("Add"))
        dialog.set_response_appearance("add", Adw.ResponseAppearance.SUGGESTED)

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            if response != "add":
                return
            selected = listbox.get_selected_row()
            self._add_usb(available[selected.get_index() if selected is not None else 0])

        dialog.connect("response", on_response)
        dialog.present(self.get_root())

    def _add_usb(self, host_device: usb.HostUsbDevice) -> None:
        if self.dialog.hibernated:
            self.toast(_("Restore or discard the saved state before editing USB devices"))
            return
        config = UsbDeviceConfig(
            id=self._next_usb_id(),
            vendor_id=host_device.vendor_id,
            product_id=host_device.product_id,
            label=host_device.label,
            bus=host_device.bus,
            address=host_device.address,
        )
        self.vm.usb_devices.append(config)
        if not self.dialog.save():
            self.vm.usb_devices.remove(config)
            return
        if self.dialog.live:
            self._hotplug_usb(config, attach=True)
        self._rebuild_usb()

    def _remove_usb(self, device: UsbDeviceConfig) -> None:
        if self.dialog.hibernated:
            self.toast(_("Restore or discard the saved state before editing USB devices"))
            return
        if self.dialog.live:
            self._hotplug_usb(device, attach=False, then_remove=True)
            return
        self._drop_usb(device)

    def _drop_usb(self, device: UsbDeviceConfig) -> None:
        self.vm.usb_devices = [d for d in self.vm.usb_devices if d.id != device.id]
        if self.dialog.save():
            self._rebuild_usb()

    def _hotplug_usb(
        self, device: UsbDeviceConfig, *, attach: bool, then_remove: bool = False
    ) -> None:
        manager = self.bridge.manager
        if manager is None:
            return
        vm_id = self.vm.id

        coro = manager.usb_attach(vm_id, device) if attach else manager.usb_detach(vm_id, device)

        def done(_result: object) -> None:
            if self.dialog._closed:
                return
            self.toast(_("USB device attached") if attach else _("USB device detached"))
            if then_remove:
                self._drop_usb(device)

        def failed(exc: BaseException) -> None:
            if attach and device in self.vm.usb_devices:
                # Roll back persisted config if live hotplug failed.
                self.vm.usb_devices = [d for d in self.vm.usb_devices if d.id != device.id]
                self.dialog.save()
                if not self.dialog._closed:
                    self._rebuild_usb()
            if not self.dialog._closed:
                self.toast(_("USB operation failed: {}").format(_first_line(exc)))

        self.bridge.submit(coro, on_done=done, on_error=failed)

    def _set_firmware(self, index: int) -> None:
        self.vm.system.firmware = "uefi" if index == 0 else "bios"
        if self.vm.system.firmware == "bios":
            self.vm.system.secure_boot = False
            if hasattr(self, "secure_row"):
                self.secure_row.set_active(False)

    def on_lock_changed(self) -> None:
        super().on_lock_changed()
        uefi = self.vm.system.firmware == "uefi"
        self.secure_row.set_sensitive(not self.dialog.running and uefi)
