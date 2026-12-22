"""UI smoke tests on the Broadway backend (no compositor needed)."""

import itertools
import os
import shutil
import socket
import subprocess
import tempfile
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


def _free_broadway_display() -> str:
    """Pick a display whose TCP port is free.

    A daemon left behind by an earlier crashed run keeps holding its port, so
    never hardcode :5.
    """
    for number in range(10, 100):
        port = 8080 + number
        free = True
        for family, address in (
            (socket.AF_INET6, ("::", port)),
            (socket.AF_INET, ("127.0.0.1", port)),
        ):
            try:
                with socket.socket(family) as probe:
                    probe.bind(address)
            except OSError:
                free = False
                break
        if free:
            return f":{number}"
    raise RuntimeError("no free Broadway display port")


@pytest.fixture(scope="module")
def broadway_runtime():
    """One runtime dir for the whole module.

    The Broadway socket lives in XDG_RUNTIME_DIR and GTK can only initialize
    once per process, so every app instance in this module must share the
    daemon's runtime dir. VM ids are unique per test, so state files don't
    collide.
    """
    runtime = Path(tempfile.mkdtemp(prefix="rc-ui-", dir="/tmp"))
    runtime.chmod(0o700)
    yield runtime
    shutil.rmtree(runtime, ignore_errors=True)


@pytest.fixture(scope="module")
def broadway_display(broadway_runtime):
    display = _free_broadway_display()
    process = subprocess.Popen(
        ["gtk4-broadwayd", display],
        env={**os.environ, "XDG_RUNTIME_DIR": str(broadway_runtime)},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    time.sleep(0.5)
    yield display, broadway_runtime
    process.terminate()
    process.wait(timeout=5)


def interact(
    broadway: tuple[str, Path],
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
    action: Callable[[Any], Any],
    *,
    delay_ms: int = 400,
    wait_timeout_s: float = 10.0,
) -> Any:
    """Run one full app cycle and execute `action(app)` on the main loop."""
    display, runtime_dir = broadway
    monkeypatch.setenv("GDK_BACKEND", "broadway")
    monkeypatch.setenv("BROADWAY_DISPLAY", display)
    # Must match the Broadway daemon's runtime dir (see broadway_runtime).
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime_dir))
    from runciter.app import RunciterApp

    app_id = f"io.github.rramirezacosta.runciter.Test{next(_ids)}"
    app = RunciterApp(application_id=app_id)
    results: dict[str, Any] = {}
    deadline = time.monotonic() + wait_timeout_s
    ran = False

    def step() -> bool:
        nonlocal ran
        # Activation may still be pending when the timeout fires (the scale
        # test schedules it after 1 ms): wait for the window instead of
        # racing it, so the test measures real startup time without flakes.
        if app.window is None:
            if time.monotonic() < deadline:
                return GLib.SOURCE_CONTINUE
            results["error"] = TimeoutError("the app window was never created")
            app.quit()
            return GLib.SOURCE_REMOVE
        ran = True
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
    if not ran:
        raise RuntimeError("the app quit before the test action could run")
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
        assert not window._title_revealer.get_reveal_child()
        window.split.set_show_sidebar(False)
        assert window._title_revealer.get_reveal_child()
        window.split.set_show_sidebar(True)
        assert not window._title_revealer.get_reveal_child()

    interact(broadway_display, isolated_env, monkeypatch, action)


def test_onboarding_host_checks_fill_async(broadway_display, isolated_env, monkeypatch) -> None:
    def action(app):
        import time

        from gi.repository import GLib

        from runciter.core import host
        from runciter.ui.onboarding import OnboardingDialog

        monkeypatch.setattr(
            host,
            "host_summary",
            lambda: {
                "arch": "x86_64",
                "kvm": False,
                "gl": False,
                "qemu": None,
                "qemu_img": None,
                "virtiofsd": None,
                "dbus_display": False,
                "libmks": False,
                "firmware": None,
            },
        )
        dialog = OnboardingDialog(app, app.window)

        def rows() -> list:
            found, child = [], dialog._checks_box.get_first_child()
            while child is not None:
                found.append(child)
                child = child.get_next_sibling()
            return found

        assert len(rows()) == 1  # spinner placeholder while probing
        ctx = GLib.MainContext.default()
        deadline = time.monotonic() + 5
        while len(rows()) != 5 and time.monotonic() < deadline:
            ctx.iteration(False)
        assert len(rows()) == 5
        dialog.close()

    interact(broadway_display, isolated_env, monkeypatch, action)


