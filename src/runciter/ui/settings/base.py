"""Shared base class and helpers for VM settings dialog pages."""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from typing import TYPE_CHECKING

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gtk  # noqa: E402

from runciter.i18n import _  # noqa: E402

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


def _children(widget: Gtk.Widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        child = child.get_next_sibling()
