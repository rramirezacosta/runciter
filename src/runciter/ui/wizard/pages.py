"""Wizard pages (OS, hardware, summary), step navigation, and QEMU preview."""

from __future__ import annotations

import shlex
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gtk  # noqa: E402

from runciter.core import host, presets, storage, unattend, virtio  # noqa: E402
from runciter.core.models import ARCHES  # noqa: E402
from runciter.i18n import _, ngettext  # noqa: E402
from runciter.ui.widgets import icon, label  # noqa: E402
from runciter.ui.wizard.presets import _PresetCard  # noqa: E402


class WizardPagesMixin:
    """Page builders, step validation/navigation, and summary preview."""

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