def test_wizard_prefill_preset_and_existing_disk(
    broadway_display, isolated_env, monkeypatch
) -> None:
    def action(app):
        from runciter.ui.wizard import NewVmWizard

        wizard = NewVmWizard(app.window, preset_id="windows11")
        assert wizard.preset_id == "windows11"
        assert int(wizard.cpus_row.get_value()) == 4
        assert int(wizard.memory_row.get_value()) == 8192
        assert int(wizard.disk_row.get_value()) == 64
        # Unattended install is visible for Windows, opt-in (off by default)
        assert wizard.unattend_expander.get_visible()
        assert not wizard.unattend_expander.get_enable_expansion()
        wizard.unattend_expander.set_enable_expansion(True)
        wizard.unattend_user.set_text("alice")
        wizard._go(1)
        wizard._go(1)
        assert wizard.summary_unattend.get_visible()
        assert "alice" in wizard.summary_unattend.get_subtitle()
        assert "cdrom-unattend" in wizard.argv_label.get_text()

        # Hidden for Linux preset
        linux_wizard = NewVmWizard(app.window, preset_id="linux")
        assert not linux_wizard.unattend_expander.get_visible()

        import_wizard = NewVmWizard(app.window, use_existing_disk=True)
        assert import_wizard.use_existing_disk.get_active()
        assert import_wizard.install_later.get_active()
        assert import_wizard.stack.get_visible_child_name() == "page-1"

    interact(broadway_display, isolated_env, monkeypatch, action)


def test_vm_row_and_detail(broadway_display, isolated_env, monkeypatch) -> None:
    from gi.repository import Gtk

    from runciter.core.events import VmState

    def action(app):
        vm = make_vm(app)
        app.window.reload_vms()
        assert vm.id in app.window.rows
        row = app.window.rows[vm.id]

        # Guest tiles must not propagate expand flags into sidebar rows.
        tile = row._tile_slot.get_first_child()
        assert tile is not None
        assert not tile.compute_expand(Gtk.Orientation.HORIZONTAL)
        assert not tile.compute_expand(Gtk.Orientation.VERTICAL)
        assert not row._tile_slot.compute_expand(Gtk.Orientation.HORIZONTAL)
        assert not row._tile_slot.compute_expand(Gtk.Orientation.VERTICAL)

        # Color tags render as an edge tab that never shifts the row contents.
        row.vm.color_tag = "teal"
        row._sync_color_tag()
        assert row._color_tag_bar.get_visible()
        assert row._color_tag_bar.has_css_class("tag-color-teal")
        row.vm.color_tag = ""
        row._sync_color_tag()
        assert not row._color_tag_bar.get_visible()

        # Error state uses error dot, error subtitle style, and full-detail tooltip.
        row.set_state(VmState.ERROR, "QEMU exited during startup: missing firmware")
        assert row.dot.has_css_class("dot-error")
        assert row.sub_label.has_css_class("vm-sub-error")
        assert row.sub_label.get_tooltip_text() == "QEMU exited during startup: missing firmware"

        row.set_state(VmState.STOPPED)
        assert row.dot.has_css_class("dot-stopped")
        assert not row.dot.has_css_class("dot-error")
        assert not row.sub_label.has_css_class("vm-sub-error")
        assert row.sub_label.get_tooltip_text() is None

        # Transitional states pulse faster than steady ones.
        row.set_state(VmState.STARTING)
        assert row.dot.has_css_class("dot-busy")
        row.set_state(VmState.STOPPED)
        assert not row.dot.has_css_class("dot-busy")

        # Hover and state transitions must update the quick-action icon in place
        # (never unparenting the button's child during crossing events).
        quick_icon = row._quick_btn.get_child()
        assert quick_icon is not None
        assert quick_icon.get_icon_name() == "media-playback-start-symbolic"
        row.set_selected(False)  # isolate hover from the automatic selection
        row._set_hovered(True)
        assert row._quick_btn.get_visible()
        assert row._quick_btn.get_child() is quick_icon
        row.set_state(VmState.RUNNING)
        assert row._quick_btn.get_child() is quick_icon
        assert quick_icon.get_icon_name() == "utilities-terminal-symbolic"
        row._set_hovered(False)
        assert not row._quick_btn.get_visible()
        assert row._quick_btn.get_child() is quick_icon
        row.set_state(VmState.STOPPED)
        assert quick_icon.get_icon_name() == "media-playback-start-symbolic"

        app.window.select_vm(vm.id)
        assert app.window.content_stack.get_visible_child_name() == "detail"
        assert app.window.detail._hero_title.get_text() == vm.name
        assert not app.window._back_button.get_visible()
        # Hardware chips are buttons that deep-link into settings.
        chip = app.window.detail._hardware_card.get_last_child().get_first_child()
        assert isinstance(chip, Gtk.Button)
        assert chip.get_tooltip_text()

        app.window._set_mode("console")
        assert app.window._back_button.get_visible()
        app.window._back_button.emit("clicked")
        assert app.window.content_stack.get_visible_child_name() == "detail"
        assert not app.window._back_button.get_visible()

    interact(broadway_display, isolated_env, monkeypatch, action)


