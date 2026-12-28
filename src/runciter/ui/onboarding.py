"""First-run host check dialog."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gtk  # noqa: E402

from runciter.core import host  # noqa: E402
from runciter.i18n import _  # noqa: E402
from runciter.ui.widgets import icon, label  # noqa: E402

if TYPE_CHECKING:
    from runciter.app import RunciterApp
    from runciter.ui.main_window import MainWindow


def _check_row(title: str, detail: str, ok: bool) -> Gtk.Box:
    row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
    row.add_css_class("hint-row")
    badge = Gtk.Box()
    badge.set_valign(Gtk.Align.CENTER)
    badge.set_size_request(22, 22)
    badge.append(
        icon(
            "object-select-symbolic" if ok else "dialog-warning-symbolic",
            14,
            "check-ok" if ok else "check-warn",
        )
    )
    row.append(badge)
    text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
    text.set_hexpand(True)
    text.append(label(title, "snapshot-name"))
    text.append(label(detail, "row-meta"))
    row.append(text)
    return row


class OnboardingDialog(Adw.Dialog):
    """Shows host capability checks on first run."""

    __gtype_name__ = "RunciterOnboardingDialog"

    def __init__(self, app: RunciterApp, window: MainWindow) -> None:
        super().__init__()
        self.app = app
        self.window = window
        self.set_title(_("Welcome to Runciter"))
        self.set_content_width(520)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_show_title(False)
        toolbar.add_top_bar(header)

        page = Adw.StatusPage()
        page.set_icon_name("computer-symbolic")
        page.set_title(_("Let's check this machine"))
        page.set_description(
            _("Runciter runs VMs locally with QEMU. These checks make sure this computer is ready.")
        )

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_start(24)
        box.set_margin_end(24)
        box.set_margin_bottom(16)
        self._closed = False
        self.connect("closed", lambda *_: setattr(self, "_closed", True))
        self._checks_box = box
        self._show_checking()
        # The probes spawn QEMU subprocesses; keep them off the GTK thread.
        app.bridge.submit(
            asyncio.to_thread(host.host_summary),
            on_done=self._fill_checks,
            on_error=lambda _exc: self._fill_checks(None),
        )
        page.set_child(box)

        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        footer.set_halign(Gtk.Align.CENTER)
        footer.set_margin_bottom(20)
        continue_button = Gtk.Button(label=_("Continue"))
        continue_button.add_css_class("primary-button")
        continue_button.connect("clicked", lambda *_: self.close())
        footer.append(continue_button)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        page.set_vexpand(True)
        content.append(page)
        content.append(footer)
        toolbar.set_content(content)
        self.set_child(toolbar)

    # -- host checks ------------------------------------------------------

    def _show_checking(self) -> None:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        row.add_css_class("hint-row")
        spinner = Gtk.Spinner(spinning=True)
        spinner.set_valign(Gtk.Align.CENTER)
        row.append(spinner)
        row.append(label(_("Checking this machine…"), "row-meta"))
        self._checks_box.append(row)

    def _fill_checks(self, summary: dict[str, object] | None) -> None:
        if self._closed:
            return
        box = self._checks_box
        while (child := box.get_first_child()) is not None:
            box.remove(child)
        if summary is None:
            box.append(_check_row(_("Host check"), _("Could not inspect this machine"), False))
            return

        kvm = bool(summary["kvm"])
        qemu = summary["qemu"]
        dbus_display = bool(summary.get("dbus_display", False))
        libmks = bool(summary.get("libmks", False))
        gl = bool(summary["gl"])
        firmware = summary["firmware"]
        box.append(
            _check_row(
                _("KVM acceleration"),
                _("/dev/kvm is available")
                if kvm
                else _(
                    "Not available: VMs will run in slow TCG mode. Enable virtualization "
                    "in your firmware settings."
                ),
                kvm,
            )
        )
        box.append(
            _check_row(
                "QEMU",
                str(qemu) if qemu else _("qemu-system-x86_64 not found (install QEMU)"),
                qemu is not None,
            )
        )
        embedded_ok = dbus_display and libmks
        if embedded_ok:
            console_detail = _("Embedded console (libmks + D-Bus) is supported")
        elif not dbus_display:
            console_detail = _("qemu-ui-dbus not installed; VMs will open in QEMU's native window")
        else:
            console_detail = _("libmks >= 1.0 not installed; VMs will open in QEMU's native window")
        box.append(_check_row(_("Embedded console"), console_detail, embedded_ok))
        box.append(
            _check_row(
                _("OpenGL / DRM render node"),
                _("Console can use GL scanout")
                if gl
                else _("No render node: the console uses CPU scanout (check your GPU driver)"),
                gl,
            )
        )
        box.append(
            _check_row(
                _("UEFI firmware"),
                str(firmware.code)
                if firmware
                else _("edk2 not found (install edk2-ovmf for UEFI VMs)"),
                firmware is not None,
            )
        )
