"""The context menu for one VM, shared by the sidebar row and the detail pane."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import Gio  # noqa: E402

from runciter.core.events import VmState  # noqa: E402
from runciter.i18n import _  # noqa: E402


def build_vm_menu(
    state: VmState,
    action_prefix: str,
    *,
    include_primary: bool = True,
) -> Gio.Menu:
    """Build the VM menu for `state`.

    `action_prefix` is the action group owning the VM actions ("row" for the
    sidebar, "win" for the detail pane). With `include_primary=False` the main
    action section is omitted, except for Force Stop: the detail pane already
    shows Run/Console/Stop as buttons but has no other way to force-stop.
    """
    running = state in (VmState.RUNNING, VmState.PAUSED)
    hibernated = state == VmState.HIBERNATED
    busy = state in (VmState.STARTING, VmState.STOPPING)
    menu = Gio.Menu()

    primary = Gio.Menu()
    if include_primary:
        if running:
            primary.append(_("Open Console"), f"{action_prefix}.console")
            primary.append(_("Stop"), f"{action_prefix}.stop")
            primary.append(_("Force Stop"), f"{action_prefix}.force-stop")
        elif hibernated:
            primary.append(_("Resume from Disk"), f"{action_prefix}.restore-hibernate")
            primary.append(_("Discard Saved State…"), f"{action_prefix}.discard-hibernate")
        elif busy:
            primary.append(_("Force Stop"), f"{action_prefix}.force-stop")
        else:
            primary.append(_("Run"), f"{action_prefix}.start")
    elif running or busy:
        primary.append(_("Force Stop"), f"{action_prefix}.force-stop")
    if primary.get_n_items():
        menu.append_section(None, primary)

    manage = Gio.Menu()
    manage.append(_("Edit Settings…"), f"{action_prefix}.edit")
    manage.append(_("Show in Files"), f"{action_prefix}.show-files")
    menu.append_section(None, manage)

    if not running and not busy:
        danger = Gio.Menu()
        danger.append(_("Delete VM…"), f"{action_prefix}.delete")
        menu.append_section(None, danger)
    return menu