def test_sidebar_search_and_memory(broadway_display, isolated_env, monkeypatch) -> None:
    def action(app):
        first = make_vm(app)
        second = make_vm(app)
        second.notes = "needs gpu passthrough"
        app.store.save(second)
        app.window.reload_vms()
        assert app.window.count_label.get_text() == "2"

        # Notes are searched, and the counter shows matches over the total.
        app.window.search_entry.set_text("gpu")
        app.window._filter_rows()  # SearchEntry debounces search-changed
        assert app.window.count_label.get_text() == "1/2"
        assert app.window._row_visible(app.window.rows[second.id])
        assert not app.window._row_visible(app.window.rows[first.id])

        # Escape clears the query and restores the plain count.
        app.window._on_search_stopped()
        assert app.window.search_entry.get_text() == ""
        assert app.window.count_label.get_text() == "2"

        # Selection and sidebar visibility survive a restart via settings.toml.
        app.window.select_vm(first.id)
        assert app.settings["selected_vm"] == first.id
        app.window.split.set_show_sidebar(False)
        assert app.settings["sidebar_visible"] is False
        app.window.split.set_show_sidebar(True)
        assert app.settings["sidebar_visible"] is True

        # Scale: 40 more VMs must still reload and filter quickly.
        import time

        from runciter.core import presets

        for index in range(40):
            app.store.create(presets.build_vm(f"Bulk VM {index:02d}", preset_id="generic"))
        t0 = time.monotonic()
        app.window.reload_vms()
        for index in range(20):
            app.window.search_entry.set_text(f"Bulk VM {index:02d}")
            app.window._filter_rows()
        app.window.search_entry.set_text("no-such-vm")
        app.window._filter_rows()
        assert app.window.count_label.get_text() == "0/42"
        app.window._on_search_stopped()
        assert time.monotonic() - t0 < 1.0

    interact(broadway_display, isolated_env, monkeypatch, action)


def test_console_fullscreen_memory(broadway_display, isolated_env, monkeypatch) -> None:
    def action(app):
        assert app.console_fullscreen_ids() == set()
        app.remember_console_fullscreen("vm-1", True)
        app.remember_console_fullscreen("vm-2", True)
        assert app.console_fullscreen_ids() == {"vm-1", "vm-2"}
        app.remember_console_fullscreen("vm-1", False)
        assert app.console_fullscreen_ids() == {"vm-2"}
        assert app.store.load_settings()["console_fullscreen"] == ["vm-2"]

    interact(broadway_display, isolated_env, monkeypatch, action)


def test_error_toast_offers_copy_details(broadway_display, isolated_env, monkeypatch) -> None:
    from gi.repository import Adw

    def action(app):
        captured = []
        monkeypatch.setattr(
            Adw.ToastOverlay, "add_toast", lambda _self, toast: captured.append(toast)
        )
        copied = []
        app.window._copy_text = copied.append

        try:
            raise ValueError("disk is locked")
        except ValueError as exc:
            app.window._error_toast("Could not start VM", exc)

        toast = captured[-1]
        assert toast.get_title() == "Could not start VM"
        assert toast.get_button_label() == "Copy details"
        toast.emit("button-clicked")
        assert "ValueError: disk is locked" in copied[0]

    interact(broadway_display, isolated_env, monkeypatch, action)


