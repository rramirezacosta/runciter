"""Drives settings page: virtual disks, removable media, and VirtIO drivers."""

from __future__ import annotations

import asyncio
import contextlib
import time
from dataclasses import dataclass
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from runciter.core import storage, unattend, virtio  # noqa: E402
from runciter.core.models import (  # noqa: E402
    DISK_BUSES,
    DISK_CACHE_MODES,
    DiskConfig,
    MediaConfig,
)
from runciter.i18n import _  # noqa: E402
from runciter.ui.settings.base import (  # noqa: E402
    GB,
    SettingsPage,
    _clear_rows,
    _first_line,
)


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
