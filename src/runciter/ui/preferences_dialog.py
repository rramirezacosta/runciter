"""Application-wide preferences dialog (Appearance & Storage)."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, GLib, Gtk  # noqa: E402

from runciter.core import storage  # noqa: E402
from runciter.i18n import _  # noqa: E402

if TYPE_CHECKING:
    from runciter.app import RunciterApp

_THEMES = ("system", "light", "dark")


def _theme_labels() -> list[str]:
    return [_("Follow system"), _("Light"), _("Dark")]


def _format_free(path: Path) -> str:
    free = storage.free_space_bytes(path)
    if free is None:
        return ""
    return _("{} free").format(storage.format_bytes(free))


class PreferencesDialog(Adw.PreferencesDialog):
    """App-level preferences stored in `settings.toml`."""

    __gtype_name__ = "RunciterPreferencesDialog"

    def __init__(self, app: RunciterApp) -> None:
        super().__init__()
        self.app = app
        self.set_title(_("Preferences"))

        page = Adw.PreferencesPage(title=_("General"), icon_name="preferences-system-symbolic")

        appearance = Adw.PreferencesGroup(title=_("Appearance"))
        current_theme = str(app.settings.get("theme", "system"))
        theme_row = Adw.ComboRow(title=_("Color scheme"))
        theme_row.set_model(Gtk.StringList.new(_theme_labels()))
        theme_row.set_selected(_THEMES.index(current_theme) if current_theme in _THEMES else 0)
        theme_row.connect("notify::selected", self._on_theme_changed)
        appearance.add(theme_row)
        page.add(appearance)

        storage_group = Adw.PreferencesGroup(
            title=_("Storage"),
            description=_("New VM disks are placed here by default. Existing VMs are not moved."),
        )
        self._dir_row = Adw.ActionRow(
            title=_("Default disk image location"), use_markup=False
        )
        self._reset_btn = Gtk.Button(label=_("Reset"))
        self._reset_btn.set_valign(Gtk.Align.CENTER)
        self._reset_btn.add_css_class("flat")
        self._reset_btn.connect("clicked", lambda *_: self._set_disks_dir(None))
        choose_btn = Gtk.Button(label=_("Choose…"))
        choose_btn.set_valign(Gtk.Align.CENTER)
        choose_btn.connect("clicked", lambda *_: self._choose_dir())
        self._dir_row.add_suffix(self._reset_btn)
        self._dir_row.add_suffix(choose_btn)
        storage_group.add(self._dir_row)
        page.add(storage_group)

        self.add(page)
        self._sync_dir_row()

    def _on_theme_changed(self, row: Adw.ComboRow, _pspec: object) -> None:
        idx = row.get_selected()
        if 0 <= idx < len(_THEMES):
            self.app.settings["theme"] = _THEMES[idx]
            self.app.store.save_settings(self.app.settings)
            self.app._apply_theme_preference()

    def _sync_dir_row(self) -> None:
        custom = self.app.store.default_disks_dir()
        if custom is not None:
            free = _format_free(custom)
            subtitle = f"{custom} · {free}" if free else str(custom)
            self._dir_row.set_subtitle(subtitle)
            self._reset_btn.set_visible(True)
        else:
            default_dir = self.app.store.paths.vms_dir
            free = _format_free(default_dir)
            base = _("Default (inside each VM folder)")
            subtitle = f"{base} · {free}" if free else base
            self._dir_row.set_subtitle(subtitle)
            self._reset_btn.set_visible(False)

    def _choose_dir(self) -> None:
        dialog = Gtk.FileDialog(title=_("Choose default disk image folder"))
        parent = self.app.window or self.app.get_active_window()
        dialog.select_folder(parent, None, self._on_dir_chosen)

    def _on_dir_chosen(self, dialog: Gtk.FileDialog, result) -> None:
        try:
            folder = dialog.select_folder_finish(result)
        except GLib.Error:
            return
        path = folder.get_path()
        if path:
            self._set_disks_dir(path)

    def _set_disks_dir(self, path: str | None) -> None:
        if path:
            self.app.settings["disks_dir"] = path
        else:
            self.app.settings.pop("disks_dir", None)
        self.app.store.save_settings(self.app.settings)
        self._sync_dir_row()