def test_crash_dialog_surfaces_log_tail(broadway_display, isolated_env, monkeypatch) -> None:
    from gi.repository import Adw

    from runciter.core.events import ErrorEvent

    def action(app):
        vm = make_vm(app)
        captured = []
        monkeypatch.setattr(
            Adw.AlertDialog, "present", lambda dialog, _parent: captured.append(dialog)
        )
        copied = []
        app.window._copy_text = copied.append

        message = "QEMU exited unexpectedly (code 1).\nqemu: could not open disk\nlast line"
        app.bridge._deliver(ErrorEvent(vm.id, message, fatal=True))
        assert len(captured) == 1
        dialog = captured[0]
        assert vm.name in dialog.get_heading()
        assert "QEMU exited unexpectedly" in dialog.get_body()

        box = dialog.get_extra_child()
        assert box is not None
        header = box.get_first_child()
        copy_btn = header.get_last_child()
        copy_btn.emit("clicked")
        assert copied == [message]
        assert copy_btn.get_label() == "Copied"

        # A non-fatal error stays a toast and does not open another dialog.
        app.bridge._deliver(ErrorEvent(vm.id, "guest kernel panicked"))
        assert len(captured) == 1

        dialog.emit("response", "close")
        assert vm.id not in app.window._crash_dialogs

    interact(broadway_display, isolated_env, monkeypatch, action)


def test_wizard_architecture_switch(broadway_display, isolated_env, monkeypatch) -> None:
    def action(app):
        from runciter.core import host
        from runciter.core.models import ARCHES
        from runciter.ui.wizard import NewVmWizard

        wizard = NewVmWizard(app.window)
        native = host.host_arch()
        cross = "aarch64" if native == "x86_64" else "x86_64"
        wizard.arch_row.set_selected(ARCHES.index(cross))
        assert wizard._selected_arch() == cross
        preview = wizard._preview_argv()
        assert f"qemu-system-{cross.replace('_', '-')}" in preview
        # Cross-arch guests are never launched with KVM.
        assert "accel=tcg" in preview
        wizard.close()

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


def test_wizard_hardware_profiles(broadway_display, isolated_env, monkeypatch) -> None:
    def action(app):
        from runciter.ui.wizard import NewVmWizard

        wizard = NewVmWizard(app.window)
        tiers = wizard._hw_tiers
        assert len(tiers) == 3
        assert all(ram > 0 for _name, _cpus, ram in tiers)

        wizard.profile_row.set_selected(0)
        assert int(wizard.cpus_row.get_value()) == tiers[0][1]
        assert int(wizard.memory_row.get_value()) == tiers[0][2]

        # A manual tweak no longer matches a tier: the row shows Custom.
        wizard.cpus_row.set_value(tiers[0][1] + 1)
        assert wizard.profile_row.get_selected() == len(tiers)

        wizard.profile_row.set_selected(1)
        assert int(wizard.cpus_row.get_value()) == tiers[1][1]
        assert int(wizard.memory_row.get_value()) == tiers[1][2]
        wizard.close()

    interact(broadway_display, isolated_env, monkeypatch, action)


