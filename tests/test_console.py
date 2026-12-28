"""Unit tests for EngineBridge unsubscription and embedded ConsoleView."""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from runciter.core.events import StateChanged, VmState
from runciter.core.models import VmConfig
from runciter.core.store import Paths, Store
from runciter.ui.bridge import EngineBridge


def _make_store(tmp_path) -> Store:
    paths = Paths(
        config_dir=tmp_path / "config",
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        runtime_dir=tmp_path / "runtime",
    )
    store = Store(paths)
    store.ensure_dirs()
    return store


def test_bridge_subscribe_and_unsubscribe(tmp_path) -> None:
    store = _make_store(tmp_path)
    bridge = EngineBridge(store)
    received: list[object] = []

    def cb(event: object) -> None:
        received.append(event)

    bridge.subscribe(cb)
    ev1 = StateChanged(vm_id="vm-1", state=VmState.RUNNING)
    bridge._deliver(ev1)
    assert received == [ev1]

    bridge.unsubscribe(cb)
    # Second unsubscribe is a no-op
    bridge.unsubscribe(cb)
    ev2 = StateChanged(vm_id="vm-1", state=VmState.STOPPED)
    bridge._deliver(ev2)
    assert received == [ev1]


def test_bridge_coalesces_stats(tmp_path) -> None:
    from runciter.core.events import StatsTick

    store = _make_store(tmp_path)
    bridge = EngineBridge(store)
    received: list[StatsTick] = []
    bridge.subscribe(received.append)

    bridge._on_event(StatsTick(vm_id="vm-1", cpu_percent=1.0, rss_mb=10.0))
    bridge._on_event(StatsTick(vm_id="vm-1", cpu_percent=2.0, rss_mb=11.0))
    bridge._on_event(StatsTick(vm_id="vm-2", cpu_percent=3.0, rss_mb=12.0))
    assert received == []  # delivered by the idle flush, not inline
    bridge._flush_stats()
    assert {(e.vm_id, e.cpu_percent) for e in received} == {("vm-1", 2.0), ("vm-2", 3.0)}


def test_console_modules_importable() -> None:
    from runciter.ui.console_view import ConsoleView, grab_hint, send_key_combos
    from runciter.ui.console_window import ConsoleWindow, open_console
    from runciter.ui.main_window import MainWindow

    assert "ctrl-alt-del" in send_key_combos()
    assert "Ctrl+Alt+G" in grab_hint()
    assert ConsoleView is not None
    assert ConsoleWindow is not None
    assert open_console is not None
    assert MainWindow is not None


def _require_gtk_display() -> None:
    """Skip without calling Gtk.init_check() when no display env var is set.

    Calling Gtk.init_check() without a display permanently marks GTK4 as
    display-less for the rest of the Python process, breaking later Broadway
    UI tests in tests/test_ui.py.
    """
    if not any(os.environ.get(var) for var in ("DISPLAY", "WAYLAND_DISPLAY", "BROADWAY_DISPLAY")):
        pytest.skip("GTK display not available in this environment")


