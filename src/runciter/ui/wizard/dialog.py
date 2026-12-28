"""New VM wizard dialog container and ISO drag-and-drop handling."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gio, Gtk  # noqa: E402

from runciter.core import presets, storage  # noqa: E402
from runciter.core.models import SharedDirConfig  # noqa: E402
from runciter.i18n import _  # noqa: E402
from runciter.ui.widgets import label  # noqa: E402
from runciter.ui.wizard.creation import WizardCreationMixin  # noqa: E402
from runciter.ui.wizard.hardware import WizardHardwareMixin  # noqa: E402
from runciter.ui.wizard.pages import WizardPagesMixin  # noqa: E402
from runciter.ui.wizard.shares import WizardSharesMixin  # noqa: E402

if TYPE_CHECKING:
    from runciter.ui.main_window import MainWindow


class NewVmWizard(
    WizardPagesMixin,
    WizardHardwareMixin,
    WizardSharesMixin,
    WizardCreationMixin,
    Adw.Dialog,
):
    """Three-step wizard creating a VM config + disk image."""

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