def test_settings_dialog(broadway_display, isolated_env, monkeypatch) -> None:
    def action(app):
        import time

        from gi.repository import GLib

        from runciter.ui.settings_window import SettingsDialog

        vm = make_vm(app)
        dialog = SettingsDialog(app.window, vm)
        dialog.present(app.window)
        assert len(dialog._pages) == 8

        # A hardware chip deep-links straight to the matching page.
        deep = SettingsDialog(app.window, vm, initial_page="drives")
        deep.present(app.window)
        assert deep.get_visible_page() is next(p for p in deep._pages if p.title == "Drives")
        deep.close()

        # Disk sizes are measured off the GTK thread and filled in later.
        drives = next(page for page in dialog._pages if page.title == "Drives")
        assert not drives._trim_btn.get_sensitive()  # trimming needs a running VM

        net_page = next(page for page in dialog._pages if page.title == "Network")
        assert not net_page.bridge_row.get_visible()  # user-mode NIC
        net_page._set_mode(1)
        assert net_page.nic.mode == "bridge"
        assert net_page.bridge_row.get_visible()
        assert not net_page.ports_group.get_visible()

        # Inline validation on the bridge entry: empty is flagged, a real
        # interface clears the error and saves.
        net_page.bridge_row.set_text("virbr0")
        assert not net_page.bridge_row.has_css_class("error")
        net_page.bridge_row.set_text("")
        assert net_page.bridge_row.has_css_class("error")
        net_page.bridge_row.set_text("virbr0")
        assert not net_page.bridge_row.has_css_class("error")
        assert net_page.nic.bridge == "virbr0"

        # Pump the loop until the async measurement lands (the placeholder is
        # translated, so don't match on its text).
        ctx = GLib.MainContext.default()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            ctx.iteration(False)
            if "Disk missing" in drives._disk_rows[0].get_subtitle():
                break
        assert "Disk missing" in drives._disk_rows[0].get_subtitle()

        # Inline validation: an empty name is flagged and not saved; a valid
        # name clears the error and persists.
        general = next(page for page in dialog._pages if page.title == "General")
        general.name_row.set_text("")
        assert general.name_row.has_css_class("error")
        assert general.name_row.get_tooltip_text() is not None
        general.name_row.set_text("Renamed VM")
        assert not general.name_row.has_css_class("error")
        assert app.store.load(vm.id).name == "Renamed VM", general.error_row.get_title()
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


def test_thumbnail_png_helper(broadway_display, isolated_env, monkeypatch, tmp_path) -> None:
    def action(app):
        import time

        from gi.repository import Gdk, GLib

        from runciter.core import presets
        from runciter.ui.console_view import ConsoleView, _save_texture_png

        pixels = GLib.Bytes.new(bytes((255, 0, 0, 255)) * (8 * 8))
        texture = Gdk.MemoryTexture.new(8, 8, Gdk.MemoryFormat.R8G8B8A8, pixels, 8 * 4)
        out = tmp_path / "thumbnails" / "vm.png"
        _save_texture_png(texture, out)
        assert out.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")

        # Queued captures encode on a worker thread and land back on the GTK loop.
        vm = presets.build_vm("Thumb VM", preset_id="linux")
        view = ConsoleView(app, vm)
        thumb = view._thumbnail_path()
        thumb.unlink(missing_ok=True)
        view._queue_thumbnail(texture)
        ctx = GLib.MainContext.default()
        deadline = time.monotonic() + 5
        while not thumb.exists() and time.monotonic() < deadline:
            ctx.iteration(False)
        assert thumb.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
        view.disconnect()

    interact(broadway_display, isolated_env, monkeypatch, action)


def test_console_hint_overlay_does_not_intercept_pointer(
    broadway_display, isolated_env, monkeypatch
) -> None:
    from gi.repository import Gtk

    from runciter.ui.console_view import ConsoleView, grab_hint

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

        view.show_hint(grab_hint())
        for _ in range(20):
            ctx.iteration(False)

        picked_shown = view.hint_overlay.pick(width / 2, height - 30, Gtk.PickFlags.DEFAULT)
        assert picked_shown is view.console_box

        view.disconnect()
        win.close()

    interact(broadway_display, isolated_env, monkeypatch, action)