def test_console_view_lifecycle_and_events(tmp_path) -> None:
    _require_gtk_display()
    try:
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw, Gdk, GLib, Gtk

        if not Gtk.init_check() or Gdk.Display.get_default() is None:
            pytest.skip("GTK display not available in this environment")
        Adw.init()
    except Exception:
        pytest.skip("GTK4 / libadwaita not available")

    from runciter.ui.console_view import ConsoleView, send_key_combos

    assert "ctrl-alt-del" in send_key_combos()

    store = _make_store(tmp_path)
    bridge = EngineBridge(store)
    vm = VmConfig(id="vm-1", name="Test VM")
    fake_app = SimpleNamespace(store=store, bridge=bridge)

    state_updates: list[tuple[str, bool]] = []
    closed = False

    def on_close() -> None:
        nonlocal closed
        closed = True

    view = ConsoleView(
        fake_app,  # type: ignore[arg-type]
        vm,
        on_close=on_close,
        on_state_changed=lambda lbl, paused: state_updates.append((lbl, paused)),
    )

    # Without a running bus_address, it falls back to the error page cleanly.
    assert view.stack.get_visible_child_name() == "error"
    assert not view._pause_revealer.get_reveal_child()
    assert not view.console_box.has_css_class("is-paused")

    # The hint overlay must never intercept pointer events meant for the console display.
    assert not view.hint_revealer.get_can_target()
    assert not view.hint_label.get_can_target()
    assert view.hint_revealer.get_halign() == Gtk.Align.CENTER
    assert view.hint_revealer.get_valign() == Gtk.Align.END
    assert not view._clipboard_badge.get_visible()

    # The fullscreen HUD reveals on demand and auto-hides again; it also
    # carries a screenshot button.
    view.set_fullscreen(True)
    view._reveal_fs_hud()
    assert view._fs_auto_source
    assert view._fs_screenshot_btn.get_visible()
    view._hide_fs_hud()
    assert not view._fs_auto_source
    view.set_fullscreen(False)

    # Ctrl+Alt+G releases the VM grab (libmks handles it) and then hands
    # keyboard focus to the toolbar so keyboard navigation keeps working.
    focused: list[bool] = []
    view._on_focus_toolbar = lambda: focused.append(True)
    handled = view._on_shortcut_key(
        None,  # type: ignore[arg-type]
        Gdk.KEY_g,
        0,
        Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK,
    )
    assert handled is False  # the display still receives the key
    while GLib.MainContext.default().iteration(False):
        pass
    assert focused == [True]

    bridge._deliver(StateChanged(vm_id="vm-1", state=VmState.RUNNING))
    assert not view._pause_revealer.get_reveal_child()
    bridge._deliver(StateChanged(vm_id="vm-1", state=VmState.PAUSED))
    # Paused: the guest screen is desaturated and the badge is shown.
    assert view._pause_revealer.get_reveal_child()
    assert view.console_box.has_css_class("is-paused")
    bridge._deliver(StateChanged(vm_id="vm-1", state=VmState.STOPPED))
    assert not view._pause_revealer.get_reveal_child()
    assert not view.console_box.has_css_class("is-paused")
    assert state_updates == [
        ("Running", False),
        ("Paused", True),
        ("Stopped", False),
    ]

    view.disconnect()
    bridge._deliver(StateChanged(vm_id="vm-1", state=VmState.RUNNING))
    # Disconnected view ignores further events and unsubscribed from bridge
    assert len(state_updates) == 3
    assert not closed

    # Haiku's display drivers ignore host-side resize requests, so the fit
    # toggle is reported as unavailable and requests are dropped.
    haiku_view = ConsoleView(
        fake_app,  # type: ignore[arg-type]
        VmConfig(id="vm-2", name="Haiku OS", os_hint="haiku"),
    )
    assert not haiku_view.auto_resize_available
    haiku_view.set_auto_resize(True)
    assert not haiku_view.auto_resize
    haiku_view.disconnect()

    linux_view = ConsoleView(
        fake_app,  # type: ignore[arg-type]
        VmConfig(id="vm-3", name="Work VM", os_hint="fedora"),
    )
    assert linux_view.auto_resize_available
    linux_view.set_auto_resize(True)
    assert linux_view.auto_resize
    linux_view.disconnect()


def test_popout_console_closes_on_vm_stop() -> None:
    from runciter.ui.main_window import MainWindow

    events: list[str] = []

    class FakeView:
        def disconnect(self) -> None:
            events.append("disconnect")

    class FakePopout:
        def __init__(self) -> None:
            self.view = FakeView()

        def close(self) -> None:
            events.append("close")

    class FakeListBox:
        def invalidate_sort(self) -> None:
            pass

        def invalidate_headers(self) -> None:
            pass

    fake_win = SimpleNamespace(
        states={"vm-1": VmState.RUNNING},
        rows={},
        selected_id=None,
        _mode="detail",
        _console_views={},
        _popout_consoles={"vm-1": FakePopout()},
        _last_stats={},
        listbox=FakeListBox(),
    )
    fake_win._close_popout_console = lambda vm_id: MainWindow._close_popout_console(
        fake_win,
        vm_id,  # type: ignore[arg-type]
    )
    fake_win._dispose_console_view = lambda vm_id: None
    fake_win._invalidate_rows = lambda: None

    MainWindow._apply_state(fake_win, "vm-1", VmState.STOPPED)  # type: ignore[arg-type]

    assert events == ["disconnect", "close"]
    assert "vm-1" not in fake_win._popout_consoles


