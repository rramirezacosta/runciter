"""Sharing settings page: host directories exposed via virtiofs."""

from __future__ import annotations

from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

from runciter.core import host, virtiofs  # noqa: E402
from runciter.core.models import SharedDirConfig  # noqa: E402
from runciter.i18n import _  # noqa: E402
from runciter.ui.settings.base import SettingsPage, _clear_rows  # noqa: E402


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