def test_fullscreen_hud_and_shortcuts(broadway_display, isolated_env, monkeypatch) -> None:
    from gi.repository import Gdk, Gtk

    from runciter.ui.console_view import ConsoleView

    def action(app):
        vm = make_vm(app)
        exited: list[bool] = []
        minimized: list[bool] = []
        view = ConsoleView(
            app,
            vm,
            on_exit_fullscreen=lambda: exited.append(True),
            on_minimize=lambda: minimized.append(True),
        )
        view.stack.set_visible_child_name("console-overlay")
        win = Gtk.Window(application=app)
        win.set_default_size(640, 480)
        win.set_child(view)
        win.present()

        ctx = GLib.MainContext.default()
        for _ in range(20):
            ctx.iteration(False)

        width = view.hint_overlay.get_width()
        # Windowed mode: top-edge HUD is disabled and does not intercept pointer.
        assert not view._fs_top_box.get_visible()
        picked = view.hint_overlay.pick(width / 2, 3, Gtk.PickFlags.DEFAULT)
        assert picked is view.console_box

        # Fullscreen mode: hidden HUD does not steal clicks, and top-edge motion
        # anywhere across the width triggers reveal (even if pointer exits at top).
        view.set_fullscreen(True)
        assert view._fs_top_box.get_visible()
        assert not view._fs_revealer.get_reveal_child()
        assert view.hint_overlay.pick(width / 2, 3, Gtk.PickFlags.DEFAULT) is view.console_box

        view._on_fs_overlay_motion(None, 12.0, 4.0)
        assert view._fs_show_source != 0
        view._on_fs_overlay_leave()
        assert view._fs_show_source != 0

        view._reveal_fs_hud()
        assert view._fs_revealer.get_reveal_child()
        assert view._fs_top_box.get_can_target()
        view._on_fs_overlay_motion(None, width / 2, 200.0)
        assert view._fs_hide_source != 0
        view._fs_exit_btn.emit("clicked")
        view._fs_minimize_btn.emit("clicked")
        assert exited == [True]
        assert minimized == [True]

        # MainWindow handles both F11 and Ctrl+Alt+F in console mode.
        app.window._set_mode("console")
        assert app.window._on_key_pressed(None, Gdk.KEY_F11, 0, Gdk.ModifierType(0))
        assert app.window._on_key_pressed(
            None,
            Gdk.KEY_f,
            0,
            Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK,
        )

        view.disconnect()
        win.close()

    interact(broadway_display, isolated_env, monkeypatch, action)


def test_every_symbolic_icon_used_exists(broadway_display, isolated_env, monkeypatch) -> None:
    """Icon-name typos should fail the suite, not render as broken images."""
    import re
    from pathlib import Path

    source_root = Path(__file__).resolve().parent.parent / "src" / "runciter"
    names: set[str] = set()
    for path in source_root.rglob("*.py"):
        names.update(re.findall(r'"([a-z0-9][a-z0-9-]*-symbolic)"', path.read_text()))
    assert names

    def action(app):
        from gi.repository import Gdk, Gtk

        theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
        missing = sorted(name for name in names if not theme.has_icon(name))
        assert not missing, f"missing icons in the theme: {missing}"

    interact(broadway_display, isolated_env, monkeypatch, action)


def test_theme_switch_reloads_palette(broadway_display, isolated_env, monkeypatch) -> None:
    def action(app):
        from gi.repository import Adw

        from runciter.ui.theme import current_palette

        seen: list = []
        app.theme.subscribe(seen.append)
        manager = Adw.StyleManager.get_default()
        try:
            manager.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
            assert seen[-1] == current_palette()
            dark_window = seen[-1]["window"]
            manager.set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
            assert seen[-1] == current_palette()
            assert seen[-1]["window"] != dark_window
        finally:
            manager.set_color_scheme(Adw.ColorScheme.DEFAULT)

    interact(broadway_display, isolated_env, monkeypatch, action)


def test_wizard_and_settings_shared_folders(
    broadway_display, isolated_env, monkeypatch, tmp_path
) -> None:
    shared_dir = tmp_path / "HostShare"
    shared_dir.mkdir()

    def action(app):
        from runciter.core import presets
        from runciter.ui.settings_pages import SharingPage
        from runciter.ui.settings_window import SettingsDialog
        from runciter.ui.wizard import NewVmWizard

        win = app.window
        wizard = NewVmWizard(win)
        share = wizard.add_share(shared_dir, read_only=True)
        assert share.tag == "hostshare"
        wizard._fill_summary()
        assert wizard.summary_shares.get_visible()
        assert "hostshare" in wizard.summary_shares.get_subtitle()
        preview = wizard.argv_label.get_text()
        assert "memory-backend-memfd" in preview
        assert "vhost-user-fs-pci" in preview
        wizard.remove_share(share.id)
        assert wizard.shares == []

        vm = presets.build_vm("Share UI VM", preset_id="linux")
        win.store.create(vm)
        win.reload_vms()
        dlg = SettingsDialog(win, win.store.load(vm.id))
        sharing_pages = [p for p in dlg._pages if isinstance(p, SharingPage)]
        assert len(sharing_pages) == 1
        page = sharing_pages[0]
        assert page.add_share(shared_dir)
        saved = win.store.load(vm.id)
        assert len(saved.shares) == 1
        assert saved.shares[0].tag == "hostshare"
        page.remove_share(saved.shares[0].id)
        assert win.store.load(vm.id).shares == []

    interact(broadway_display, isolated_env, monkeypatch, action)


