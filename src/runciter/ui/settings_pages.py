"""Pages of the VM settings dialog (one Adw.PreferencesPage per category)."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Pango", "1.0")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

from runciter.core import (  # noqa: E402
    host,
    os_detect,
    qemu_args,
    storage,
    unattend,
    usb,
    virtio,
    virtiofs,
)
from runciter.core.models import (  # noqa: E402
    COLOR_TAGS,
    DISK_BUSES,
    DISK_CACHE_MODES,
    DiskConfig,
    HostFwd,
    MediaConfig,
    SharedDirConfig,
    UsbDeviceConfig,
    ValidationError,
)
from runciter.i18n import _  # noqa: E402
from runciter.ui.widgets import guest_tile  # noqa: E402

if TYPE_CHECKING:
    from runciter.ui.settings_window import SettingsDialog

GB = 1024**3


def _first_line(exc: BaseException) -> str:
    text = str(exc).strip() or type(exc).__name__
    return text.splitlines()[0]


def _clear_rows(group: Adw.PreferencesGroup, rows: list[Gtk.Widget]) -> None:
    for row in rows:
        with contextlib.suppress(Exception):
            group.remove(row)
    rows.clear()


def _page_title(name: str) -> str:
    """Translate a page title while the classes keep stable English keys."""
    titles = {
        "General": _("General"),
        "System": _("System"),
        "Drives": _("Drives"),
        "Sharing": _("Sharing"),
        "Network": _("Network"),
        "Display & Audio": _("Display & Audio"),
        "Snapshots": _("Snapshots"),
        "Logs": _("Logs"),
    }
    return titles.get(name, name)


class SettingsPage(Adw.PreferencesPage):
    """Base class: shared row builders, stopped-only locking, error row."""

    title = ""
    icon_name = ""

    def __init__(self, dialog: SettingsDialog) -> None:
        super().__init__()
        self.dialog = dialog
        self.vm = dialog.vm
        self.store = dialog.store
        self.bridge = dialog.bridge
        self._locked: list[Gtk.Widget] = []
        self.set_title(_page_title(self.title))
        self.set_icon_name(self.icon_name)

        self._error_group = Adw.PreferencesGroup()
        self._error_group.set_visible(False)
        self.error_row = Adw.ActionRow(use_markup=False)
        self.error_row.add_prefix(Gtk.Image.new_from_icon_name("dialog-warning-symbolic"))
        self._error_group.add(self.error_row)
        self.add(self._error_group)

        self._hint_group = Adw.PreferencesGroup()
        self._hint_row = Adw.ActionRow(
            use_markup=False,
            subtitle=_("Changes are saved instantly; some apply on the next start"),
        )
        self._hint_row.add_prefix(Gtk.Image.new_from_icon_name("dialog-warning-symbolic"))
        self._hint_group.add(self._hint_row)
        self.add(self._hint_group)

        self.build()
        self.update_lock()

    # -- subclass API -------------------------------------------------------

    def build(self) -> None:
        raise NotImplementedError

    def on_lock_changed(self) -> None:
        pass

    def show_error(self, message: str) -> None:
        self.error_row.set_title(message)
        self.error_row.set_visible(True)
        self._error_group.set_visible(True)

    def clear_error(self) -> None:
        self._error_group.set_visible(False)

    def update_lock(self) -> None:
        running = self.dialog.running
        self._hint_group.set_visible(running)
        if running:
            self._hint_row.set_title(
                _("Restore or discard the saved state to edit these settings")
                if self.dialog.hibernated
                else _("Shut down the VM to edit these settings")
            )
        for widget in self._locked:
            widget.set_sensitive(not running)
        self.on_lock_changed()

    # -- builders -------------------------------------------------------------

    def group(self, title: str | None = None) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup()
        if title:
            group.set_title(title)
        self.add(group)
        return group

    def action(
        self,
        title: str,
        subtitle: str | None = None,
        *,
        lock: bool = False,
    ) -> Adw.ActionRow:
        row = Adw.ActionRow(title=title, use_markup=False)
        if subtitle:
            row.set_subtitle(subtitle)
        if lock:
            self._locked.append(row)
        return row

    def _reset_suffix(self, apply: Callable[[], None]) -> Gtk.Button:
        reset = self.button(None, "edit-undo-symbolic")
        reset.set_tooltip_text(_("Reset to default"))
        reset.update_property([Gtk.AccessibleProperty.LABEL], [_("Reset to default")])
        reset.connect("clicked", lambda *_: apply())
        return reset

    def entry(
        self,
        group: Adw.PreferencesGroup,
        title: str,
        value: str,
        setter: Callable[[str], None],
        *,
        default: str | None = None,
        validator: Callable[[], str | None] | None = None,
    ) -> Adw.EntryRow:
        row = Adw.EntryRow(title=title)
        row.set_text(value)
        error_icon: Gtk.Image | None = None
        if validator is not None:
            error_icon = Gtk.Image.new_from_icon_name("dialog-warning-symbolic")
            error_icon.set_visible(False)
            row.add_suffix(error_icon)
        if default is not None:
            row.add_suffix(self._reset_suffix(lambda: row.set_text(default)))

        def on_changed(entry: Adw.EntryRow) -> None:
            setter(entry.get_text())
            problem = validator() if validator is not None else None
            if problem:
                row.add_css_class("error")
                if error_icon is not None:
                    error_icon.set_visible(True)
                row.set_tooltip_text(problem)
                return
            row.remove_css_class("error")
            if error_icon is not None:
                error_icon.set_visible(False)
            row.set_tooltip_text(None)
            self.dialog.save()

        row.connect("changed", on_changed)
        group.add(row)
        self._locked.append(row)
        return row

    def switch(
        self,
        group: Adw.PreferencesGroup,
        title: str,
        subtitle: str,
        value: bool,
        setter: Callable[[bool], None],
        *,
        lock: bool = True,
    ) -> Adw.SwitchRow:
        row = Adw.SwitchRow(title=title, subtitle=subtitle, active=value)

        def on_toggled(switch: Adw.SwitchRow, _pspec: object) -> None:
            setter(switch.get_active())
            self.dialog.save()

        row.connect("notify::active", on_toggled)
        group.add(row)
        if lock:
            self._locked.append(row)
        return row

    def spin(
        self,
        group: Adw.PreferencesGroup,
        title: str,
        lower: float,
        upper: float,
        step: float,
        value: float,
        setter: Callable[[float], None],
        *,
        subtitle: str | None = None,
        lock: bool = True,
        default: float | None = None,
        live: Callable[[float], None] | None = None,
    ) -> Adw.SpinRow:
        row = Adw.SpinRow.new_with_range(lower, upper, step)
        row.set_title(title)
        if subtitle:
            row.set_subtitle(subtitle)
        row.set_value(value)
        if default is not None:
            row.add_suffix(self._reset_suffix(lambda: row.set_value(default)))

        # Initial value must be set before connecting (see combo()).
        def on_changed(spin: Adw.SpinRow, _pspec: object) -> None:
            if live is not None and self.dialog.running:
                live(spin.get_value())
                return
            setter(spin.get_value())
            self.dialog.save()

        row.connect("notify::value", on_changed)
        group.add(row)
        if lock:
            self._locked.append(row)
        return row

    def combo(
        self,
        group: Adw.PreferencesGroup,
        title: str,
        options: list[str],
        selected: int,
        setter: Callable[[int], None],
        *,
        subtitle: str | None = None,
        lock: bool = True,
        default: int | None = None,
    ) -> Adw.ComboRow:
        row = Adw.ComboRow()
        row.set_title(title)
        if subtitle:
            row.set_subtitle(subtitle)
        row.set_model(Gtk.StringList.new(options))
        row.set_selected(selected)
        if default is not None:
            row.add_suffix(self._reset_suffix(lambda: row.set_selected(default)))

        def on_changed(combo: Adw.ComboRow, _pspec: object) -> None:
            setter(combo.get_selected())
            self.dialog.save()

        row.connect("notify::selected", on_changed)
        group.add(row)
        if lock:
            self._locked.append(row)
        return row

    def button(self, text: str | None, icon_name: str | None = None) -> Gtk.Button:
        btn = Gtk.Button()
        btn.set_valign(Gtk.Align.CENTER)
        if text is not None and icon_name is not None:
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            box.append(Gtk.Image.new_from_icon_name(icon_name))
            box.append(Gtk.Label(label=text))
            btn.set_child(box)
        elif text is not None:
            btn.set_label(text)
        elif icon_name is not None:
            btn.set_child(Gtk.Image.new_from_icon_name(icon_name))
            btn.add_css_class("flat")
        return btn

    def toast(self, message: str) -> None:
        toast = Adw.Toast(title=message)
        toast.set_use_markup(False)
        self.dialog.add_toast(toast)


class GeneralPage(SettingsPage):
    title = "General"
    icon_name = "preferences-system-symbolic"

    def build(self) -> None:
        identity = self.group(_("Identity"))
        self.name_row = self.entry(
            identity,
            _("Name"),
            self.vm.name,
            lambda value: setattr(self.vm, "name", value),
            validator=lambda: None if self.vm.name.strip() else _("Name must not be empty"),
        )
        self.notes_row = self.entry(
            identity,
            _("Notes"),
            self.vm.notes,
            lambda value: setattr(self.vm, "notes", value),
            default="",
        )

        badge_group = self.group(_("OS badge"))
        current_badge = os_detect.resolve_badge(self.vm.os_hint, self.vm.name)
        badge_group.set_description(_("Selected: {}").format(current_badge.label))
        flow = Gtk.FlowBox()
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_max_children_per_line(8)
        flow.set_min_children_per_line(5)
        flow.set_row_spacing(6)
        flow.set_column_spacing(6)
        flow.set_margin_top(6)
        flow.set_margin_bottom(6)
        flow.set_margin_start(6)
        flow.set_margin_end(6)

        group_btn: Gtk.ToggleButton | None = None
        for badge in os_detect.OS_BADGES:
            btn = Gtk.ToggleButton()
            btn.add_css_class("badge-picker-btn")
            btn.set_tooltip_text(badge.label)
            btn.update_property([Gtk.AccessibleProperty.LABEL], [badge.label])
            content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            content.append(guest_tile(self.vm.name, badge.id, 36))
            caption = Gtk.Label(label=badge.label)
            caption.add_css_class("caption")
            caption.add_css_class("dim-label")
            caption.set_ellipsize(Pango.EllipsizeMode.END)
            caption.set_max_width_chars(12)
            content.append(caption)
            btn.set_child(content)
            if group_btn is not None:
                btn.set_group(group_btn)
            else:
                group_btn = btn
            if badge.id == current_badge.id:
                btn.set_active(True)

            def on_toggled(
                toggle: Gtk.ToggleButton,
                b: os_detect.OsBadge = badge,
            ) -> None:
                if not toggle.get_active():
                    return
                self.vm.os_hint = b.id
                self.vm.os_version = ""
                badge_group.set_description(_("Selected: {}").format(b.label))
                self.dialog.save()

            btn.connect("toggled", on_toggled)
            flow.append(btn)

        badge_row = Adw.PreferencesRow()
        badge_row.set_activatable(False)
        badge_row.set_child(flow)
        badge_group.add(badge_row)

        color_group = self.group(_("Color tag"))
        color_group.set_description(
            _("Selected: {}").format(self.vm.color_tag.capitalize())
            if self.vm.color_tag
            else _("Selected: None")
        )
        color_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        color_box.set_margin_top(8)
        color_box.set_margin_bottom(8)
        color_box.set_margin_start(10)
        color_box.set_margin_end(10)
        color_group_btn: Gtk.ToggleButton | None = None
        for tag in COLOR_TAGS:
            cbtn = Gtk.ToggleButton()
            cbtn.add_css_class("color-tag-btn")
            cbtn.set_tooltip_text(tag.capitalize() if tag else _("No color tag"))
            swatch = Gtk.Box()
            swatch.add_css_class("color-tag-swatch")
            swatch.set_halign(Gtk.Align.CENTER)
            swatch.set_valign(Gtk.Align.CENTER)
            if tag:
                swatch.add_css_class(f"tag-color-{tag}")
            else:
                swatch.add_css_class("color-tag-swatch-none")
            cbtn.set_child(swatch)
            if color_group_btn is not None:
                cbtn.set_group(color_group_btn)
            else:
                color_group_btn = cbtn
            if tag == self.vm.color_tag:
                cbtn.set_active(True)

            def on_color_toggled(
                toggle: Gtk.ToggleButton,
                t: str = tag,
            ) -> None:
                if not toggle.get_active():
                    return
                self.vm.color_tag = t
                color_group.set_description(
                    _("Selected: {}").format(t.capitalize()) if t else _("Selected: None")
                )
                self.dialog.save()

            cbtn.connect("toggled", on_color_toggled)
            color_box.append(cbtn)

        color_row = Adw.PreferencesRow()
        color_row.set_activatable(False)
        color_row.set_child(color_box)
        color_group.add(color_row)

        about = self.group(_("About"))
        id_row = self.action(_("ID"), self.vm.id)
        copy_id = self.button(None, "edit-copy-symbolic")
        copy_id.set_tooltip_text(_("Copy VM ID"))
        copy_id.connect("clicked", lambda *_: self._copy_text(self.vm.id, _("Copied VM ID")))
        id_row.add_suffix(copy_id)
        about.add(id_row)
        about.add(self.action(_("Created"), self.vm.created))
        location = self.action(_("Location"), str(self.store.vm_dir(self.vm.id)))
        open_button = self.button(_("Open"), "folder-open-symbolic")
        open_button.connect(
            "clicked",
            lambda *_: Gtk.show_uri(
                self.dialog.window,
                self.store.vm_dir(self.vm.id).as_uri(),
                0,
            ),
        )
        location.add_suffix(open_button)
        about.add(location)

    def _copy_text(self, value: str, message: str) -> None:
        self.dialog.window.get_clipboard().set(value)
        self.toast(message)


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

        coro = (
            manager.usb_attach(vm_id, device) if attach else manager.usb_detach(vm_id, device)
        )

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


@dataclass
class _DiskMoveState:
    dest_dir: Path
    copied: int
    total: int
    row: Adw.ActionRow | None = None
    progress_bar: Gtk.ProgressBar | None = None


@dataclass
class _DiskCompactState:
    pct: float
    row: Adw.ActionRow | None = None
    progress_bar: Gtk.ProgressBar | None = None


def _format_move_progress(dest_dir: Path, copied: int, total: int) -> tuple[str, float]:
    """Return `(subtitle, fraction)` for an in-progress disk move."""
    if total <= 0:
        return _("Moving to {}…").format(dest_dir), 0.0
    if copied >= total:
        return _("Moving to {} · 100% · Finalizing…").format(dest_dir), 1.0
    fraction = max(0.0, min(1.0, copied / total))
    pct = min(99, int(copied * 100 / total))
    subtitle = _("Moving to {} · {}% ({} / {})").format(
        dest_dir, pct, storage.format_bytes(copied), storage.format_bytes(total)
    )
    return subtitle, fraction


def _format_compact_progress(pct: float) -> tuple[str, float]:
    """Return `(subtitle, fraction)` for an in-progress disk compaction."""
    clamped = max(0.0, min(100.0, pct))
    if clamped >= 100.0:
        return _("Compacting · 100% · Finalizing…"), 1.0
    return _("Compacting · {}%").format(int(clamped)), clamped / 100.0


class DrivesPage(SettingsPage):
    title = "Drives"
    icon_name = "drive-harddisk-symbolic"

    def build(self) -> None:
        self._disk_rows: list[Gtk.Widget] = []
        self._bus_rows: list[Gtk.Widget] = []
        self._media_rows: list[Gtk.Widget] = []
        self._moving_disks: dict[str, _DiskMoveState] = {}
        self._compacting_disks: dict[str, _DiskCompactState] = {}
        self._disk_measure_gen = 0
        self.disks_group = self.group(_("Disks"))
        header_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        attach_button = self.button(_("Attach…"), None)
        attach_button.set_tooltip_text(_("Attach an existing qcow2 or raw disk image"))
        attach_button.connect("clicked", lambda *_: self._attach_disk())
        add_button = self.button(None, "list-add-symbolic")
        add_button.set_tooltip_text(_("Create a new disk"))
        add_button.connect("clicked", lambda *_: self._add_disk())
        header_box.append(attach_button)
        header_box.append(add_button)
        self.disks_group.set_header_suffix(header_box)
        self._locked += [attach_button, add_button]

        self._trim_row = Adw.ActionRow(
            title=_("Trim disks"),
            subtitle=_("Ask the guest agent to discard unused blocks (fstrim)"),
        )
        self._trim_btn = self.button(_("Trim"), None)
        self._trim_btn.set_valign(Gtk.Align.CENTER)
        self._trim_btn.connect("clicked", lambda *_: self._trim_disks())
        self._trim_row.add_suffix(self._trim_btn)
        self.disks_group.add(self._trim_row)

        advanced = self.group(_("Advanced"))
        self._bus_expander = Adw.ExpanderRow(
            title=_("Disk bus and details"),
            subtitle=_("Use NVMe or SATA for Windows guests without VirtIO drivers"),
        )
        advanced.add(self._bus_expander)
        self._rebuild_disks()

        self.media_group = self.group(_("Installer media"))
        self._rebuild_media()

    def _rebuild_bus_rows(self) -> None:
        for row in self._bus_rows:
            self._bus_expander.remove(row)
        self._bus_rows.clear()
        bus_labels = {"virtio": "VirtIO", "nvme": "NVMe", "sata": "SATA"}
        bus_options = [bus_labels.get(b, b) for b in DISK_BUSES]
        cache_values = ["", *DISK_CACHE_MODES]
        cache_labels = {
            "": _("Default (writeback)"),
            "writeback": _("Writeback — fastest"),
            "none": _("None — O_DIRECT, safe"),
            "directsync": _("Direct sync — safe, slower"),
            "writethrough": _("Write through — slowest"),
        }
        cache_options = [cache_labels.get(mode, mode) for mode in cache_values]
        for disk in self.vm.disks:
            bus_row = Adw.ComboRow(
                title=_("{} bus").format(disk.id),
                subtitle=_("boot index {} · {} · {}").format(
                    disk.boot_index, disk.format, disk.path
                ),
            )
            bus_row.set_model(Gtk.StringList.new(bus_options))
            bus_row.set_selected(DISK_BUSES.index(disk.bus) if disk.bus in DISK_BUSES else 0)

            def on_bus_changed(combo: Adw.ComboRow, _pspec: object, d: DiskConfig = disk) -> None:
                d.bus = DISK_BUSES[combo.get_selected()]
                self.dialog.save()

            bus_row.connect("notify::selected", on_bus_changed)
            self._bus_expander.add_row(bus_row)
            self._bus_rows.append(bus_row)
            self._locked.append(bus_row)

            cache_row = Adw.ComboRow(
                title=_("{} cache").format(disk.id),
                subtitle=_("Host page cache and flush policy for this disk"),
            )
            cache_row.set_model(Gtk.StringList.new(cache_options))
            selected = cache_values.index(disk.cache) if disk.cache in cache_values else 0
            cache_row.set_selected(selected)

            def on_cache_changed(combo: Adw.ComboRow, _pspec: object, d: DiskConfig = disk) -> None:
                d.cache = cache_values[combo.get_selected()]
                self.dialog.save()

            cache_row.connect("notify::selected", on_cache_changed)
            self._bus_expander.add_row(cache_row)
            self._bus_rows.append(cache_row)
            self._locked.append(cache_row)

    # -- disks --------------------------------------------------------

    def on_lock_changed(self) -> None:
        super().on_lock_changed()
        if hasattr(self, "_trim_btn"):
            # Trimming needs a live running VM (and its guest agent).
            self._trim_btn.set_sensitive(self.dialog.live)

    def _trim_disks(self) -> None:
        manager = self.bridge.manager
        if manager is None or not self.dialog.live:
            return
        vm_id = self.vm.id
        self._trim_btn.set_sensitive(False)

        def done(trimmed: bool) -> None:
            if self.dialog._closed:
                return
            self._trim_btn.set_sensitive(self.dialog.live)
            self.toast(
                _("Disks trimmed") if trimmed else _("Guest agent unavailable; nothing trimmed")
            )

        def failed(exc: BaseException) -> None:
            if self.dialog._closed:
                return
            self._trim_btn.set_sensitive(self.dialog.live)
            self.toast(_("Trim failed: {}").format(_first_line(exc)))

        self.bridge.submit(manager.trim_disks(vm_id), on_done=done, on_error=failed)

    def _export_disk(self, index: int) -> None:
        if index >= len(self.vm.disks):
            return
        if self.vm.disks[index].encrypted:
            self.toast(_("Encrypted disks cannot be exported yet"))
            return
        source = self.store.resolve_path(self.vm, self.vm.disks[index].path)
        dialog = Gtk.FileDialog(title=_("Export disk image"))
        dialog.set_initial_name(f"{source.stem}-export.qcow2")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        image_filter = Gtk.FileFilter()
        image_filter.set_name(_("Disk images (*.qcow2, *.raw, *.vmdk, *.vdi, *.vhd)"))
        for pattern in ("*.qcow2", "*.raw", "*.vmdk", "*.vdi", "*.vhd"):
            image_filter.add_pattern(pattern)
        filters.append(image_filter)
        dialog.set_filters(filters)
        dialog.set_default_filter(image_filter)
        dialog.save(
            self.get_root(), None, lambda d, result: self._on_export_chosen(d, result, source)
        )

    def _on_export_chosen(self, dialog: Gtk.FileDialog, result, source: Path) -> None:
        try:
            chosen = dialog.save_finish(result)
        except GLib.Error:
            return
        raw_path = chosen.get_path()
        if raw_path is None:
            return
        dest = Path(raw_path)
        suffix = dest.suffix.lower().lstrip(".")
        fmt = suffix if suffix in storage.EXPORT_FORMATS else "qcow2"
        self.toast(_("Exporting %s…") % dest.name)
        self.bridge.submit(
            storage.export_disk(source, dest, fmt),
            on_done=lambda _r: self.toast(_("Exported to %s") % dest),
            on_error=lambda exc: self.toast(_("Export failed: %s") % exc),
        )

    def _rebuild_disks(self) -> None:
        _clear_rows(self.disks_group, self._disk_rows)
        self._locked = [w for w in self._locked if w.get_parent() is not None]
        self._disk_measure_gen += 1
        gen = self._disk_measure_gen
        for index, disk in enumerate(self.vm.disks):
            path = self.store.resolve_path(self.vm, disk.path)
            move_state = self._moving_disks.get(disk.id)
            if move_state is not None:
                subtitle, fraction = _format_move_progress(
                    move_state.dest_dir, move_state.copied, move_state.total
                )
                row = Adw.ActionRow(title=path.name, subtitle=subtitle)
                row.set_tooltip_text(str(move_state.dest_dir / path.name))
                progress_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                progress_box.set_valign(Gtk.Align.CENTER)
                spinner = Gtk.Spinner(spinning=True)
                progress_bar = Gtk.ProgressBar()
                progress_bar.set_valign(Gtk.Align.CENTER)
                progress_bar.set_size_request(120, -1)
                progress_bar.set_fraction(fraction)
                progress_box.append(spinner)
                progress_box.append(progress_bar)
                row.add_suffix(progress_box)
                move_state.row = row
                move_state.progress_bar = progress_bar
                self.disks_group.add(row)
                self._disk_rows.append(row)
                continue
            compact_state = self._compacting_disks.get(disk.id)
            if compact_state is not None:
                subtitle, fraction = _format_compact_progress(compact_state.pct)
                row = Adw.ActionRow(title=path.name, subtitle=subtitle)
                row.set_tooltip_text(str(path))
                progress_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                progress_box.set_valign(Gtk.Align.CENTER)
                spinner = Gtk.Spinner(spinning=True)
                progress_bar = Gtk.ProgressBar()
                progress_bar.set_valign(Gtk.Align.CENTER)
                progress_bar.set_size_request(120, -1)
                progress_bar.set_fraction(fraction)
                progress_box.append(spinner)
                progress_box.append(progress_bar)
                row.add_suffix(progress_box)
                compact_state.row = row
                compact_state.progress_bar = progress_bar
                self.disks_group.add(row)
                self._disk_rows.append(row)
                continue
            row = Adw.ActionRow(title=path.name, subtitle=_("Measuring…"), use_markup=False)
            row.set_tooltip_text(str(path))
            measured: list[Gtk.Button] = []
            move = self.button(None, "folder-symbolic")
            move.set_tooltip_text(_("Move disk to another folder"))
            move.set_sensitive(False)
            move.connect("clicked", lambda _b, i=index, r=row: self._move_disk(i, r))
            row.add_suffix(move)
            measured.append(move)
            grow = self.button(None, "view-fullscreen-symbolic")
            grow.set_tooltip_text(_("Grow this disk"))
            grow.set_sensitive(False)
            grow.connect("clicked", lambda _b, i=index: self._grow_disk(i))
            row.add_suffix(grow)
            measured.append(grow)
            export = self.button(None, "document-save-symbolic")
            export.set_tooltip_text(_("Export this disk to another file"))
            export.set_sensitive(False)
            export.connect("clicked", lambda _b, i=index: self._export_disk(i))
            row.add_suffix(export)
            measured.append(export)
            if disk.format == "qcow2":
                compact = self.button(None, "view-restore-symbolic")
                compact.set_tooltip_text(_("Compact disk to reclaim unused space"))
                compact.set_sensitive(False)
                compact.connect("clicked", lambda _b, i=index: self._compact_disk(i))
                row.add_suffix(compact)
                measured.append(compact)
            if len(self.vm.disks) > 1:
                remove = self.button(None, "user-trash-symbolic")
                remove.set_tooltip_text(_("Remove this disk"))
                remove.connect("clicked", lambda _b, i=index: self._remove_disk(i))
                row.add_suffix(remove)
                self._locked.append(remove)
            self.disks_group.add(row)
            self._disk_rows.append(row)
            self._measure_disk(gen, path, disk, row, measured)
        self._rebuild_bus_rows()
        self.update_lock()

    def _measure_disk(
        self,
        gen: int,
        path: Path,
        disk: DiskConfig,
        row: Adw.ActionRow,
        buttons: list[Gtk.Button],
    ) -> None:
        """Fill in a disk row's size and action sensitivity off the GTK thread."""

        def measure() -> tuple[bool, int, int | None]:
            exists = path.is_file()
            try:
                actual = path.stat().st_size if exists else 0
            except OSError:
                return False, 0, None
            virtual = (
                storage.qcow2_virtual_size(path)
                if exists and disk.format == "qcow2"
                else (actual if exists else None)
            )
            return exists, actual, virtual

        def done(result: tuple[bool, int, int | None]) -> None:
            if self.dialog._closed or gen != self._disk_measure_gen:
                return
            exists, actual, virtual = result
            external = not self.store.is_internal_path(self.vm, path)
            if not exists:
                subtitle = _("Disk missing (drive unmounted?) · {}").format(path)
            elif virtual is not None:
                loc = f" · {path.parent}" if external else ""
                tag = " · attached" if not disk.managed else ""
                if disk.encrypted:
                    tag += " · encrypted"
                subtitle = (
                    f"{storage.format_bytes(virtual)} virtual · "
                    f"{storage.format_bytes(actual)} on disk{tag}{loc}"
                )
            else:
                subtitle = f"{storage.format_bytes(actual)} on disk"
            row.set_subtitle(subtitle)
            for btn in buttons:
                btn.set_sensitive(exists)
            if exists:
                self._locked.extend(buttons)
                self.update_lock()

        def failed(_exc: BaseException) -> None:
            if self.dialog._closed or gen != self._disk_measure_gen:
                return
            row.set_subtitle(_("Disk missing (drive unmounted?) · {}").format(path))

        self.bridge.submit(asyncio.to_thread(measure), on_done=done, on_error=failed)

    def _next_disk_slot(self) -> int:
        used = {d.id for d in self.vm.disks}
        index = len(self.vm.disks)
        while f"d{index}" in used:
            index += 1
        return index

    def _add_disk(self) -> None:
        chosen_dir: list[Path | None] = [self.store.default_disks_dir()]
        dialog = Adw.AlertDialog(heading=_("Add disk"), body=_("Create a new qcow2 disk image:"))
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        spin = Adw.SpinRow.new_with_range(1, 1024, 1)
        spin.set_title(_("Size (GB)"))
        spin.set_value(16)
        box.append(spin)
        encrypt = Adw.SwitchRow(
            title=_("Encrypt disk (LUKS)"),
            subtitle=_("The key is stored in the VM folder with 0600 permissions"),
        )
        box.append(encrypt)

        loc_row = Adw.ActionRow(title=_("Location"))

        def sync_loc() -> None:
            loc_row.set_subtitle(
                str(chosen_dir[0]) if chosen_dir[0] is not None else _("Default (VM folder)")
            )

        sync_loc()
        pick = self.button(_("Choose…"), None)

        def pick_folder(*_args) -> None:
            fd = Gtk.FileDialog(title=_("Choose disk folder"))

            def on_done(d: Gtk.FileDialog, res) -> None:
                try:
                    folder = d.select_folder_finish(res)
                except GLib.Error:
                    return
                if folder.get_path():
                    chosen_dir[0] = Path(folder.get_path())
                    sync_loc()

            fd.select_folder(self.dialog.window, None, on_done)

        pick.connect("clicked", pick_folder)
        loc_row.add_suffix(pick)
        box.append(loc_row)

        dialog.set_extra_child(box)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("create", _("Create"))
        dialog.set_response_appearance("create", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("create")

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            if response == "create":
                self.create_disk(
                    int(spin.get_value()),
                    base_dir=chosen_dir[0],
                    encrypted=encrypt.get_active(),
                )

        dialog.connect("response", on_response)
        dialog.present(self.dialog)

    def create_disk(
        self, size_gb: int, *, base_dir: Path | None = None, encrypted: bool = False
    ) -> None:
        index = self._next_disk_slot()
        disk_id = f"d{index}"
        filename = f"disk{index}.qcow2"
        path = (
            base_dir / self.vm.id / filename
            if base_dir is not None
            else self.store.vm_dir(self.vm.id) / "disks" / filename
        )
        stored = self.store.relative_path(self.vm, path)
        bus = self.vm.disks[0].bus if self.vm.disks else "virtio"
        new_disk = DiskConfig(
            id=disk_id,
            path=stored,
            bus=bus,
            boot_index=0,
            managed=True,
            encrypted=encrypted,
        )

        def done(_result: object) -> None:
            self.vm.disks.append(new_disk)
            if not self.dialog.save():
                self.vm.disks = [d for d in self.vm.disks if d.id != disk_id]
                with contextlib.suppress(OSError):
                    path.unlink(missing_ok=True)
                return
            if not self.dialog._closed:
                self.toast(_("Created {}").format(path.name))
                self._rebuild_disks()

        def failed(exc: BaseException) -> None:
            if not self.dialog._closed:
                self.toast(_("Could not create the disk: {}").format(exc))
                self._rebuild_disks()

        if encrypted:
            key_path = storage.disk_key_path(self.store.vm_dir(self.vm.id), disk_id)
            coro = storage.create_encrypted_disk(path, size_gb, key_path)
        else:
            coro = storage.create_disk(path, size_gb)
        self.bridge.submit(coro, on_done=done, on_error=failed)

    def _attach_disk(self) -> None:
        dialog = Gtk.FileDialog(title=_("Attach an existing disk image"))
        filters = Gio.ListStore.new(Gtk.FileFilter)
        disk_filter = Gtk.FileFilter()
        disk_filter.set_name(_("Disk images (*.qcow2, *.raw, *.img)"))
        for pattern in ("*.qcow2", "*.raw", "*.img"):
            disk_filter.add_pattern(pattern)
        filters.append(disk_filter)
        dialog.set_filters(filters)
        dialog.set_default_filter(disk_filter)
        dialog.open(self.dialog.window, None, self._on_attach_disk_chosen)

    def _on_attach_disk_chosen(self, dialog: Gtk.FileDialog, result) -> None:
        try:
            file = dialog.open_finish(result)
        except GLib.Error:
            return
        raw_path = file.get_path()
        if not raw_path:
            return
        path = Path(raw_path).resolve()
        existing_paths = {self.store.resolve_path(self.vm, d.path).resolve() for d in self.vm.disks}
        if path in existing_paths:
            self.toast(_("That disk image is already attached to this VM"))
            return
        index = self._next_disk_slot()
        fmt = storage.detect_disk_format(path)
        stored = self.store.relative_path(self.vm, path)
        bus = self.vm.disks[0].bus if self.vm.disks else "virtio"
        self.vm.disks.append(
            DiskConfig(
                id=f"d{index}", path=stored, format=fmt, bus=bus, boot_index=0, managed=False
            )
        )
        self.dialog.save()
        self.toast(_("Attached {} ({})").format(path.name, fmt))
        self._rebuild_disks()

    def _move_disk(self, index: int, row: Adw.ActionRow | None = None) -> None:
        disk = self.vm.disks[index]
        disk_id = disk.id
        if disk_id in self._moving_disks:
            return
        src = self.store.resolve_path(self.vm, disk.path)
        if not src.is_file():
            self.toast(_("Disk file is missing and cannot be moved"))
            return
        dialog = Gtk.FileDialog(title=_("Move {} to folder").format(src.name))
        with contextlib.suppress(Exception):
            dialog.set_initial_folder(Gio.File.new_for_path(str(src.parent)))

        def on_chosen(fd: Gtk.FileDialog, result) -> None:
            try:
                folder = fd.select_folder_finish(result)
            except GLib.Error as exc:
                if not exc.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                    self.toast(_("Could not choose folder: {}").format(exc.message))
                return
            dest_dir_str = folder.get_path()
            if not dest_dir_str:
                self.toast(_("Selected folder is not a local path"))
                return
            dest_dir = Path(dest_dir_str)
            if self.store.is_internal_path(self.vm, dest_dir) or dest_dir.name == self.vm.id:
                dst = dest_dir / src.name
            else:
                dst = dest_dir / self.vm.id / src.name
            if dst.resolve() == src.resolve():
                self.toast(_("Disk is already in that location"))
                return

            try:
                total_bytes = src.stat().st_size
            except OSError:
                total_bytes = 0
            self._moving_disks[disk_id] = _DiskMoveState(
                dest_dir=dst.parent,
                copied=0,
                total=total_bytes,
            )
            self._rebuild_disks()
            self.toast(_("Moving {}…").format(src.name))

            last_report = 0.0
            last_pct = -1

            def on_progress(copied: int, total: int) -> None:
                nonlocal last_report, last_pct
                now = time.monotonic()
                pct = int(copied * 100 / total) if total > 0 else 0
                if copied not in (0, total) and pct == last_pct and (now - last_report) < 0.1:
                    return
                last_report = now
                last_pct = pct

                def apply() -> bool:
                    current = self._moving_disks.get(disk_id)
                    if current is None:
                        return GLib.SOURCE_REMOVE
                    current.copied = copied
                    current.total = total
                    subtitle, fraction = _format_move_progress(current.dest_dir, copied, total)
                    if current.row is not None:
                        current.row.set_subtitle(subtitle)
                    if current.progress_bar is not None:
                        current.progress_bar.set_fraction(fraction)
                    return GLib.SOURCE_REMOVE

                GLib.idle_add(apply)

            def done(_r: object) -> None:
                self._moving_disks.pop(disk_id, None)
                target = next((d for d in self.vm.disks if d.id == disk_id), None)
                if target is not None:
                    target.path = self.store.relative_path(self.vm, dst)
                    self.dialog.save()
                self.toast(_("Moved {} to {}").format(src.name, dst.parent))
                self._rebuild_disks()

            def failed(exc: BaseException) -> None:
                self._moving_disks.pop(disk_id, None)
                self.toast(_("Move failed: {}").format(exc))
                self._rebuild_disks()

            self.bridge.submit(
                storage.move_disk(src, dst, on_progress=on_progress),
                on_done=done,
                on_error=failed,
            )

        dialog.select_folder(self.dialog.window, None, on_chosen)

    def _grow_disk(self, index: int) -> None:
        if index >= len(self.vm.disks):
            return
        disk = self.vm.disks[index]
        disk_id = disk.id
        path = self.store.resolve_path(self.vm, disk.path)
        if disk.format == "qcow2":
            current = storage.qcow2_virtual_size(path) or 0
        else:
            try:
                current = path.stat().st_size
            except OSError:
                current = 0
        dialog = Adw.AlertDialog(heading=_("Grow disk"), body=_("New virtual size (GB):"))
        spin = Adw.SpinRow.new_with_range(max(1, current // GB + 1), 4096, 1)
        spin.set_title(_("Size (GB)"))
        spin.set_value(current // GB + 8)
        dialog.set_extra_child(spin)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("grow", _("Grow"))
        dialog.set_response_appearance("grow", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("grow")

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            if response != "grow" or self.dialog.running:
                return
            current_idx = next((i for i, d in enumerate(self.vm.disks) if d.id == disk_id), None)
            if current_idx is not None:
                self.grow_disk_to(current_idx, int(spin.get_value()))

        dialog.connect("response", on_response)
        dialog.present(self.dialog)

    def grow_disk_to(self, index: int, size_gb: int) -> None:
        path = self.store.resolve_path(self.vm, self.vm.disks[index].path)

        def done(_result: object) -> None:
            self.toast(_("{} is now {} GB").format(path.name, size_gb))
            self._rebuild_disks()

        def failed(exc: BaseException) -> None:
            self.toast(_("Could not grow the disk: {}").format(exc))

        self.bridge.submit(storage.resize_disk(path, size_gb), on_done=done, on_error=failed)

    def _compact_disk(self, index: int) -> None:
        disk = self.vm.disks[index]
        disk_id = disk.id
        if disk_id in self._compacting_disks or disk_id in self._moving_disks:
            return
        if disk.encrypted:
            self.toast(_("Encrypted disks cannot be compacted yet"))
            return
        path = self.store.resolve_path(self.vm, disk.path)
        if not path.is_file():
            self.toast(_("Disk file is missing and cannot be compacted"))
            return
        try:
            actual = path.stat().st_size
        except OSError:
            actual = 0
        free = storage.free_space_bytes(path.parent)
        if free is not None and actual > 0 and free < actual:
            self.toast(
                _("Not enough free space to compact {} (need ~{})").format(
                    path.name, storage.format_bytes(actual)
                )
            )
            return

        dialog = Adw.AlertDialog(
            heading=_("Compact {}?").format(path.name),
            body=_(
                "Rewrites the qcow2 image to reclaim unused space. "
                "Requires temporary free space equal to the current file size "
                "and is not supported while internal snapshots exist."
            ),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("compact", _("Compact"))
        dialog.set_response_appearance("compact", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("compact")

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            if response == "compact":
                self._start_compact_disk(disk_id, path)

        dialog.connect("response", on_response)
        dialog.present(self.dialog)

    def _start_compact_disk(self, disk_id: str, path: Path) -> None:
        self._compacting_disks[disk_id] = _DiskCompactState(pct=0.0)
        self._rebuild_disks()
        self.toast(_("Compacting {}…").format(path.name))

        last_report = 0.0
        last_pct = -1

        def on_progress(pct: float) -> None:
            nonlocal last_report, last_pct
            now = time.monotonic()
            whole = int(pct)
            if whole not in (0, 100) and whole == last_pct and (now - last_report) < 0.1:
                return
            last_report = now
            last_pct = whole

            def apply() -> bool:
                current = self._compacting_disks.get(disk_id)
                if current is None:
                    return GLib.SOURCE_REMOVE
                current.pct = pct
                subtitle, fraction = _format_compact_progress(pct)
                if current.row is not None:
                    current.row.set_subtitle(subtitle)
                if current.progress_bar is not None:
                    current.progress_bar.set_fraction(fraction)
                return GLib.SOURCE_REMOVE

            GLib.idle_add(apply)

        def done(result: tuple[int, int]) -> None:
            self._compacting_disks.pop(disk_id, None)
            before, after = result
            saved = before - after
            if saved > 0:
                self.toast(
                    _("Compacted {} (saved {})").format(path.name, storage.format_bytes(saved))
                )
            else:
                self.toast(_("{} is already compact").format(path.name))
            self._rebuild_disks()
            self.dialog.window.detail.refresh_preview()
            if self.dialog.window.detail.vm is not None:
                self.dialog.window.detail._update_disk_card()

        def failed(exc: BaseException) -> None:
            self._compacting_disks.pop(disk_id, None)
            self.toast(_("Compact failed: {}").format(exc))
            self._rebuild_disks()

        self.bridge.submit(
            storage.compact_disk(path, on_progress=on_progress),
            on_done=done,
            on_error=failed,
        )

    def _remove_disk(self, index: int) -> None:
        if index >= len(self.vm.disks):
            return
        disk = self.vm.disks[index]
        disk_id = disk.id
        path = self.store.resolve_path(self.vm, disk.path)
        external = not self.store.is_internal_path(self.vm, path)
        if external or not disk.managed:
            body = _("Detach {} from this VM. Location:\n{}").format(path.name, path)
        else:
            body = _("The disk file and its snapshots will be deleted permanently.")
        dialog = Adw.AlertDialog(heading=_("Remove {}?").format(path.name), body=body)
        delete_check: Gtk.CheckButton | None = None
        if external or not disk.managed:
            delete_check = Gtk.CheckButton(label=_("Also delete disk image file from disk"))
            delete_check.set_active(disk.managed)
            dialog.set_extra_child(delete_check)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("remove", _("Remove"))
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            if response != "remove" or self.dialog.running:
                return
            current_idx = next((i for i, d in enumerate(self.vm.disks) if d.id == disk_id), None)
            if current_idx is not None:
                unlink = delete_check.get_active() if delete_check is not None else True
                self.delete_disk(current_idx, unlink_file=unlink)

        dialog.connect("response", on_response)
        dialog.present(self.dialog)

    def delete_disk(self, index: int, *, unlink_file: bool = True) -> None:
        disk = self.vm.disks[index]
        path = self.store.resolve_path(self.vm, disk.path)
        removed = self.vm.disks.pop(index)
        if not self.dialog.save():
            self.vm.disks.insert(index, removed)
            return
        if unlink_file:
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)
            if removed.encrypted:
                with contextlib.suppress(OSError, ValueError):
                    key_path = storage.disk_key_path(self.store.vm_dir(self.vm.id), removed.id)
                    key_path.unlink(missing_ok=True)
        self._rebuild_disks()

    # -- media ---------------------------------------------------------

    def _installer_media(self) -> MediaConfig | None:
        for item in self.vm.media:
            if not virtio.is_virtio_media(item) and not unattend.is_unattend_media(item):
                return item
        return None

    def _virtio_media(self) -> MediaConfig | None:
        for item in self.vm.media:
            if virtio.is_virtio_media(item):
                return item
        return None

    def _rebuild_media(self) -> None:
        _clear_rows(self.media_group, self._media_rows)
        media = self._installer_media()
        row = Adw.ActionRow(use_markup=False)
        if media and media.attached:
            row.set_title(Path(media.path).name)
            row.set_subtitle(media.path)
            change = self.button(_("Change"), None)
            change.connect("clicked", lambda *_: self._choose_iso())
            detach = self.button(_("Detach"), None)
            detach.connect("clicked", lambda *_: self._detach_iso())
            row.add_suffix(change)
            row.add_suffix(detach)
            self._locked += [change, detach]
        else:
            row.set_title(_("No installer attached"))
            row.set_subtitle(_("Attach an ISO to boot from it"))
            attach = self.button(_("Attach ISO"), None)
            attach.connect("clicked", lambda *_: self._choose_iso())
            row.add_suffix(attach)
            self._locked.append(attach)
        self.media_group.add(row)
        self._media_rows.append(row)

        virtio_entry = self._virtio_media()
        vrow = Adw.ActionRow(use_markup=False)
        if virtio_entry and virtio_entry.attached:
            vrow.set_title(_("VirtIO drivers ISO"))
            vrow.set_subtitle(virtio_entry.path)
            vdetach = self.button(_("Detach"), None)
            vdetach.connect("clicked", lambda *_: self._detach_virtio_iso())
            vrow.add_suffix(vdetach)
            self._locked.append(vdetach)
        else:
            cached = virtio.find_virtio_iso(self.store.paths)
            vrow.set_title(_("VirtIO drivers ISO"))
            if cached is not None:
                vrow.set_subtitle(_("Cached virtio-win.iso ready for Windows guests"))
                vattach = self.button(_("Attach"), None)
            else:
                vrow.set_subtitle(_("Download virtio-win.iso from Fedora for Windows guests"))
                vattach = self.button(_("Download & attach"), None)
            vattach.connect("clicked", lambda btn: self._attach_virtio_iso(btn, vrow))
            vrow.add_suffix(vattach)
            self._locked.append(vattach)
        self.media_group.add(vrow)
        self._media_rows.append(vrow)
        self.update_lock()

    def _attach_virtio_iso(self, btn: Gtk.Button, row: Adw.ActionRow) -> None:
        cached = virtio.find_virtio_iso(self.store.paths)
        if cached is not None:
            virtio.attach_virtio_iso(self.vm, cached)
            self.dialog.save()
            self._rebuild_media()
            return

        btn.set_sensitive(False)
        btn.set_label(_("Downloading…"))

        def on_progress(downloaded: int, total: int | None) -> None:
            if self.dialog._closed:
                return
            if total and total > 0:
                pct = min(100, int(downloaded * 100 / total))
                text = _("Downloading… %d%%") % pct
            else:
                text = _("Downloading… %s") % storage.format_bytes(downloaded)
            def _set_sub(t: str = text) -> bool:
                if not self.dialog._closed:
                    row.set_subtitle(t)
                return False

            GLib.idle_add(_set_sub)

        def on_done(iso_path: Path) -> None:
            if self.dialog._closed:
                return
            virtio.attach_virtio_iso(self.vm, iso_path)
            self.dialog.save()
            self._rebuild_media()

        def on_error(exc: BaseException) -> None:
            if self.dialog._closed:
                return
            self.toast(_("Could not download VirtIO drivers: {}").format(exc))
            self._rebuild_media()

        self.dialog.window.bridge.submit(
            virtio.ensure_virtio_iso(self.store.paths, on_progress=on_progress),
            on_done=on_done,
            on_error=on_error,
        )

    def _detach_virtio_iso(self) -> None:
        virtio.detach_virtio_iso(self.vm)
        self.dialog.save()
        self._rebuild_media()

    def _choose_iso(self) -> None:
        dialog = Gtk.FileDialog(title=_("Choose an installer ISO"))
        filters = Gio.ListStore.new(Gtk.FileFilter)
        iso_filter = Gtk.FileFilter()
        iso_filter.set_name(_("Disk images"))
        iso_filter.add_pattern("*.iso")
        iso_filter.add_pattern("*.img")
        filters.append(iso_filter)
        dialog.set_filters(filters)
        dialog.set_default_filter(iso_filter)
        dialog.open(self.dialog.window, None, self._on_iso_chosen)

    def _on_iso_chosen(self, dialog: Gtk.FileDialog, result) -> None:
        try:
            file = dialog.open_finish(result)
        except GLib.Error:
            return
        path = file.get_path()
        if path is None:
            return
        installer = self._installer_media()
        if installer is not None:
            installer.path = path
            installer.attached = True
        else:
            self.vm.media.insert(0, MediaConfig(id="cd0", type="cdrom", path=path))
        self.dialog.save()
        self._rebuild_media()

    def _detach_iso(self) -> None:
        self.vm.media = [
            item
            for item in self.vm.media
            if virtio.is_virtio_media(item) or unattend.is_unattend_media(item)
        ]
        self.dialog.save()
        self._rebuild_media()


class SharingPage(SettingsPage):
    title = "Sharing"
    icon_name = "folder-publicshare-symbolic"

    def build(self) -> None:
        self._share_rows: list[Gtk.Widget] = []
        self._help_rows: list[Gtk.Widget] = []
        self._share_locked: list[Gtk.Widget] = []

        if host.find_virtiofsd() is None:
            warn_group = self.group()
            warn = Adw.ActionRow(
                title=_("virtiofsd is not installed"),
                subtitle=_(
                    "Install virtiofsd (or set RUNCITER_VIRTIOFSD) to share folders with guests."
                ),
            )
            warn.add_prefix(Gtk.Image.new_from_icon_name("dialog-warning-symbolic"))
            warn_group.add(warn)

        self.shares_group = self.group(_("Shared folders"))
        self.shares_group.set_description(
            _("Expose host directories to the guest using virtiofs (no root required).")
        )
        add_btn = Gtk.Button(label=_("Add Folder…"))
        add_btn.add_css_class("pill-button")
        add_btn.set_valign(Gtk.Align.CENTER)
        add_btn.connect("clicked", lambda *_: self._choose_folder())
        self._locked.append(add_btn)
        self.shares_group.set_header_suffix(add_btn)

        self.help_group = self.group(_("Mounting in guest"))

        self._rebuild_shares()

    def on_lock_changed(self) -> None:
        running = self.dialog.running
        for widget in self._share_locked:
            widget.set_sensitive(not running)

    def _rebuild_shares(self) -> None:
        _clear_rows(self.shares_group, self._share_rows)
        _clear_rows(self.help_group, self._help_rows)
        self._share_locked.clear()

        if not self.vm.shares:
            empty = Adw.ActionRow(
                title=_("No shared folders"),
                subtitle=_("Click Add Folder… to share a host directory with this VM."),
            )
            self.shares_group.add(empty)
            self._share_rows.append(empty)
            self.help_group.set_visible(False)
            self.update_lock()
            return

        for share in self.vm.shares:
            exp = Adw.ExpanderRow(title=share.tag, use_markup=False)
            host_path = Path(share.path).expanduser()
            mode_label = _("Read-only") if share.read_only else _("Read & write")
            if not host_path.is_dir():
                exp.set_subtitle(f"{share.path} · {_('folder missing')}")
                exp.add_prefix(Gtk.Image.new_from_icon_name("dialog-warning-symbolic"))
            else:
                exp.set_subtitle(f"{share.path} · {mode_label}")
                exp.add_prefix(Gtk.Image.new_from_icon_name("folder-symbolic"))

            enabled_sw = Gtk.Switch(active=share.enabled, valign=Gtk.Align.CENTER)
            enabled_sw.set_tooltip_text(_("Enable or disable this shared folder"))
            enabled_sw.connect("notify::active", self._on_toggle_enabled, share)
            exp.add_suffix(enabled_sw)
            self._share_locked.append(enabled_sw)

            tag_row = Adw.EntryRow(title=_("Mount tag"))
            tag_row.set_text(share.tag)
            tag_row.set_show_apply_button(True)
            tag_row.connect("apply", self._on_tag_apply, share, exp)
            exp.add_row(tag_row)
            self._share_locked.append(tag_row)

            ro_row = Adw.SwitchRow(
                title=_("Read-only"),
                subtitle=_("Prevent the guest from modifying files in this folder"),
                active=share.read_only,
            )
            ro_row.connect("notify::active", self._on_toggle_ro, share)
            exp.add_row(ro_row)
            self._share_locked.append(ro_row)

            rm_row = Adw.ActionRow(title=_("Remove shared folder"))
            rm_btn = Gtk.Button(label=_("Remove"), valign=Gtk.Align.CENTER)
            rm_btn.add_css_class("destructive-action")
            rm_btn.connect("clicked", lambda _b, sid=share.id: self.remove_share(sid))
            rm_row.add_suffix(rm_btn)
            exp.add_row(rm_row)
            self._share_locked.append(rm_btn)

            self.shares_group.add(exp)
            self._share_rows.append(exp)

        enabled = [s for s in self.vm.shares if s.enabled]
        if enabled:
            self.help_group.set_visible(True)
            for share in enabled:
                cmd = virtiofs.linux_mount_command(share.tag)
                row = Adw.ActionRow(
                    title=_("Linux · {}").format(share.tag),
                    subtitle=cmd,
                    use_markup=False,
                )
                row.set_subtitle_selectable(True)
                copy_btn = Gtk.Button(
                    icon_name="edit-copy-symbolic",
                    valign=Gtk.Align.CENTER,
                    tooltip_text=_("Copy mount command"),
                )
                copy_btn.add_css_class("flat")
                copy_btn.connect("clicked", lambda _b, text=cmd: self._copy_text(text))
                row.add_suffix(copy_btn)
                self.help_group.add(row)
                self._help_rows.append(row)

            win_row = Adw.ActionRow(
                title=_("Windows guests"),
                subtitle=_(
                    "Install WinFsp and the VirtIO-FS driver from virtio-win.iso (Drives tab), "
                    "then start the VirtIO-FS Service."
                ),
            )
            self.help_group.add(win_row)
            self._help_rows.append(win_row)
        else:
            self.help_group.set_visible(False)

        self.update_lock()

    def _copy_text(self, text: str) -> None:
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set(text)
            self.dialog.add_toast(Adw.Toast(title=_("Copied mount command")))

    def _on_toggle_enabled(self, switch: Gtk.Switch, _param, share: SharedDirConfig) -> None:
        share.enabled = switch.get_active()
        self.dialog.save()
        self._rebuild_shares()

    def _on_toggle_ro(self, row: Adw.SwitchRow, _param, share: SharedDirConfig) -> None:
        share.read_only = row.get_active()
        self.dialog.save()
        self._rebuild_shares()

    def _on_tag_apply(
        self, row: Adw.EntryRow, share: SharedDirConfig, exp: Adw.ExpanderRow
    ) -> None:
        previous = share.tag
        share.tag = row.get_text().strip()
        if self.dialog.save():
            exp.set_title(share.tag)
            self._rebuild_shares()
        else:
            share.tag = previous
            row.set_text(previous)

    def add_share(self, path: str | Path, *, read_only: bool = False) -> bool:
        resolved = Path(path).expanduser()
        tag = virtiofs.default_tag(resolved, (s.tag for s in self.vm.shares))
        share = SharedDirConfig(
            id=virtiofs.next_share_id(self.vm.shares),
            path=str(resolved),
            tag=tag,
            read_only=read_only,
            enabled=True,
        )
        self.vm.shares.append(share)
        if not self.dialog.save():
            self.vm.shares.pop()
            return False
        self._rebuild_shares()
        return True

    def remove_share(self, share_id: str) -> None:
        self.vm.shares = [s for s in self.vm.shares if s.id != share_id]
        self.dialog.save()
        self._rebuild_shares()

    def _choose_folder(self) -> None:
        dialog = Gtk.FileDialog(title=_("Choose a folder to share"))
        dialog.select_folder(self.dialog.window, None, self._on_folder_chosen)

    def _on_folder_chosen(self, dialog: Gtk.FileDialog, result) -> None:
        try:
            folder = dialog.select_folder_finish(result)
        except GLib.Error:
            return
        path = folder.get_path()
        if path is not None:
            self.add_share(path)


class NetworkPage(SettingsPage):
    title = "Network"
    icon_name = "network-wired-symbolic"

    def build(self) -> None:
        self._port_rows: list[Gtk.Widget] = []
        nic = self.vm.nics[0] if self.vm.nics else None

        adapter = self.group(_("Adapter"))
        if nic is None:
            adapter.add(self.action(_("No network adapter"), _("Re-create the VM to add one")))
            self.nic = None
        else:
            self.nic = nic
            mode_index = {"user": 0, "bridge": 1, "none": 2}.get(nic.mode, 0)
            self.mode_row = self.combo(
                adapter,
                _("Mode"),
                [_("User (NAT)"), _("Bridge"), _("None")],
                mode_index,
                self._set_mode,
                default=0,
            )
            self.bridge_row = self.entry(
                adapter,
                _("Bridge interface (e.g. virbr0)"),
                nic.bridge,
                lambda value: setattr(nic, "bridge", value.strip()),
                default="",
                validator=(
                    lambda: (
                        _("Bridge mode needs a bridge interface")
                        if nic.mode == "bridge" and not nic.bridge.strip()
                        else None
                    )
                ),
            )
            mac_row = Adw.ActionRow(title=_("MAC address"), subtitle=nic.mac)
            copy_mac = self.button(None, "edit-copy-symbolic")
            copy_mac.set_tooltip_text(_("Copy MAC address"))
            copy_mac.connect("clicked", lambda *_: self._copy_mac())
            regenerate = self.button(None, "view-refresh-symbolic")
            regenerate.set_tooltip_text(_("Generate a new MAC address"))
            regenerate.connect("clicked", lambda *_: self._regenerate_mac(mac_row))
            mac_row.add_suffix(copy_mac)
            mac_row.add_suffix(regenerate)
            adapter.add(mac_row)
            self._locked.append(regenerate)
            nic_models = ["virtio-net-pci", "e1000e"]
            if nic.model not in nic_models:
                nic_models.append(nic.model)
            model_labels = {
                "virtio-net-pci": _("VirtIO (virtio-net-pci)"),
                "e1000e": _("Intel e1000e (Windows-compatible)"),
            }
            self.model_row = self.combo(
                adapter,
                _("Model"),
                [model_labels.get(m, m) for m in nic_models],
                nic_models.index(nic.model),
                lambda idx, models=nic_models: setattr(nic, "model", models[idx]),
            )

        self.ports_group = self.group(_("Port forwarding"))
        add_button = self.button(None, "list-add-symbolic")
        add_button.set_tooltip_text(_("Add a port forward"))
        add_button.connect("clicked", lambda *_: self._add_forward())
        self.ports_group.set_header_suffix(add_button)
        self._locked.append(add_button)
        self._rebuild_ports()
        self._sync_mode_rows()

    def _set_mode(self, index: int) -> None:
        if self.nic is not None:
            self.nic.mode = ("user", "bridge", "none")[index]
            if self.nic.mode == "bridge" and not self.nic.bridge:
                bridges = host.list_bridge_interfaces()
                self.nic.bridge = bridges[0] if bridges else ""
                if hasattr(self, "bridge_row"):
                    self.bridge_row.set_text(self.nic.bridge)
        self._sync_mode_rows()
        if hasattr(self, "ports_group"):
            self._rebuild_ports()

    def _sync_mode_rows(self) -> None:
        if self.nic is None:
            return
        if hasattr(self, "bridge_row"):
            self.bridge_row.set_visible(self.nic.mode == "bridge")
        if hasattr(self, "ports_group"):
            self.ports_group.set_visible(self.nic.mode == "user")

    def _copy_mac(self) -> None:
        if self.nic is None:
            return
        self.dialog.window.get_clipboard().set(self.nic.mac)
        self.toast(_("Copied MAC address"))

    def _regenerate_mac(self, row: Adw.ActionRow) -> None:
        from runciter.core.models import new_mac

        if self.nic is None:
            return
        self.nic.mac = new_mac()
        row.set_subtitle(self.nic.mac)
        self.dialog.save()

    def _rebuild_ports(self) -> None:
        _clear_rows(self.ports_group, self._port_rows)
        self._locked = [w for w in self._locked if w.get_parent() is not None]
        if self.nic is None or not self.nic.hostfwd:
            empty = self.action(
                _("No port forwards"), _("The guest is reachable at its NAT address")
            )
            self.ports_group.add(empty)
            self._port_rows.append(empty)
            self.update_lock()
            return
        for index, rule in enumerate(self.nic.hostfwd):
            row = Adw.ActionRow(
                title=f"{rule.proto.upper()} {rule.host_port} → {rule.guest_port}",
                subtitle=_("127.0.0.1:{} forwards to guest port {}").format(
                    rule.host_port, rule.guest_port
                ),
            )
            remove = self.button(None, "user-trash-symbolic")
            remove.set_tooltip_text(_("Remove this forward"))
            remove.connect("clicked", lambda _b, i=index: self._remove_forward(i))
            row.add_suffix(remove)
            self._locked.append(remove)
            self.ports_group.add(row)
            self._port_rows.append(row)
        self.update_lock()

    def _add_forward(self) -> None:
        if self.nic is None:
            return
        dialog = Adw.AlertDialog(heading=_("Add port forward"))
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        proto = Adw.ComboRow()
        proto.set_title(_("Protocol"))
        proto.set_model(Gtk.StringList.new(["TCP", "UDP"]))
        host_spin = Adw.SpinRow.new_with_range(1, 65535, 1)
        host_spin.set_title(_("Host port"))
        host_spin.set_value(2222)
        guest_spin = Adw.SpinRow.new_with_range(1, 65535, 1)
        guest_spin.set_title(_("Guest port"))
        guest_spin.set_value(22)
        box.append(proto)
        box.append(host_spin)
        box.append(guest_spin)
        dialog.set_extra_child(box)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("add", _("Add"))
        dialog.set_response_appearance("add", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("add")

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            if response == "add":
                self.create_forward(
                    "tcp" if proto.get_selected() == 0 else "udp",
                    int(host_spin.get_value()),
                    int(guest_spin.get_value()),
                )

        dialog.connect("response", on_response)
        dialog.present(self.dialog)

    def create_forward(self, proto: str, host_port: int, guest_port: int) -> bool:
        if self.nic is None:
            return False
        self.nic.hostfwd.append(HostFwd(proto=proto, host_port=host_port, guest_port=guest_port))
        try:
            self.vm.validate()
        except ValidationError as exc:
            self.nic.hostfwd.pop()
            self.toast(str(exc))
            return False
        self.dialog.save()
        self._rebuild_ports()
        return True

    def _remove_forward(self, index: int) -> None:
        if self.nic is None:
            return
        self.nic.hostfwd.pop(index)
        self.dialog.save()
        self._rebuild_ports()

    def on_lock_changed(self) -> None:
        super().on_lock_changed()
        if self.nic is not None:
            user_mode = self.nic.mode == "user"
            for child in _children(self.ports_group):
                child.set_sensitive(not self.dialog.running and user_mode)


class DisplayPage(SettingsPage):
    title = "Display & Audio"
    icon_name = "video-display-symbolic"

    def build(self) -> None:
        graphics = self.group(_("Graphics"))
        self.combo(
            graphics,
            _("OpenGL acceleration"),
            [_("Automatic"), _("Always on"), _("Off")],
            {"auto": 0, "on": 1, "off": 2}[self.vm.display.gl],
            lambda index: setattr(self.vm.display, "gl", ("auto", "on", "off")[index]),
            subtitle=_("Uses the GPU when a DRM render node is available"),
            default=0,
        )
        self._width_row = self.spin(
            graphics,
            _("Console width"),
            320,
            16384,
            1,
            self.vm.display.width,
            lambda value: setattr(self.vm.display, "width", int(value)),
            subtitle=_("Initial guest resolution hint"),
            default=1920,
        )
        self._height_row = self.spin(
            graphics,
            _("Console height"),
            200,
            16384,
            1,
            self.vm.display.height,
            lambda value: setattr(self.vm.display, "height", int(value)),
            default=1080,
        )
        presets_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        presets_box.set_valign(Gtk.Align.CENTER)
        for w, h in ((1280, 720), (1920, 1080), (2560, 1440)):
            chip = Gtk.Button(label=f"{w}×{h}")
            chip.add_css_class("ram-chip")
            chip.connect("clicked", lambda _b, ww=w, hh=h: self._apply_resolution(ww, hh))
            presets_box.append(chip)
        res_row = Adw.ActionRow(title=_("Resolution presets"))
        res_row.add_suffix(presets_box)
        graphics.add(res_row)
        self._locked.append(res_row)

        audio = self.group(_("Audio"))
        self._audio_enabled_row = self.switch(
            audio,
            _("Enable audio"),
            _("Route guest sound output to the host audio server"),
            self.vm.audio.enabled,
            self._on_audio_enabled,
        )
        self._audio_model_row = self.combo(
            audio,
            _("Audio device"),
            [_("Intel HDA (recommended)"), _("VirtIO Sound")],
            {"hda": 0, "virtio": 1}.get(self.vm.audio.model, 0),
            self._on_audio_model,
            subtitle=_("Intel HDA works out of the box on Linux, Windows and FreeBSD"),
            default=0,
        )
        self._audio_mic_row = self.switch(
            audio,
            _("Microphone input"),
            _("Allow guest access to the host microphone (Intel HDA duplex)"),
            self.vm.audio.microphone,
            lambda value: setattr(self.vm.audio, "microphone", value),
        )
        self._sync_audio_sensitivity()

        info = self.group(_("Details"))
        use_gl = qemu_args.effective_gl(self.vm, self.dialog.window.gl_supported)
        if self.vm.system.arch == "aarch64":
            device = "virtio-gpu-gl-pci" if use_gl else "virtio-gpu-pci"
        else:
            device = "virtio-vga-gl" if use_gl else "virtio-vga"
        info.add(self.action(_("Display device"), device))
        info.add(self.action(_("Console connection"), _("QEMU D-Bus display + libmks")))
        binary = host.find_qemu_binary(self.vm.system.arch)
        audio_backend = host.preferred_audio_backend(binary)
        backend_labels = {
            "pipewire": _("PipeWire"),
            "pa": _("PulseAudio"),
            "none": _("Unavailable (no host audio backend)"),
        }
        info.add(
            self.action(_("Host audio backend"), backend_labels.get(audio_backend, audio_backend))
        )
        info.add(self.action(_("Changes apply"), _("On the next VM start")))

    def _on_audio_enabled(self, enabled: bool) -> None:
        self.vm.audio.enabled = enabled
        self._sync_audio_sensitivity()

    def _on_audio_model(self, index: int) -> None:
        self.vm.audio.model = ("hda", "virtio")[index]
        self._sync_audio_sensitivity()

    def _sync_audio_sensitivity(self) -> None:
        unlocked = not self.dialog.running
        audio_on = self.vm.audio.enabled
        self._audio_model_row.set_sensitive(unlocked and audio_on)
        self._audio_mic_row.set_sensitive(unlocked and audio_on and self.vm.audio.model == "hda")

    def on_lock_changed(self) -> None:
        super().on_lock_changed()
        self._sync_audio_sensitivity()

    def _apply_resolution(self, width: int, height: int) -> None:
        self._width_row.set_value(width)
        self._height_row.set_value(height)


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
                "The VM disk will revert to this snapshot. "
                "Unsaved changes since then will be lost."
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


class LogsPage(SettingsPage):
    title = "Logs"
    icon_name = "utilities-terminal-symbolic"

    def build(self) -> None:
        log_path = self.store.vm_dir(self.vm.id) / "logs" / "qemu.log"
        group = self.group(_("QEMU log"))
        row = Adw.ActionRow(title=_("qemu.log"), subtitle=str(log_path))
        view = self.button(_("View"), "document-open-symbolic")
        view.connect("clicked", lambda *_: self._show_log(log_path))
        copy = self.button(None, "edit-copy-symbolic")
        copy.set_tooltip_text(_("Copy the log to the clipboard"))
        copy.connect("clicked", lambda *_: self._copy_log(log_path))
        folder = self.button(None, "folder-symbolic")
        folder.set_tooltip_text(_("Open the log folder"))
        folder.connect(
            "clicked", lambda *_: Gtk.show_uri(self.dialog.window, log_path.parent.as_uri(), 0)
        )
        row.add_suffix(view)
        row.add_suffix(copy)
        row.add_suffix(folder)
        group.add(row)

        info = self.group(_("Runtime"))
        info.add(
            self.action(_("Monitor socket"), str(self.store.runtime_dir(self.vm.id) / "qmp.sock"))
        )
        info.add(
            self.action(_("Serial socket"), str(self.store.runtime_dir(self.vm.id) / "serial.sock"))
        )
        info.add(self.action(_("VM directory"), str(self.store.vm_dir(self.vm.id))))

    def _read_log(self, path: Path) -> str:
        try:
            with open(path, "rb") as handle:
                handle.seek(0, 2)
                size = handle.tell()
                handle.seek(max(0, size - 200_000))
                data = handle.read()
        except OSError:
            return _("(no log yet)")
        return data.decode("utf-8", "replace")

    def _show_log(self, path: Path) -> None:
        dlg = Adw.Dialog(title=_("QEMU log · {}").format(self.vm.name))
        dlg.set_content_width(760)
        dlg.set_content_height(520)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()

        text = Gtk.TextView()
        text.set_editable(False)
        text.set_monospace(True)
        text.add_css_class("log-view")
        buffer = text.get_buffer()

        def load_text() -> None:
            buffer.set_text(self._read_log(path))
            end_iter = buffer.get_end_iter()
            text.scroll_to_iter(end_iter, 0.0, False, 0.0, 0.0)

        load_text()

        refresh_btn = self.button(None, "view-refresh-symbolic")
        refresh_btn.set_tooltip_text(_("Refresh log"))
        refresh_btn.connect("clicked", lambda *_: load_text())
        copy_btn = self.button(None, "edit-copy-symbolic")
        copy_btn.set_tooltip_text(_("Copy log"))
        copy_btn.connect("clicked", lambda *_: self._copy_log(path))
        header.pack_end(copy_btn)
        header.pack_end(refresh_btn)
        toolbar.add_top_bar(header)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_vexpand(True)
        scrolled.set_child(text)
        toolbar.set_content(scrolled)
        dlg.set_child(toolbar)
        dlg.present(self.dialog)

    def _copy_log(self, path: Path) -> None:
        clipboard = self.dialog.window.get_clipboard()
        clipboard.set(self._read_log(path))
        self.toast(_("Log copied to the clipboard"))


def _children(widget: Gtk.Widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        child = child.get_next_sibling()
