"""The VM context menu is built once and shared by every surface."""

from gi.repository import Gio

from runciter.core.events import VmState
from runciter.ui.widgets.vm_menu import build_vm_menu


def menu_labels(model: Gio.MenuModel) -> list[str]:
    found: list[str] = []
    for index in range(model.get_n_items()):
        value = model.get_item_attribute_value(index, Gio.MENU_ATTRIBUTE_LABEL, None)
        if value is not None:
            found.append(value.get_string())
        for link in (Gio.MENU_LINK_SUBMENU, Gio.MENU_LINK_SECTION):
            submenu = model.get_item_link(index, link)
            if submenu is not None:
                found.extend(menu_labels(submenu))
    return found


def test_running_menu_lists_power_and_manage_actions() -> None:
    assert menu_labels(build_vm_menu(VmState.RUNNING, "row")) == [
        "Open Console",
        "Stop",
        "Force Stop",
        "Edit Settings…",
        "Show in Files",
    ]


def test_detail_overflow_keeps_only_force_stop() -> None:
    assert menu_labels(build_vm_menu(VmState.RUNNING, "win", include_primary=False)) == [
        "Force Stop",
        "Edit Settings…",
        "Show in Files",
    ]


def test_stopped_menu_offers_run_and_delete() -> None:
    assert menu_labels(build_vm_menu(VmState.STOPPED, "win")) == [
        "Run",
        "Edit Settings…",
        "Show in Files",
        "Delete VM…",
    ]


def test_hibernated_menu_offers_resume_and_discard() -> None:
    labels = menu_labels(build_vm_menu(VmState.HIBERNATED, "row"))
    assert labels[:2] == ["Resume from Disk", "Discard Saved State…"]
    assert "Delete VM…" in labels