def test_generic_badge_letter_is_centered(broadway_display, isolated_env, monkeypatch) -> None:
    """The letter badge fills the tile so the glyph is centered, not pinned left."""

    def action(app):
        from gi.repository import Gtk

        from runciter.ui.widgets.common import guest_tile

        tile = guest_tile("Scratch VM", "generic", 36)
        win = Gtk.Window(application=app)
        win.set_default_size(120, 120)
        win.set_child(tile)
        win.present()
        ctx = GLib.MainContext.default()
        for _ in range(20):
            ctx.iteration(False)
        letter = tile.get_last_child()
        assert letter.get_halign() == Gtk.Align.FILL
        assert letter.get_width() == tile.get_width(), (
            letter.get_width(),
            tile.get_width(),
        )
        win.close()

    interact(broadway_display, isolated_env, monkeypatch, action)


def test_named_badge_without_svg_uses_its_own_initial(
    broadway_display, isolated_env, monkeypatch
) -> None:
    """A distro badge with no SVG shows the distro initial, not the VM's."""

    def action(app):
        from gi.repository import Gtk

        from runciter.ui.widgets.common import guest_tile

        tile = guest_tile("Scratch VM", "gentoo", 36)
        win = Gtk.Window(application=app)
        win.set_default_size(120, 120)
        win.set_child(tile)
        win.present()
        ctx = GLib.MainContext.default()
        for _ in range(20):
            ctx.iteration(False)
        letter = tile.get_last_child()
        assert isinstance(letter, Gtk.Label)
        assert letter.get_text() == "G"
        win.close()

    interact(broadway_display, isolated_env, monkeypatch, action)


def test_empty_state_illustration_mirrors_in_rtl(
    broadway_display, isolated_env, monkeypatch
) -> None:
    """The decorative illustration is mirrored in right-to-left layouts."""
    width, height = 196, 124

    def render(widget) -> bytes:
        import cairo

        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height)
        widget._draw(widget, cairo.Context(surface), width, height)
        surface.flush()
        return bytes(surface.get_data())

    def action(app):
        import cairo
        from gi.repository import Gtk

        from runciter.ui.widgets.illustration import EmptyStateIllustration

        widget = EmptyStateIllustration()
        widget.set_direction(Gtk.TextDirection.LTR)
        ltr = render(widget)
        widget.set_direction(Gtk.TextDirection.RTL)
        rtl = render(widget)
        assert rtl != ltr

        stride = cairo.ImageSurface.format_stride_for_width(cairo.FORMAT_ARGB32, width)
        worst = 0
        differing = 0
        total = 0
        for row in range(height):
            line = ltr[row * stride : (row + 1) * stride]
            mirrored = b"".join(
                rtl[row * stride + (width - 1 - col) * 4 : row * stride + (width - col) * 4]
                for col in range(width)
            )
            diffs = [abs(a - b) for a, b in zip(line, mirrored, strict=True)]
            worst = max(worst, max(diffs))
            differing += sum(1 for diff in diffs if diff > 8)
            total += len(diffs)
        # Mirrored rasterization can differ by a few coverage steps at edges,
        # so allow small antialiasing noise but nothing structural.
        assert worst <= 32, f"largest mirrored channel difference: {worst}"
        assert differing / total < 0.01, f"{differing} of {total} channels differ"

    interact(broadway_display, isolated_env, monkeypatch, action)


