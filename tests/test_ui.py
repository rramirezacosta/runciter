"""UI smoke tests on the Broadway backend (no compositor needed)."""

import itertools
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from gi.repository import GLib

pytestmark = pytest.mark.skipif(
    shutil.which("gtk4-broadwayd") is None, reason="gtk4-broadwayd not installed"
)

_ids = itertools.count(1)


@pytest.fixture(scope="module")
def broadway_display():
    process = subprocess.Popen(
        ["gtk4-broadwayd", ":5"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    time.sleep(0.5)
    yield ":5"
    process.terminate()
    process.wait(timeout=5)


def interact(
    broadway_display: str,
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
    action: Callable[[Any], Any],
    *,
    delay_ms: int = 400,
) -> Any:
    """Run one full app cycle and execute `action(app)` on the main loop."""
    monkeypatch.setenv("GDK_BACKEND", "broadway")
    monkeypatch.setenv("BROADWAY_DISPLAY", broadway_display)
    from runciter.app import RunciterApp

    app_id = f"io.github.rramirezacosta.runciter.Test{next(_ids)}"
    app = RunciterApp(application_id=app_id)
    results: dict[str, Any] = {}

    def step() -> bool:
        try:
            results["value"] = action(app)
        except BaseException as exc:  # noqa: BLE001 - re-raised after run()
            results["error"] = exc
        app.quit()
        return GLib.SOURCE_REMOVE

    GLib.timeout_add(delay_ms, step)
    app.run([])
    if "error" in results:
        raise results["error"]
    return results.get("value")


def make_vm(app) -> Any:
    from runciter.core import presets

    vm = presets.build_vm("UI Test VM", preset_id="linux")
    app.store.create(vm)
    return vm


def test_main_window_empty(broadway_display, isolated_env, monkeypatch) -> None:
    def action(app):
        window = app.window
        assert window is not None
        assert window.content_stack.get_visible_child_name() == "empty"
        assert window.count_label.get_text() == "0"

    interact(broadway_display, isolated_env, monkeypatch, action)


def test_vm_row_and_detail(broadway_display, isolated_env, monkeypatch) -> None:
    def action(app):
        vm = make_vm(app)
        app.window.reload_vms()
        assert vm.id in app.window.rows
        app.window.select_vm(vm.id)
        assert app.window.content_stack.get_visible_child_name() == "detail"
        assert app.window.detail._hero_title.get_text() == vm.name
        assert not app.window._back_button.get_visible()

        app.window._set_mode("console")
        assert app.window._back_button.get_visible()
        app.window._back_button.emit("clicked")
        assert app.window.content_stack.get_visible_child_name() == "detail"
        assert not app.window._back_button.get_visible()

    interact(broadway_display, isolated_env, monkeypatch, action)


def test_wizard_pages(broadway_display, isolated_env, monkeypatch) -> None:
    def action(app):
        from runciter.ui.wizard import NewVmWizard

        wizard = NewVmWizard(app.window)
        wizard.present(app.window)
        wizard._go(1)
        wizard._go(1)  # summary page builds the argv preview
        assert wizard.stack.get_visible_child_name() == "page-2"
        wizard.close()

    interact(broadway_display, isolated_env, monkeypatch, action)


def test_settings_dialog(broadway_display, isolated_env, monkeypatch) -> None:
    def action(app):
        from runciter.ui.settings_window import SettingsDialog

        vm = make_vm(app)
        dialog = SettingsDialog(app.window, vm)
        dialog.present(app.window)
        assert len(dialog._pages) == 7
        dialog.close()

    interact(broadway_display, isolated_env, monkeypatch, action)


def test_console_fallback_without_libmks(broadway_display, isolated_env, monkeypatch) -> None:
    from runciter.ui import console_view

    if console_view.Mks is not None:
        pytest.skip("libmks is available here; the fallback path is not exercised")

    def action(app):
        vm = make_vm(app)
        view = console_view.ConsoleView(app, vm)
        assert view.stack.get_visible_child_name() == "error"

    interact(broadway_display, isolated_env, monkeypatch, action)


def test_console_hint_overlay_does_not_intercept_pointer(
    broadway_display, isolated_env, monkeypatch
) -> None:
    from gi.repository import Gtk

    from runciter.ui.console_view import GRAB_HINT, ConsoleView

    def action(app):
        vm = make_vm(app)
        view = ConsoleView(app, vm)
        view.stack.set_visible_child_name("console-overlay")
        win = Gtk.Window(application=app)
        win.set_default_size(640, 480)
        win.set_child(view)
        win.present()

        ctx = GLib.MainContext.default()
        for _ in range(20):
            ctx.iteration(False)

        width = view.hint_overlay.get_width()
        height = view.hint_overlay.get_height()
        assert width > 0 and height > 0

        picked_hidden = view.hint_overlay.pick(width / 2, height / 2, Gtk.PickFlags.DEFAULT)
        assert picked_hidden is view.console_box

        view.show_hint(GRAB_HINT)
        for _ in range(20):
            ctx.iteration(False)

        picked_shown = view.hint_overlay.pick(width / 2, height - 30, Gtk.PickFlags.DEFAULT)
        assert picked_shown is view.console_box

        view.disconnect()
        win.close()

    interact(broadway_display, isolated_env, monkeypatch, action)
