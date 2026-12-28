"""General settings page: identity, OS badge, colour tag, and notes."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Pango", "1.0")

from gi.repository import Adw, Gtk, Pango  # noqa: E402

from runciter.core import os_detect  # noqa: E402
from runciter.core.models import COLOR_TAGS  # noqa: E402
from runciter.i18n import _  # noqa: E402
from runciter.ui.settings.base import SettingsPage  # noqa: E402
from runciter.ui.widgets import guest_tile  # noqa: E402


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
