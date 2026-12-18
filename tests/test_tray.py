"""Tray (StatusNotifierItem + dbusmenu) tests against a fake watcher."""

import subprocess
import time
from collections.abc import Callable

from gi.repository import Gio, GLib

from runciter.ui.tray import MenuItem, StatusNotifierItem, watcher_available

WATCHER_XML = """
<node>
  <interface name="org.kde.StatusNotifierWatcher">
    <method name="RegisterStatusNotifierItem">
      <arg name="service" type="s" direction="in"/>
    </method>
    <property name="RegisteredStatusNotifierItems" type="as" access="read"/>
    <property name="IsStatusNotifierHostRegistered" type="b" access="read"/>
    <property name="ProtocolVersion" type="i" access="read"/>
  </interface>
</node>
"""


def wait_until(condition: Callable[[], bool], timeout: float = 5.0) -> bool:
    """Iterate the GLib main context until `condition` is true."""
    context = GLib.MainContext.default()
    deadline = time.monotonic() + timeout
    while not condition() and time.monotonic() < deadline:
        while context.pending():
            context.iteration(False)
        time.sleep(0.01)
    return condition()


def new_connection(address: str) -> Gio.DBusConnection:
    return Gio.DBusConnection.new_for_address_sync(
        address,
        Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
        | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
        None,
        None,
    )


def call(
    connection: Gio.DBusConnection,
    name: str,
    path: str,
    interface: str,
    method: str,
    params: GLib.Variant | None,
) -> GLib.Variant | None:
    """Async D-Bus call while iterating the main context (same-process peer)."""
    results: list[object] = []

    def done(conn: Gio.DBusConnection, result) -> None:
        try:
            results.append(conn.call_finish(result))
        except GLib.Error as exc:  # noqa: BLE001 - re-raised below
            results.append(exc)

    connection.call(
        name, path, interface, method, params, None, Gio.DBusCallFlags.NONE, 5000, None, done
    )
    assert wait_until(lambda: bool(results)), f"{interface}.{method} timed out"
    result = results[0]
    if isinstance(result, GLib.Error):
        raise result
    return result


def start_bus() -> subprocess.Popen:
    process = subprocess.Popen(
        ["dbus-daemon", "--session", "--nofork", "--print-address=1"],
        stdout=subprocess.PIPE,
        text=True,
    )
    return process


def bus_address(process: subprocess.Popen) -> str:
    assert process.stdout is not None
    return process.stdout.readline().strip()


class FakeWatcher:
    def __init__(self, connection: Gio.DBusConnection) -> None:
        self.connection = connection
        self.registered: list[str] = []
        node = Gio.DBusNodeInfo.new_for_xml(WATCHER_XML)
        iface = node.lookup_interface("org.kde.StatusNotifierWatcher")
        assert iface is not None
        self._registration = connection.register_object(
            "/StatusNotifierWatcher", iface, self._on_method, self._on_property, None
        )
        self._owner = Gio.bus_own_name_on_connection(
            connection, "org.kde.StatusNotifierWatcher", Gio.BusNameOwnerFlags.NONE, None, None
        )

    def _on_method(self, conn, sender, path, iface, method, params, invocation):
        if method == "RegisterStatusNotifierItem":
            self.registered.append(params.unpack()[0])
        invocation.return_value(None)

    def _on_property(self, conn, sender, path, iface, prop):
        values = {
            "RegisteredStatusNotifierItems": GLib.Variant("as", self.registered),
            "IsStatusNotifierHostRegistered": GLib.Variant("b", True),
            "ProtocolVersion": GLib.Variant("i", 0),
        }
        return values.get(prop)

    def stop(self) -> None:
        self.connection.unregister_object(self._registration)
        Gio.bus_unown_name(self._owner)


def test_watcher_absent() -> None:
    process = start_bus()
    try:
        connection = new_connection(bus_address(process))
        assert watcher_available(connection) is False
    finally:
        process.terminate()
        process.wait(timeout=5)


def test_tray_registers_and_serves_menu() -> None:
    process = start_bus()
    try:
        address = bus_address(process)
        watcher_conn = new_connection(address)
        item_conn = new_connection(address)
        watcher = FakeWatcher(watcher_conn)
        assert wait_until(lambda: watcher_available(item_conn))

        activated: list[object] = []
        tray = StatusNotifierItem(
            item_conn,
            app_id="io.github.rramirezacosta.runciter",
            icon_name="io.github.rramirezacosta.runciter",
            on_activate=lambda: activated.append("activate"),
        )
        tray.start()
        try:
            assert wait_until(lambda: bool(watcher.registered)), "item did not register"
            item_name = watcher.registered[0]
            assert item_name.startswith("org.kde.StatusNotifierItem-")

            tray.set_menu(
                [
                    MenuItem("Show Runciter", lambda: activated.append("show")),
                    MenuItem("Quit", lambda: activated.append("quit")),
                ]
            )
            reply = call(
                watcher_conn,
                item_name,
                "/Menu",
                "com.canonical.dbusmenu",
                "GetLayout",
                GLib.Variant("(iias)", (0, -1, [])),
            )
            assert reply is not None
            _revision, layout = reply.unpack()
            root_id, _props, children = layout
            assert root_id == 0
            assert len(children) == 2
            first = children[0].unpack() if hasattr(children[0], "unpack") else children[0]
            show_id, show_props, _ = first
            assert show_props["label"] == "Show Runciter"

            call(
                watcher_conn,
                item_name,
                "/Menu",
                "com.canonical.dbusmenu",
                "Event",
                GLib.Variant("(isvu)", (show_id, "clicked", GLib.Variant("i", 0), 0)),
            )
            assert "show" in activated

            call(
                watcher_conn,
                item_name,
                "/StatusNotifierItem",
                "org.kde.StatusNotifierItem",
                "Activate",
                GLib.Variant("(ii)", (0, 0)),
            )
            assert "activate" in activated

            props = call(
                watcher_conn,
                item_name,
                "/StatusNotifierItem",
                "org.freedesktop.DBus.Properties",
                "GetAll",
                GLib.Variant("(s)", ("org.kde.StatusNotifierItem",)),
            )
            assert props is not None
            all_props = props.unpack()[0]
            assert all_props["Id"] == "io.github.rramirezacosta.runciter"
            assert all_props["Menu"] == "/Menu"
        finally:
            tray.stop()
            watcher.stop()
    finally:
        process.terminate()
        process.wait(timeout=5)