def test_attach_console_window_reopens_embedded_console() -> None:
    from runciter.ui.main_window import MainWindow

    calls: list[object] = []

    class FakeView:
        def __init__(self, *, auto_resize: bool = False, clipboard_enabled: bool = True) -> None:
            self.auto_resize = auto_resize
            self.clipboard_enabled = clipboard_enabled

        def set_auto_resize(self, enabled: bool) -> None:
            self.auto_resize = enabled

        def set_clipboard_enabled(self, enabled: bool) -> None:
            self.clipboard_enabled = enabled

        def disconnect(self) -> None:
            calls.append("popout.disconnect")

    class FakePopout:
        def __init__(self) -> None:
            self.view = FakeView(auto_resize=True, clipboard_enabled=False)

        def close(self) -> None:
            calls.append("popout.close")

    embedded_view = FakeView()
    fake_win = SimpleNamespace(
        _popout_consoles={"vm-1": FakePopout()},
        _console_views={},
        _mode="detail",
        selected_id="vm-1",
    )

    def fake_set_visible(visible: bool) -> None:
        calls.append(("visible", visible))

    def fake_present() -> None:
        calls.append("present")

    def fake_open_console_for(vm_id: str) -> None:
        calls.append(("open_console_for", vm_id))
        fake_win._console_views[vm_id] = embedded_view
        fake_win._mode = "console"

    def fake_sync(view: object) -> None:
        calls.append(("sync", view))

    fake_win.set_visible = fake_set_visible
    fake_win.present = fake_present
    fake_win.open_console_for = fake_open_console_for
    fake_win._sync_console_controls = fake_sync

    MainWindow._attach_console_window(fake_win, "vm-1")  # type: ignore[arg-type]

    assert "vm-1" not in fake_win._popout_consoles
    assert calls == [
        "popout.disconnect",
        "popout.close",
        ("visible", True),
        "present",
        ("open_console_for", "vm-1"),
        ("sync", embedded_view),
    ]
    assert embedded_view.auto_resize is True
    assert embedded_view.clipboard_enabled is False


def test_console_controls_attach_button() -> None:
    _require_gtk_display()
    try:
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw, Gdk, Gtk

        if not Gtk.init_check() or Gdk.Display.get_default() is None:
            pytest.skip("GTK display not available in this environment")
        Adw.init()
    except Exception:
        pytest.skip("GTK4 / libadwaita not available")

    from runciter.ui.widgets.console_controls import ConsoleControls

    standalone = ConsoleControls(lambda: None)
    assert not hasattr(standalone, "attach_btn")

    attached = False

    def on_attach() -> None:
        nonlocal attached
        attached = True

    detached = ConsoleControls(lambda: None, on_attach=on_attach)
    assert hasattr(detached, "attach_btn")
    detached.attach_btn.emit("clicked")
    assert attached


def test_console_controls_fit_toggle_respects_guest_support() -> None:
    _require_gtk_display()
    try:
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw, Gdk, Gtk

        if not Gtk.init_check() or Gdk.Display.get_default() is None:
            pytest.skip("GTK display not available in this environment")
        Adw.init()
    except Exception:
        pytest.skip("GTK4 / libadwaita not available")

    from runciter.ui.widgets.console_controls import ConsoleControls

    class FakeView:
        auto_resize = False
        auto_resize_available = True
        clipboard_enabled = True
        clipboard_available = True
        is_paused = False

        def __init__(self) -> None:
            self.hints: list[str] = []
            self.resize_requests: list[bool] = []

        def set_auto_resize(self, enabled: bool) -> None:
            self.resize_requests.append(enabled)

        def show_hint(self, text: str, *, duration_s: int = 3) -> None:
            self.hints.append(text)

    unsupported = FakeView()
    unsupported.auto_resize_available = False
    controls = ConsoleControls(lambda: unsupported)
    controls.sync(unsupported)
    controls.fit_btn.set_active(True)
    # The toggle snaps back and no resize is sent to a guest that ignores it.
    assert not controls.fit_btn.get_active()
    assert unsupported.resize_requests == []
    assert unsupported.hints

    supported = FakeView()
    controls = ConsoleControls(lambda: supported)
    controls.sync(supported)
    controls.fit_btn.set_active(True)
    assert supported.resize_requests == [True]
