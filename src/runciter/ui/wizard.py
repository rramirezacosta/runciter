"""New VM wizard: OS & installer, hardware, summary."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import shlex
import threading
from pathlib import Path
from typing import TYPE_CHECKING

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from runciter.core import (  # noqa: E402
    host,
    network,
    os_detect,
    presets,
    storage,
    unattend,
    virtio,
    virtiofs,
)
from runciter.core.models import ARCHES, SharedDirConfig  # noqa: E402
from runciter.i18n import _, ngettext  # noqa: E402
from runciter.ui.widgets import guest_tile, icon, label, text_pill  # noqa: E402

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from runciter.ui.main_window import MainWindow


def _preset_traits(preset_id: str, fallback: str) -> str:
    traits = {
        "linux": _("UEFI · VirtIO · 3D GL"),
        "freebsd": _("UEFI · VirtIO · 2D display"),
        "windows11": _("UEFI · Secure Boot · vTPM · NVMe"),
        "generic": _("UEFI · Standard hardware"),
    }
    return traits.get(preset_id, fallback)


class _PresetCard(Gtk.ToggleButton):
    def __init__(self, preset: presets.Preset, group: _PresetCard | None = None) -> None:
        super().__init__()
        self.preset = preset
        if group is not None:
            self.set_group(group)
        self.add_css_class("preset-card")
        self.set_hexpand(True)
        self.set_tooltip_text(preset.description)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        body.set_hexpand(True)
        body.set_halign(Gtk.Align.FILL)
        body.set_margin_top(14)
        body.set_margin_bottom(14)
        body.set_margin_start(14)
        body.set_margin_end(14)

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        top.set_hexpand(True)
        tile = guest_tile(preset.label, preset.os_hint, 36)
        tile.set_hexpand(False)
        tile.set_vexpand(False)
        tile.set_halign(Gtk.Align.START)
        tile.set_valign(Gtk.Align.CENTER)
        top.append(tile)

        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        top.append(spacer)

        if preset.experimental:
            exp_pill = text_pill(_("Experimental"), "pill-experimental")
            exp_pill.set_valign(Gtk.Align.CENTER)
            top.append(exp_pill)

        check = Gtk.Box()
        check.add_css_class("preset-check")
        check.set_hexpand(False)
        check.set_vexpand(False)
        check.set_halign(Gtk.Align.END)
        check.set_valign(Gtk.Align.CENTER)
        check_icon = icon("object-select-symbolic", 12, "preset-check-icon")
        check_icon.set_halign(Gtk.Align.CENTER)
        check_icon.set_valign(Gtk.Align.CENTER)
        check_icon.set_hexpand(True)
        check_icon.set_vexpand(True)
        check.append(check_icon)
        top.append(check)
        body.append(top)

        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        text_box.append(label(preset.label, "preset-title"))
        traits = _preset_traits(preset.id, preset.description)
        desc = label(traits, "preset-desc")
        desc.set_wrap(True)
        text_box.append(desc)
        body.append(text_box)

        ram_gb = preset.memory_mb // 1024
        specs = f"{ram_gb} GB RAM · {preset.cpus} vCPU · {preset.disk_gb} GB"
        body.append(label(specs, "preset-specs"))

        self.set_child(body)


class NewVmWizard(Adw.Dialog):
    """Three-step dialog to create a VM."""

    __gtype_name__ = "RunciterNewVmWizard"

    def __init__(
        self,
        window: MainWindow,
        *,
        preset_id: str | None = None,
        iso_path: Path | None = None,
        existing_disk: Path | None = None,
        use_existing_disk: bool = False,
    ) -> None:
        super().__init__()
        self.window = window
        self.set_title(_("New Virtual Machine"))
        self.set_content_width(660)
        self.set_content_height(640)
        self.iso_path: str | None = None
        self.iso_volume: str | None = None
        self.disk_dir: Path | None = window.store.default_disks_dir()
        self.existing_disk: Path | None = existing_disk
        self.shares: list[SharedDirConfig] = []
        self._share_rows: list[Gtk.Widget] = []
        self.preset_id = preset_id if preset_id in presets.PRESETS else presets.DEFAULT_PRESET
        self._page = 0

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.add_css_class("wizard-header")
        self._header_title = Adw.WindowTitle(
            title=_("New Virtual Machine"), subtitle=_("Step 1 of 3")
        )
        header.set_title_widget(self._header_title)
        self.back_button = Gtk.Button(label=_("Back"))
        self.back_button.add_css_class("small-button")
        self.back_button.connect("clicked", lambda *_: self._go(-1))
        self.next_button = Gtk.Button(label=_("Next"))
        self.next_button.add_css_class("primary-button")
        self.next_button.add_css_class("wizard-next-button")
        self.next_button.connect("clicked", lambda *_: self._go(1))
        header.pack_start(self.back_button)
        header.pack_end(self.next_button)
        toolbar.add_top_bar(header)

        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        self._step_pills: list[Gtk.Box] = []
        stepper = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        stepper.add_css_class("wizard-stepper")
        stepper.set_halign(Gtk.Align.CENTER)
        stepper.set_margin_top(6)
        stepper.set_margin_bottom(8)
        step_names = (_("System"), _("Hardware"), _("Summary"))
        for index, step_name in enumerate(step_names):
            pill = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            pill.add_css_class("step-pill")
            num = Gtk.Label(label=str(index + 1))
            num.add_css_class("step-pill-num")
            num.set_halign(Gtk.Align.CENTER)
            num.set_valign(Gtk.Align.CENTER)
            pill.append(num)
            pill.append(label(step_name, "step-pill-label"))
            self._step_pills.append(pill)
            stepper.append(pill)
            if index < len(step_names) - 1:
                sep = Gtk.Box()
                sep.add_css_class("step-connector")
                sep.set_valign(Gtk.Align.CENTER)
                stepper.append(sep)
        content_box.append(stepper)

        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self.stack.set_transition_duration(200)
        self.stack.set_vexpand(True)
        self.stack.set_margin_top(6)
        self.stack.set_margin_bottom(18)
        self.stack.set_margin_start(20)
        self.stack.set_margin_end(20)
        self.pages = [self._page_os(), self._page_hardware(), self._page_summary()]
        for index, page in enumerate(self.pages):
            self.stack.add_named(page, f"page-{index}")
        content_box.append(self.stack)
        toolbar.set_content(content_box)
        self.set_child(toolbar)
        drop = Gtk.DropTarget.new(Gio.File, Gdk.DragAction.COPY)
        drop.connect("enter", self._on_drag_enter)
        drop.connect("leave", self._on_drag_leave)
        drop.connect("drop", self._on_iso_dropped)
        self.add_controller(drop)

        self._apply_preset_hardware(self.preset_id)
        if iso_path is not None:
            self._apply_iso(str(iso_path))
        if use_existing_disk or existing_disk is not None:
            self.install_later.set_active(True)
            self.use_existing_disk.set_active(True)
            if existing_disk is not None:
                self.existing_disk = existing_disk
                if self.name_row.get_text() in ("", _("New VM")):
                    self.name_row.set_text(existing_disk.stem[:60])
            self._sync_disk_rows()
            self._sync_badge_preview()
            self._page = 1
            self.stack.set_visible_child_name("page-1")
        self._refresh_nav()

    def _on_drag_enter(self, *_args) -> Gdk.DragAction:
        self._iso_group.add_css_class("drop-hover")
        return Gdk.DragAction.COPY

    def _on_drag_leave(self, *_args) -> None:
        self._iso_group.remove_css_class("drop-hover")

    def _on_iso_dropped(
        self, _target: Gtk.DropTarget, value: Gio.File, _x: float, _y: float
    ) -> bool:
        self._iso_group.remove_css_class("drop-hover")
        path = value.get_path()
        if path is None or Path(path).suffix.lower() not in (".iso", ".img"):
            return False
        self._apply_iso(path)
        return True

    def _apply_iso(self, path: str) -> None:
        self.iso_path = path
        self.iso_volume = storage.iso_volume_label(Path(path))
        self.iso_row.set_title(Path(path).name)
        self._sync_iso_row()
        if self.name_row.get_text() in ("", _("New VM")):
            self.name_row.set_text(
                self.iso_volume.title() if self.iso_volume else Path(path).stem[:60]
            )
        self._sync_badge_preview()
        self._sync_virtio_row()
        self._sync_unattend_row()

    # -- pages -------------------------------------------------------------

    def _page_os(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        heading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        heading.append(label(_("What are you installing?"), "wizard-title"))
        heading.append(
            label(
                _("Pick a template; you can fine-tune hardware on the next page."),
                "wizard-sub",
            )
        )
        page.append(heading)

        cards = Gtk.Grid()
        cards.set_column_homogeneous(True)
        cards.set_column_spacing(12)
        cards.set_row_spacing(12)
        group: _PresetCard | None = None
        self.preset_cards: dict[str, _PresetCard] = {}
        for idx, preset in enumerate(presets.PRESETS.values()):
            card = _PresetCard(preset, group)
            group = group or card
            card.connect("toggled", self._on_preset_toggled, preset.id)
            self.preset_cards[preset.id] = card
            cards.attach(card, idx % 2, idx // 2, 1, 1)
        self.preset_cards[self.preset_id].set_active(True)
        page.append(cards)

        iso_group = Adw.PreferencesGroup()
        iso_group.set_title(_("Installer"))
        self._iso_group = iso_group
        self.iso_row = Adw.ActionRow(use_markup=False)
        self.iso_row.set_title(_("No ISO selected"))
        self.iso_row.set_subtitle(_("Choose or drop an ISO/IMG file here, or install later."))
        iso_badge = Gtk.Box()
        iso_badge.add_css_class("icon-badge")
        iso_badge.add_css_class("icon-badge-muted")
        iso_badge.set_hexpand(False)
        iso_badge.set_vexpand(False)
        iso_badge.set_halign(Gtk.Align.START)
        iso_badge.set_valign(Gtk.Align.CENTER)
        iso_badge.set_size_request(32, 32)
        iso_glyph = icon("media-optical-symbolic", 16)
        iso_glyph.set_halign(Gtk.Align.CENTER)
        iso_glyph.set_valign(Gtk.Align.CENTER)
        iso_glyph.set_hexpand(True)
        iso_glyph.set_vexpand(True)
        iso_badge.append(iso_glyph)
        self.iso_row.add_prefix(iso_badge)
        browse = Gtk.Button(label=_("Choose…"))
        browse.add_css_class("small-button")
        browse.set_valign(Gtk.Align.CENTER)
        browse.connect("clicked", lambda *_: self._choose_iso())
        self.iso_row.add_suffix(browse)
        iso_group.add(self.iso_row)

        self.install_later = Adw.SwitchRow()
        self.install_later.set_title(_("Install later"))
        self.install_later.set_subtitle(_("Create the VM with an empty disk."))
        self.install_later.connect("notify::active", lambda *_: self._sync_iso_row())
        iso_group.add(self.install_later)

        self.attach_virtio = Adw.SwitchRow()
        self.attach_virtio.set_title(_("Attach VirtIO drivers ISO"))
        self.attach_virtio.set_active(True)
        iso_group.add(self.attach_virtio)

        self.unattend_expander = Adw.ExpanderRow()
        self.unattend_expander.set_title(_("Unattended install"))
        self.unattend_expander.set_subtitle(
            _("Automatically configure Windows Setup, local account, and OOBE.")
        )
        self.unattend_expander.set_show_enable_switch(True)
        self.unattend_expander.set_enable_expansion(False)

        self.unattend_user = Adw.EntryRow(title=_("Username"))
        self.unattend_user.set_text(unattend.default_username())
        self.unattend_expander.add_row(self.unattend_user)

        self.unattend_password = Adw.PasswordEntryRow(title=_("Password (optional)"))
        self.unattend_expander.add_row(self.unattend_password)

        self.unattend_autologin = Adw.SwitchRow(
            title=_("Automatic sign-in"),
            subtitle=_("Sign in to the local account automatically on boot"),
        )
        self.unattend_autologin.set_active(True)
        self.unattend_expander.add_row(self.unattend_autologin)

        self.unattend_locale = Adw.ComboRow(title=_("Language & keyboard"), use_markup=False)
        locale_model = Gtk.StringList.new(
            [f"{label_text} ({code})" for code, label_text in unattend.COMMON_LOCALES]
        )
        self.unattend_locale.set_model(locale_model)
        default_locale = unattend.detect_host_locale()
        for idx, (code, _label_text) in enumerate(unattend.COMMON_LOCALES):
            if code == default_locale:
                self.unattend_locale.set_selected(idx)
                break
        self.unattend_expander.add_row(self.unattend_locale)

        self.unattend_key = Adw.EntryRow(title=_("Product key (optional)"))
        self.unattend_expander.add_row(self.unattend_key)

        iso_group.add(self.unattend_expander)
        self._sync_virtio_row()
        self._sync_unattend_row()
        page.append(iso_group)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_child(page)
        return scrolled

    def _page_hardware(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        heading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        heading.append(label(_("Hardware"), "wizard-title"))
        heading.append(
            label(_("You can change all of this later in the VM settings."), "wizard-sub")
        )
        page.append(heading)

        host_cpus = host.host_cpu_count()
        host_ram_mb = host.host_memory_mb()
        max_ram_mb = max(2048, (host_ram_mb // 512) * 512)
        host_ram_gb = round(host_ram_mb / 1024, 1)

        group = Adw.PreferencesGroup()
        self.name_row = Adw.EntryRow()
        self.name_row.set_title(_("Name"))
        self.name_row.set_text(_("New VM"))
        self._badge_preview_slot = Gtk.Box()
        self._badge_preview_slot.set_valign(Gtk.Align.CENTER)
        self.name_row.add_prefix(self._badge_preview_slot)
        self.name_row.connect("changed", lambda *_: self._sync_badge_preview())
        group.add(self.name_row)
        self._sync_badge_preview()

        self.arch_row = Adw.ComboRow()
        self.arch_row.set_title(_("Architecture"))
        self.arch_row.set_model(Gtk.StringList.new(list(ARCHES)))
        native = host.host_arch()
        self.arch_row.set_selected(ARCHES.index(native) if native in ARCHES else 0)
        self.arch_row.connect("notify::selected", lambda *_: self._sync_arch_row())
        group.add(self.arch_row)
        self._sync_arch_row()

        self.cpus_row = Adw.SpinRow.new_with_range(1, max(host_cpus, 16), 1)
        self.cpus_row.set_title(_("vCPUs"))
        self.cpus_row.set_subtitle(_("Host has {} logical CPUs").format(host_cpus))
        self.cpus_row.set_value(min(2, host_cpus))
        self.cpus_row.connect("notify::value", lambda *_: self._sync_profile_row())
        group.add(self.cpus_row)

        self.memory_row = Adw.SpinRow.new_with_range(512, max_ram_mb, 512)
        self.memory_row.set_title(_("Memory (MB)"))
        self.memory_row.set_subtitle(_("Host has {:g} GB RAM").format(host_ram_gb))
        self.memory_row.set_value(min(4096, max_ram_mb))
        self.memory_row.connect("notify::value", lambda *_: self._sync_profile_row())
        group.add(self.memory_row)

        self._syncing_profile = False
        self._hw_tiers = self._hardware_tiers(host_cpus, host_ram_mb, max_ram_mb)
        self.profile_row = Adw.ComboRow()
        self.profile_row.set_title(_("Hardware profile"))
        self.profile_row.set_subtitle(_("Quick presets sized for this host"))
        self.profile_row.set_model(
            Gtk.StringList.new([name for name, _cpus, _ram in self._hw_tiers] + [_("Custom")])
        )
        self.profile_row.connect("notify::selected", self._on_profile_selected)
        group.add(self.profile_row)
        self._sync_profile_row()

        chips_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        chips_box.set_valign(Gtk.Align.CENTER)
        for gb in (2, 4, 8, 16):
            mb = gb * 1024
            if mb <= max_ram_mb:
                chip = Gtk.Button(label=_("{} GB").format(gb))
                chip.add_css_class("ram-chip")
                chip.connect("clicked", lambda _b, val=mb: self.memory_row.set_value(val))
                chips_box.append(chip)
        if chips_box.get_first_child() is not None:
            quick_row = Adw.ActionRow(title=_("Quick memory presets"))
            quick_row.add_suffix(chips_box)
            group.add(quick_row)

        self.disk_row = Adw.SpinRow.new_with_range(4, 1024, 1)
        self.disk_row.set_title(_("Disk size (GB)"))
        self.disk_row.set_value(32)
        self.disk_row.connect("notify::value", lambda *_: self._sync_disk_rows())
        page.append(group)

        storage_group = Adw.PreferencesGroup(title=_("Storage"))
        self.use_existing_disk = Adw.SwitchRow(
            title=_("Use existing disk image"),
            subtitle=_("Attach an existing qcow2 or raw image instead of creating one"),
        )
        self.use_existing_disk.connect("notify::active", lambda *_: self._sync_disk_rows())
        storage_group.add(self.use_existing_disk)

        storage_group.add(self.disk_row)

        self.disk_location_row = Adw.ActionRow(title=_("Disk location"))
        self._disk_reset_btn = Gtk.Button(label=_("Default"))
        self._disk_reset_btn.add_css_class("small-button")
        self._disk_reset_btn.set_valign(Gtk.Align.CENTER)
        self._disk_reset_btn.connect("clicked", lambda *_: self._set_disk_dir(None))
        disk_dir_btn = Gtk.Button(label=_("Choose…"))
        disk_dir_btn.add_css_class("small-button")
        disk_dir_btn.set_valign(Gtk.Align.CENTER)
        disk_dir_btn.connect("clicked", lambda *_: self._choose_disk_dir())
        self.disk_location_row.add_suffix(self._disk_reset_btn)
        self.disk_location_row.add_suffix(disk_dir_btn)
        storage_group.add(self.disk_location_row)

        self.encrypt_disk = Adw.SwitchRow(
            title=_("Encrypt disk (LUKS)"),
            subtitle=_("The key is stored in the VM folder with 0600 permissions"),
        )
        storage_group.add(self.encrypt_disk)

        self.existing_disk_row = Adw.ActionRow(
            title=_("No disk image selected"),
            subtitle=_("Choose an existing .qcow2, .raw, or .img file"),
        )
        existing_btn = Gtk.Button(label=_("Choose…"))
        existing_btn.add_css_class("small-button")
        existing_btn.set_valign(Gtk.Align.CENTER)
        existing_btn.connect("clicked", lambda *_: self._choose_existing_disk())
        self.existing_disk_row.add_suffix(existing_btn)
        storage_group.add(self.existing_disk_row)

        page.append(storage_group)
        self._sync_disk_rows()

        self.shares_group = Adw.PreferencesGroup(
            title=_("Shared folders"),
            description=_("Optional host folders exposed to the guest via virtiofs."),
        )
        add_share_btn = Gtk.Button(label=_("Add Folder…"))
        add_share_btn.add_css_class("small-button")
        add_share_btn.set_valign(Gtk.Align.CENTER)
        add_share_btn.connect("clicked", lambda *_: self._choose_share_dir())
        self.shares_group.set_header_suffix(add_share_btn)
        page.append(self.shares_group)
        self._rebuild_share_rows()

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_child(page)
        return scrolled

    def _page_summary(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        heading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        heading.append(label(_("Summary"), "wizard-title"))
        heading.append(label(_("Review and create the VM."), "wizard-sub"))
        page.append(heading)
        self.summary_group = Adw.PreferencesGroup()
        self.summary_name = Adw.ActionRow(use_markup=False)
        self.summary_name.set_title(_("Name"))
        self.summary_preset = Adw.ActionRow(use_markup=False)
        self.summary_preset.set_title(_("Template"))
        self.summary_cpu = Adw.ActionRow(use_markup=False)
        self.summary_cpu.set_title(_("CPU / memory"))
        self.summary_disk = Adw.ActionRow(use_markup=False)
        self.summary_disk.set_title(_("Disk"))
        self.summary_iso = Adw.ActionRow(use_markup=False)
        self.summary_iso.set_title(_("Installer"))
        self.summary_unattend = Adw.ActionRow(use_markup=False)
        self.summary_unattend.set_title(_("Unattended install"))
        self.summary_unattend.set_visible(False)
        self.summary_shares = Adw.ActionRow(use_markup=False)
        self.summary_shares.set_title(_("Shared folders"))
        self.summary_shares.set_visible(False)
        for row in (
            self.summary_name,
            self.summary_preset,
            self.summary_cpu,
            self.summary_disk,
            self.summary_iso,
            self.summary_unattend,
            self.summary_shares,
        ):
            self.summary_group.add(row)
        page.append(self.summary_group)
        self.summary_note = label("", "wizard-sub")
        self.summary_note.set_wrap(True)
        page.append(self.summary_note)

        self.run_after = Gtk.CheckButton(label=_("Start the VM after creating it"))
        self.run_after.set_active(True)
        self.run_after.set_margin_top(4)
        page.append(self.run_after)

        self.argv_expander = Gtk.Expander(label=_("QEMU command preview"))
        self.argv_expander.set_margin_top(8)
        self.argv_label = Gtk.Label(xalign=0.0)
        self.argv_label.set_selectable(True)
        self.argv_label.set_wrap(True)
        self.argv_label.add_css_class("log-line")
        argv_scroll = Gtk.ScrolledWindow()
        argv_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        argv_scroll.set_size_request(-1, 150)
        argv_scroll.set_child(self.argv_label)
        self.argv_expander.set_child(argv_scroll)
        page.append(self.argv_expander)
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_child(page)
        return scrolled

    # -- behaviour -----------------------------------------------------------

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

    def _go(self, delta: int) -> None:
        if delta > 0 and self._page == len(self.pages) - 1:
            self._create()
            return
        if delta > 0 and self._page == 0 and not self._validate_os():
            return
        if delta > 0 and self._page == 1 and not self._validate_hardware():
            return
        self._page = max(0, min(len(self.pages) - 1, self._page + delta))
        self.stack.set_visible_child_name(f"page-{self._page}")
        if self._page == len(self.pages) - 1:
            self._fill_summary()
        self._refresh_nav()
        self._focus_page()

    def _validate_os(self) -> bool:
        """Check OS / unattended options before moving to the hardware page."""
        if self._wants_unattend():
            try:
                unattend.validate_username(self.unattend_user.get_text())
            except ValueError as exc:
                self.window._toast(str(exc))
                self.unattend_user.grab_focus()
                return False
        return True

    def _validate_hardware(self) -> bool:
        """Check the hardware page before moving on; focus the offending row."""
        if not self.name_row.get_text().strip():
            self.window._toast(_("Give the VM a name first"))
            self.name_row.grab_focus()
            return False
        if self.use_existing_disk.get_active() and self.existing_disk is None:
            self.window._toast(_("Choose an existing disk image first"))
            self.existing_disk_row.grab_focus()
            return False
        return True

    def _focus_page(self) -> None:
        if self._page == 0:
            card = self.preset_cards.get(self.preset_id)
            if card is not None:
                card.grab_focus()
        elif self._page == 1:
            self.name_row.grab_focus()
        else:
            self.next_button.grab_focus()

    def _refresh_nav(self) -> None:
        self.back_button.set_visible(self._page > 0)
        self.back_button.set_sensitive(self._page > 0)
        self.next_button.set_label(_("Create") if self._page == len(self.pages) - 1 else _("Next"))
        self._header_title.set_subtitle(_("Step {} of {}").format(self._page + 1, len(self.pages)))
        for idx, pill in enumerate(self._step_pills):
            if idx == self._page:
                pill.add_css_class("step-pill-active")
                pill.remove_css_class("step-pill-done")
            elif idx < self._page:
                pill.remove_css_class("step-pill-active")
                pill.add_css_class("step-pill-done")
            else:
                pill.remove_css_class("step-pill-active")
                pill.remove_css_class("step-pill-done")

    def _fill_summary(self) -> None:
        preset = presets.get_preset(self.preset_id)
        self.summary_name.set_subtitle(self.name_row.get_text() or _("New VM"))
        self.summary_preset.set_subtitle(preset.label)
        self.summary_cpu.set_subtitle(
            _("{} vCPU · {} MB RAM").format(
                int(self.cpus_row.get_value()), int(self.memory_row.get_value())
            )
        )
        if self.use_existing_disk.get_active():
            if self.existing_disk is not None:
                fmt = storage.detect_disk_format(self.existing_disk)
                self.summary_disk.set_subtitle(
                    _("Existing ({}) · {}").format(fmt, self.existing_disk)
                )
            else:
                self.summary_disk.set_subtitle(_("No disk image selected"))
        else:
            loc = str(self.disk_dir) if self.disk_dir is not None else _("Default VM folder")
            lock = " · LUKS" if self.encrypt_disk.get_active() else ""
            self.summary_disk.set_subtitle(
                _("{} GB qcow2{} · {}").format(int(self.disk_row.get_value()), lock, loc)
            )
        if self.install_later.get_active():
            iso_text = _("Install later (no ISO)")
        else:
            iso_text = self.iso_path or _("No ISO selected")
        if self._wants_virtio_drivers():
            iso_text = f"{iso_text} + {_('VirtIO drivers ISO')}"
        self.summary_iso.set_subtitle(iso_text)
        if self._wants_unattend():
            user = self.unattend_user.get_text().strip() or "user"
            locale = self._selected_unattend_locale()
            self.summary_unattend.set_subtitle(f"{user} · {locale}")
            self.summary_unattend.set_visible(True)
        else:
            self.summary_unattend.set_visible(False)
        if self.shares:
            tags = ", ".join(s.tag for s in self.shares)
            count = len(self.shares)
            self.summary_shares.set_subtitle(
                ngettext("{} folder ({})", "{} folders ({})", count).format(count, tags)
            )
            self.summary_shares.set_visible(True)
        else:
            self.summary_shares.set_visible(False)
        if preset.experimental:
            self.summary_note.set_text(
                _(
                    "Windows 11 support is experimental: Secure Boot and a virtual TPM "
                    "are configured, but the install flow is not fully verified yet."
                )
            )
        else:
            self.summary_note.set_text("")
        self.argv_label.set_text(self._preview_argv())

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

    def _preview_argv(self) -> str:
        """The exact QEMU argv the VM would launch with (same builder as the engine)."""
        from runciter.core import qemu_args

        name = self.name_row.get_text().strip() or _("New VM")
        iso = None if self.install_later.get_active() else self.iso_path
        arch = self._selected_arch()
        vm = presets.build_vm(
            name,
            preset_id=self.preset_id,
            arch=arch,
            iso_path=iso,
            cpus=int(self.cpus_row.get_value()),
            memory_mb=int(self.memory_row.get_value()),
        )
        paths = self.window.store.paths
        vm_dir = paths.vm_dir(vm.id)
        runtime_dir = paths.runtime_vm_dir(vm.id)
        firmware = (
            host.find_firmware(arch, secure_boot=vm.system.secure_boot)
            if vm.system.firmware == "uefi"
            else None
        )
        disk_path = self._target_disk_path(vm.id)
        if self.use_existing_disk.get_active() and self.existing_disk is not None:
            if self._needs_import_conversion():
                vm.disks[0].format = "qcow2"
            else:
                vm.disks[0].format = storage.detect_disk_format(self.existing_disk)
        else:
            vm.disks[0].encrypted = self.encrypt_disk.get_active()
        media_paths: list[Path] = [Path(self.iso_path)] if iso and self.iso_path else []
        if self._wants_virtio_drivers():
            virtio_path = virtio.find_virtio_iso(paths) or virtio.cached_iso_path(paths)
            virtio.attach_virtio_iso(vm, virtio_path)
            media_paths.append(virtio_path)
        if self._wants_unattend():
            unattend_path = unattend.unattend_iso_path(vm_dir)
            unattend.attach_unattend_iso(vm, unattend.UNATTEND_FILENAME)
            media_paths.append(unattend_path)
        share_sockets = tuple(
            (share.id, share.tag, runtime_dir / f"vfs-{share.id}.sock")
            for share in self.shares
            if share.enabled
        )
        runtime = qemu_args.RuntimePaths(
            vm_dir=vm_dir,
            runtime_dir=runtime_dir,
            log_path=vm_dir / "logs" / "qemu.log",
            nvram_path=vm_dir / "nvram.fd",
            disk_paths=(disk_path,),
            media_paths=tuple(media_paths),
            qga_socket=runtime_dir / "qga.sock",
            share_sockets=share_sockets,
        )
        qemu_bin = host.find_qemu_binary(arch)
        audio_backend = host.preferred_audio_backend(qemu_bin) if vm.audio.enabled else "none"
        gl = qemu_args.effective_gl(vm, host.gl_available())
        options = qemu_args.LaunchOptions(
            qemu_binary=qemu_bin or f"qemu-system-{arch.replace('_', '-')}",
            accel=qemu_args.accel_for(guest_arch=arch),
            display="dbus",
            gl=gl,
            gl_render_node=host.gl_render_node() if gl else None,
            audio_backend=audio_backend,
            audio_server=host.pulse_server_address() if audio_backend == "pa" else None,
            disk_aio=host.preferred_disk_aio(),
            firmware=firmware,
        )
        return shlex.join(qemu_args.build_argv(vm, runtime, options))

    def add_share(self, path: str | Path, *, read_only: bool = False) -> SharedDirConfig:
        resolved = Path(path).expanduser()
        share = SharedDirConfig(
            id=virtiofs.next_share_id(self.shares),
            path=str(resolved),
            tag=virtiofs.default_tag(resolved, (s.tag for s in self.shares)),
            read_only=read_only,
            enabled=True,
        )
        self.shares.append(share)
        self._rebuild_share_rows()
        return share

    def remove_share(self, share_id: str) -> None:
        self.shares = [s for s in self.shares if s.id != share_id]
        self._rebuild_share_rows()

    def _choose_share_dir(self) -> None:
        dialog = Gtk.FileDialog(title=_("Choose a folder to share"))
        dialog.select_folder(self.window, None, self._on_share_dir_chosen)

    def _on_share_dir_chosen(self, dialog: Gtk.FileDialog, result) -> None:
        try:
            folder = dialog.select_folder_finish(result)
        except GLib.Error:
            return
        path = folder.get_path()
        if path is not None:
            self.add_share(path)

    def _rebuild_share_rows(self) -> None:
        for row in self._share_rows:
            with contextlib.suppress(Exception):
                self.shares_group.remove(row)
        self._share_rows.clear()

        if host.find_virtiofsd() is None:
            warn = Adw.ActionRow(
                title=_("virtiofsd is not installed"),
                subtitle=_("Install virtiofsd to use shared folders when starting this VM."),
            )
            warn.add_prefix(Gtk.Image.new_from_icon_name("dialog-warning-symbolic"))
            self.shares_group.add(warn)
            self._share_rows.append(warn)

        if not self.shares:
            empty = Adw.ActionRow(
                title=_("No shared folders"),
                subtitle=_("You can also add or change shared folders later in VM settings."),
            )
            self.shares_group.add(empty)
            self._share_rows.append(empty)
            return

        for share in self.shares:
            row = Adw.ActionRow(title=share.tag, subtitle=share.path, use_markup=False)
            row.add_prefix(Gtk.Image.new_from_icon_name("folder-symbolic"))

            ro_btn = Gtk.ToggleButton(
                label=_("Read-only"),
                active=share.read_only,
                valign=Gtk.Align.CENTER,
            )
            ro_btn.add_css_class("pill-button")
            ro_btn.connect(
                "toggled",
                lambda btn, s=share: setattr(s, "read_only", btn.get_active()),
            )
            row.add_suffix(ro_btn)

            rm_btn = Gtk.Button(
                icon_name="user-trash-symbolic",
                valign=Gtk.Align.CENTER,
                tooltip_text=_("Remove shared folder"),
            )
            rm_btn.add_css_class("flat")
            rm_btn.connect("clicked", lambda _b, sid=share.id: self.remove_share(sid))
            row.add_suffix(rm_btn)

            self.shares_group.add(row)
            self._share_rows.append(row)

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
