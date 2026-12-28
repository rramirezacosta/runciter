"""Logs settings page: QEMU log tail viewer and log directory shortcut."""

from __future__ import annotations

from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gtk  # noqa: E402

from runciter.i18n import _  # noqa: E402
from runciter.ui.settings.base import SettingsPage  # noqa: E402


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