def test_sidebar_sort_modes(broadway_display, isolated_env, monkeypatch) -> None:
    def action(app):
        from gi.repository import GLib

        from runciter.core import presets

        alpha = presets.build_vm("Alpha", preset_id="linux")
        beta = presets.build_vm("Beta", preset_id="linux")
        app.store.create(alpha)
        app.store.create(beta)
        app.window.reload_vms()
        rows = app.window.rows
        window = app.window

        app.settings["last_used"] = {
            alpha.id: "2000-01-01T00:00:00Z",
            beta.id: "2999-01-01T00:00:00Z",
        }
        window.activate_action("win.sort", GLib.Variant("s", "recent"))
        assert app.settings["sidebar_sort"] == "recent"
        assert window._sort_action.get_state().get_string() == "recent"
        # Newest first: Beta sorts before Alpha.
        assert window._sort_rows(rows[beta.id], rows[alpha.id]) < 0

        window.activate_action("win.sort", GLib.Variant("s", "name"))
        assert window._sort_rows(rows[alpha.id], rows[beta.id]) < 0

        # Sorting persists, and selecting a VM records when it was last used.
        assert app.store.load_settings()["sidebar_sort"] == "name"
        window.select_vm(alpha.id)
        assert alpha.id in app.store.load_settings()["last_used"]
        assert rows[alpha.id].get_tooltip_text() is not None

    interact(broadway_display, isolated_env, monkeypatch, action)


def test_delete_vm_offers_undo(broadway_display, isolated_env, monkeypatch) -> None:
    from gi.repository import Adw

    def action(app):
        vm = make_vm(app)
        app.window.reload_vms()
        assert vm.id in app.window.rows

        captured = []
        monkeypatch.setattr(
            Adw.ToastOverlay, "add_toast", lambda _self, toast: captured.append(toast)
        )
        app.window._delete_vm_with_undo(vm)
        assert vm.id not in app.window.rows
        assert captured[-1].get_button_label() == "Undo"

        captured[-1].emit("button-clicked")
        assert vm.id in app.window.rows

    interact(broadway_display, isolated_env, monkeypatch, action)


def test_meter_tweens_to_target(broadway_display, isolated_env, monkeypatch) -> None:
    def action(app):
        import time

        from gi.repository import GLib, Gtk

        from runciter.ui.widgets.sparkline import MeterBar

        win = Gtk.Window()
        meter = MeterBar(0.0)
        win.set_child(meter)
        win.present()
        ctx = GLib.MainContext.default()
        deadline = time.monotonic() + 3
        # Wait for the widget to map: animations only start on mapped widgets.
        while time.monotonic() < deadline and not meter.get_mapped():
            ctx.iteration(False)
        assert meter.get_mapped()
        meter.set_fraction(0.5)
        while time.monotonic() < deadline and meter._displayed < 0.5:
            ctx.iteration(False)
        assert meter._displayed == pytest.approx(0.5)
        win.destroy()

    interact(broadway_display, isolated_env, monkeypatch, action)


def test_scale_60_vms_startup_and_filter(broadway_display, isolated_env, monkeypatch) -> None:
    """The 0.1 target: 50+ VMs stay under a 2 s cold start and filter instantly."""
    import time

    from runciter.core import presets
    from runciter.core.store import Store

    seed_store = Store()
    seed_store.ensure_dirs()
    for index in range(60):
        seed_store.create(presets.build_vm(f"Scale VM {index:02d}", preset_id="linux"))

    timings: dict[str, float] = {}
    started = time.monotonic()

    def action(app):
        timings["startup"] = time.monotonic() - started
        window = app.window
        assert len(window.rows) == 60

        t0 = time.monotonic()
        for index in range(30):
            window.search_entry.set_text(f"Scale VM {index:02d}")
            window._filter_rows()
        timings["filter_30"] = time.monotonic() - t0

        window.search_entry.set_text("no-such-vm")
        window._filter_rows()
        assert window.count_label.get_text() == "0/60"
        window._on_search_stopped()

    interact(broadway_display, isolated_env, monkeypatch, action, delay_ms=1)
    print(f"SCALE startup={timings['startup']:.3f}s filter_30={timings['filter_30']:.3f}s")
    assert timings["startup"] < 2.0, f"cold start took {timings['startup']:.3f}s"
    assert timings["filter_30"] < 0.5, f"30 filters took {timings['filter_30']:.3f}s"
