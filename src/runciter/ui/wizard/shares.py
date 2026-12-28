"""Wizard shared-folder (virtiofs) management."""

from __future__ import annotations

import contextlib
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, GLib, Gtk  # noqa: E402

from runciter.core import host, virtiofs  # noqa: E402
from runciter.core.models import SharedDirConfig  # noqa: E402
from runciter.i18n import _  # noqa: E402


class WizardSharesMixin:
    """Add, remove, and render virtiofs shared directories in the wizard."""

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
