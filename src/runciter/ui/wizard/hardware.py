"""Wizard hardware tiers, architecture, disk/ISO pickers, and Windows options."""

from __future__ import annotations

from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from runciter.core import host, os_detect, presets, storage, unattend, virtio  # noqa: E402
from runciter.core.models import ARCHES  # noqa: E402
from runciter.i18n import _  # noqa: E402
from runciter.ui.widgets import guest_tile  # noqa: E402
from runciter.ui.wizard.presets import _PresetCard  # noqa: E402


class WizardHardwareMixin:
    """Preset/hardware synchronization, ISO & disk selection, and arch checks."""

    def _apply_preset_hardware(self, preset_id: str) -> None:
        if not hasattr(self, "cpus_row"):
            return  # page 2 is still being built
        preset = presets.get_preset(preset_id)
        self.cpus_row.set_value(preset.cpus)
        self.memory_row.set_value(preset.memory_mb)
        self.disk_row.set_value(preset.disk_gb)
        self._sync_profile_row()
        self._sync_badge_preview()
        self._sync_virtio_row()
        self._sync_unattend_row()

    # -- hardware profiles ---------------------------------------------------

    @staticmethod
    def _hardware_tiers(
        host_cpus: int, host_ram_mb: int, max_ram_mb: int
    ) -> list[tuple[str, int, int]]:
        """Low/Medium/High CPU-RAM presets sized from the host."""

        def clamp_mb(value: float) -> int:
            rounded = max(512, int(value) // 512 * 512)
            return min(max_ram_mb, rounded)

        medium_cpus = max(2, min(8, host_cpus // 2))
        high_cpus = max(4, min(16, host_cpus - 1))
        return [
            (_("Low"), 1, clamp_mb(1024)),
            (_("Medium"), medium_cpus, clamp_mb(host_ram_mb / 4)),
            (_("High"), high_cpus, clamp_mb(host_ram_mb / 2)),
        ]

    def _sync_profile_row(self) -> None:
        if not hasattr(self, "profile_row") or self._syncing_profile:
            return
        cpus = int(self.cpus_row.get_value())
        ram = int(self.memory_row.get_value())
        selected = len(self._hw_tiers)  # Custom
        for index, (_name, tier_cpus, tier_ram) in enumerate(self._hw_tiers):
            if cpus == tier_cpus and ram == tier_ram:
                selected = index
                break
        self._syncing_profile = True
        self.profile_row.set_selected(selected)
        self._syncing_profile = False

    def _on_profile_selected(self, row: Adw.ComboRow, _pspec: object) -> None:
        if self._syncing_profile:
            return
        index = row.get_selected()
        if index >= len(self._hw_tiers):
            return
        _name, cpus, ram = self._hw_tiers[index]
        self._syncing_profile = True
        self.cpus_row.set_value(cpus)
        self.memory_row.set_value(ram)
        self._syncing_profile = False

    def _on_preset_toggled(self, card: _PresetCard, preset_id: str) -> None:
        if not card.get_active():
            return
        self.preset_id = preset_id
        self._apply_preset_hardware(preset_id)

    def _is_windows_selected(self) -> bool:
        if self.preset_id == "windows11":
            return True
        if hasattr(self, "name_row"):
            return self._effective_os_hint().lower().startswith("windows")
        return False

    def _wants_virtio_drivers(self) -> bool:
        return (
            hasattr(self, "attach_virtio")
            and self._is_windows_selected()
            and self.attach_virtio.get_active()
        )

    def _wants_unattend(self) -> bool:
        return (
            hasattr(self, "unattend_expander")
            and self._is_windows_selected()
            and not self.install_later.get_active()
            and self.unattend_expander.get_enable_expansion()
        )

    def _selected_unattend_locale(self) -> str:
        idx = int(self.unattend_locale.get_selected())
        if 0 <= idx < len(unattend.COMMON_LOCALES):
            return unattend.COMMON_LOCALES[idx][0]
        return "en-US"

    def _sync_unattend_row(self) -> None:
        if not hasattr(self, "unattend_expander"):
            return
        show = self._is_windows_selected() and not self.install_later.get_active()
        self.unattend_expander.set_visible(show)

    def _sync_virtio_row(self) -> None:
        if not hasattr(self, "attach_virtio"):
            return
        show = self._is_windows_selected()
        self.attach_virtio.set_visible(show)
        if not show:
            return
        cached = virtio.find_virtio_iso(self.window.store.paths)
        if cached is not None:
            self.attach_virtio.set_subtitle(
                _("Attaches cached virtio-win.iso for Windows display, network, and guest tools.")
            )
        else:
            self.attach_virtio.set_subtitle(
                _("Downloads virtio-win.iso from Fedora and attaches it as a second CD.")
            )

    def _effective_os_hint(self) -> str:
        preset = presets.get_preset(self.preset_id)
        iso = None if self.install_later.get_active() else self.iso_path
        volume = None if self.install_later.get_active() else self.iso_volume
        return os_detect.detect_os_hint(
            iso_path=iso,
            volume_label=volume,
            name=self.name_row.get_text().strip(),
            fallback=preset.os_hint,
        )

    def _sync_badge_preview(self) -> None:
        if not hasattr(self, "_badge_preview_slot"):
            return
        while (child := self._badge_preview_slot.get_first_child()) is not None:
            self._badge_preview_slot.remove(child)
        name = self.name_row.get_text().strip() or _("New VM")
        self._badge_preview_slot.append(guest_tile(name, self._effective_os_hint(), 36))

    def _sync_iso_row(self) -> None:
        later = self.install_later.get_active()
        if later:
            self.iso_row.set_sensitive(False)
            self.iso_row.set_subtitle(_("Install later: the VM boots from its disk."))
        else:
            self.iso_row.set_sensitive(True)
            self.iso_row.set_subtitle(
                self.iso_path or _("Choose or drop an ISO/IMG file here, or install later.")
            )
        self._sync_unattend_row()

    def _sync_disk_rows(self) -> None:
        existing = self.use_existing_disk.get_active()
        self.disk_row.set_visible(not existing)
        self.disk_location_row.set_visible(not existing)
        self.encrypt_disk.set_visible(not existing)
        self.existing_disk_row.set_visible(existing)
        if not existing:
            target = self.disk_dir or self.window.store.paths.vms_dir
            free = storage.free_space_bytes(target)
            label_path = (
                str(self.disk_dir) if self.disk_dir is not None else _("Default (VM folder)")
            )
            if free is not None:
                free_gb = free / 1024**3
                warn = _(" · low free space") if self.disk_row.get_value() > free_gb else ""
                self.disk_location_row.set_subtitle(
                    _("{} · {} free{}").format(label_path, storage.format_bytes(free), warn)
                )
            else:
                self.disk_location_row.set_subtitle(label_path)
            self._disk_reset_btn.set_visible(self.disk_dir is not None)
        elif self.existing_disk is not None:
            parent = self.existing_disk.parent
            if self._needs_import_conversion():
                kind = self.existing_disk.suffix.lstrip(".").upper() or "Image"
                self.existing_disk_row.set_title(self.existing_disk.name)
                self.existing_disk_row.set_subtitle(
                    _("{} · will be imported as qcow2 · {}").format(kind, parent)
                )
            else:
                fmt = storage.detect_disk_format(self.existing_disk)
                self.existing_disk_row.set_title(self.existing_disk.name)
                self.existing_disk_row.set_subtitle(f"{fmt} · {parent}")

    def _set_disk_dir(self, path: Path | None) -> None:
        self.disk_dir = path
        self._sync_disk_rows()

    def _choose_disk_dir(self) -> None:
        dialog = Gtk.FileDialog(title=_("Choose disk image folder"))
        dialog.select_folder(self.window, None, self._on_disk_dir_chosen)

    def _on_disk_dir_chosen(self, dialog: Gtk.FileDialog, result) -> None:
        try:
            folder = dialog.select_folder_finish(result)
        except GLib.Error:
            return
        path = folder.get_path()
        if path:
            self._set_disk_dir(Path(path))

    def _choose_existing_disk(self) -> None:
        dialog = Gtk.FileDialog(title=_("Choose an existing disk image"))
        filters = Gio.ListStore.new(Gtk.FileFilter)
        disk_filter = Gtk.FileFilter()
        disk_filter.set_name(_("Disk images (*.qcow2, *.raw, *.img, *.vmdk, *.vdi, *.vhd, *.ova)"))
        for pattern in (
            "*.qcow2",
            "*.raw",
            "*.img",
            "*.vmdk",
            "*.vdi",
            "*.vhd",
            "*.vhdx",
            "*.ova",
        ):
            disk_filter.add_pattern(pattern)
        filters.append(disk_filter)
        dialog.set_filters(filters)
        dialog.set_default_filter(disk_filter)
        dialog.open(self.window, None, self._on_existing_disk_chosen)

    def _on_existing_disk_chosen(self, dialog: Gtk.FileDialog, result) -> None:
        try:
            file: Gio.File = dialog.open_finish(result)
        except GLib.Error:
            return
        path = file.get_path()
        if path:
            self.existing_disk = Path(path)
            self._sync_disk_rows()

    def _needs_import_conversion(self) -> bool:
        """True when the chosen image must be converted instead of attached as-is."""
        if self.existing_disk is None:
            return False
        return self.existing_disk.suffix.lower() not in (".qcow2", ".raw", ".img")

    def _target_disk_path(self, vm_id: str) -> Path:
        if (
            self.use_existing_disk.get_active()
            and self.existing_disk is not None
            and not self._needs_import_conversion()
        ):
            return self.existing_disk
        if self.disk_dir is not None:
            return self.disk_dir / vm_id / "disk0.qcow2"
        return self.window.store.vm_dir(vm_id) / "disks" / "disk0.qcow2"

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
        dialog.open(self.window, None, self._on_iso_chosen)

    def _on_iso_chosen(self, dialog: Gtk.FileDialog, result) -> None:
        try:
            file: Gio.File = dialog.open_finish(result)
        except GLib.Error:
            return
        path = file.get_path()
        if path is None:
            return
        self._apply_iso(path)

    def _selected_arch(self) -> str:
        index = self.arch_row.get_selected()
        return ARCHES[index] if 0 <= index < len(ARCHES) else host.host_arch()

    def _sync_arch_row(self) -> None:
        arch = self._selected_arch()
        binary = host.find_qemu_binary(arch)
        if binary is None:
            name = host.QEMU_BINARIES.get(arch, arch)
            self.arch_row.set_subtitle(
                _("%s is not installed; install it to run this guest") % name
            )
        elif arch != host.host_arch():
            self.arch_row.set_subtitle(
                _("Cross-architecture guest: runs in TCG software mode (slower)")
            )
        else:
            self.arch_row.set_subtitle(_("Native: hardware acceleration (KVM) when available"))
