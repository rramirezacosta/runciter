"""Main window close confirmation, toasts, crash dialogs, and clipboard."""

from __future__ import annotations

import traceback
from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gtk  # noqa: E402

from runciter.core.events import ErrorEvent, VmState  # noqa: E402
from runciter.i18n import _, ngettext  # noqa: E402
from runciter.ui.widgets import button, label  # noqa: E402

_RUNNING_STATES = (VmState.RUNNING, VmState.PAUSED, VmState.STARTING, VmState.STOPPING)


def _first_line(exc: BaseException) -> str:
    text = str(exc).strip() or type(exc).__name__
    return text.splitlines()[0]


def Gdk_CURRENT_TIME() -> int:
    return 0


class WindowDialogsMixin:
    """Close-request guard, toast notifications, and crash-log alert dialogs."""

    def _on_close_request(self, *_args) -> bool:
        """Hide to the tray when one exists, else prompt/quit."""
        for view in self._console_views.values():
            view.capture_thumbnail()
        if self._allow_close:
            self._dispose_all_consoles()
            return False
        if getattr(self.app, "tray", None) is not None:
            self.set_visible(False)
            return True
        running = [vm_id for vm_id, state in self.states.items() if state in _RUNNING_STATES]
        if not running:
            self._dispose_all_consoles()
            return False
        dialog = Adw.AlertDialog(
            heading=_("Stop running VMs?"),
            body=ngettext(
                "{} VM is running. Quitting shuts it down gracefully.",
                "{} VMs are running. Quitting shuts them down gracefully.",
                len(running),
            ).format(len(running)),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("quit", _("Quit"))
        dialog.set_response_appearance("quit", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            if response == "quit":
                self._allow_close = True
                self.close()

        dialog.connect("response", on_response)
        dialog.present(self)
        return True

    def prepare_shutdown(self) -> None:
        """Release subscriptions, timers and consoles before app shutdown."""
        self.bridge.unsubscribe(self._on_engine_event)
        self.detail.cleanup()
        self._dispose_all_consoles()

    def _toast(
        self,
        message: str,
        action_label: str | None = None,
        action: Callable[[], None] | None = None,
    ) -> None:
        toast = Adw.Toast(title=message)
        toast.set_use_markup(False)
        toast.set_timeout(4)
        if action_label is not None and action is not None:
            toast.set_button_label(action_label)
            toast.set_timeout(8)
            toast.connect("button-clicked", lambda *_: action())
        self.toast_overlay.add_toast(toast)

    def _error_toast(self, message: str, exc: BaseException) -> None:
        """Error toast whose action copies the full exception for a bug report."""
        details = "".join(traceback.format_exception(exc))
        self._toast(message, _("Copy details"), lambda: self._copy_text(details))

    def _surface_error(self, event: ErrorEvent) -> None:
        if not event.fatal:
            self._toast(_first_line(event.message))
            return
        self._show_crash_dialog(event.vm_id, event.message)

    def _show_crash_dialog(self, vm_id: str, message: str) -> None:
        """Surface an unexpected QEMU exit with its log tail and a Copy action."""
        if vm_id in self._crash_dialogs:
            return
        try:
            vm_name = self.store.load(vm_id).name
        except (OSError, ValueError):
            vm_name = _("VM")
        lines = message.splitlines()
        reason = lines[0] if lines else _("QEMU exited unexpectedly")
        log_tail = "\n".join(lines[1:]).strip() or reason

        dialog = Adw.AlertDialog(
            heading=_("“{}” stopped unexpectedly").format(vm_name),
            body=reason,
        )
        dialog.add_response("close", _("Close"))
        dialog.set_default_response("close")
        dialog.set_close_response("close")

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.append(label(_("Last QEMU output"), "card-title"))
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        header.append(spacer)
        copy_btn = Gtk.Button(label=_("Copy"))
        copy_btn.add_css_class("small-button")
        copy_btn.set_valign(Gtk.Align.CENTER)
        copy_btn.connect("clicked", lambda btn: self._copy_crash_details(message, btn))
        header.append(copy_btn)
        box.append(header)

        log_label = label(log_tail, "log-line")
        log_label.set_wrap(True)
        log_label.set_selectable(True)
        log_label.set_xalign(0)
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_min_content_height(150)
        scrolled.set_max_content_height(260)
        scrolled.set_child(log_label)
        box.append(scrolled)
        dialog.set_extra_child(box)

        def on_response(_dialog: Adw.AlertDialog, _response: str) -> None:
            self._crash_dialogs.pop(vm_id, None)

        dialog.connect("response", on_response)
        self._crash_dialogs[vm_id] = dialog
        if not self.is_visible():
            self.present()
        dialog.present(self)

    def _copy_crash_details(self, message: str, button: Gtk.Button) -> None:
        self._copy_text(message)
        button.set_label(_("Copied"))

    def _copy_text(self, text: str) -> None:
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set(text)
