"""Unit tests for EngineBridge unsubscription and embedded ConsoleView."""

from __future__ import annotations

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


def test_console_modules_importable() -> None:
    from runciter.ui.console_view import GRAB_HINT, SEND_KEY_COMBOS, ConsoleView
    from runciter.ui.console_window import ConsoleWindow, open_console
    from runciter.ui.main_window import MainWindow

    assert "ctrl-alt-del" in SEND_KEY_COMBOS
    assert "Ctrl+Alt+G" in GRAB_HINT
    assert ConsoleView is not None
    assert ConsoleWindow is not None
    assert open_console is not None
    assert MainWindow is not None


def test_console_view_lifecycle_and_events(tmp_path) -> None:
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

    from runciter.ui.console_view import SEND_KEY_COMBOS, ConsoleView

    assert "ctrl-alt-del" in SEND_KEY_COMBOS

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

    # The hint overlay must never intercept pointer events meant for the console display.
    assert not view.hint_revealer.get_can_target()
    assert not view.hint_label.get_can_target()
    assert view.hint_revealer.get_halign() == Gtk.Align.CENTER
    assert view.hint_revealer.get_valign() == Gtk.Align.END

    bridge._deliver(StateChanged(vm_id="vm-1", state=VmState.RUNNING))
    bridge._deliver(StateChanged(vm_id="vm-1", state=VmState.PAUSED))
    bridge._deliver(StateChanged(vm_id="vm-1", state=VmState.STOPPED))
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
