"""StatusNotifierItem tray icon with a dbusmenu context menu.

Implements the freedesktop/KDE StatusNotifierItem protocol on the session bus
plus the minimal com.canonical.dbusmenu surface that tray hosts use to render
our menu. If no StatusNotifierWatcher is running (plain GNOME Shell without an
extension, for example) the app falls back to the quit-confirmation flow.
"""

from __future__ import annotations

import contextlib
import itertools
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass, field

from gi.repository import Gio, GLib

log = logging.getLogger(__name__)

_ITEM_XML = """
<node>
  <interface name="org.kde.StatusNotifierItem">
    <property name="Category" type="s" access="read"/>
    <property name="Id" type="s" access="read"/>
    <property name="Title" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="WindowId" type="i" access="read"/>
    <property name="IconName" type="s" access="read"/>
    <property name="IconPixmap" type="a(iiay)" access="read"/>
    <property name="OverlayIconName" type="s" access="read"/>
    <property name="OverlayIconPixmap" type="a(iiay)" access="read"/>
    <property name="AttentionIconName" type="s" access="read"/>
    <property name="AttentionIconPixmap" type="a(iiay)" access="read"/>
    <property name="AttentionMovieName" type="s" access="read"/>
    <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <property name="Menu" type="o" access="read"/>
    <method name="ContextMenu">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="Activate">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="SecondaryActivate">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="Scroll">
      <arg name="delta" type="i" direction="in"/>
      <arg name="orientation" type="s" direction="in"/>
    </method>
    <signal name="NewTitle"/>
    <signal name="NewIcon"/>
    <signal name="NewAttentionIcon"/>
    <signal name="NewOverlayIcon"/>
    <signal name="NewToolTip"/>
    <signal name="NewStatus">
      <arg name="status" type="s"/>
    </signal>
  </interface>
</node>
"""

_MENU_XML = """
<node>
  <interface name="com.canonical.dbusmenu">
    <method name="GetLayout">
      <arg name="parentId" type="i" direction="in"/>
      <arg name="recursionDepth" type="i" direction="in"/>
      <arg name="propertyNames" type="as" direction="in"/>
      <arg name="revision" type="u" direction="out"/>
      <arg name="layout" type="(ia{sv}av)" direction="out"/>
    </method>
    <method name="GetGroupProperties">
      <arg name="ids" type="ai" direction="in"/>
      <arg name="propertyNames" type="as" direction="in"/>
      <arg name="properties" type="a(ia{sv})" direction="out"/>
    </method>
    <method name="GetProperty">
      <arg name="id" type="i" direction="in"/>
      <arg name="name" type="s" direction="in"/>
      <arg name="value" type="v" direction="out"/>
    </method>
    <method name="Event">
      <arg name="id" type="i" direction="in"/>
      <arg name="eventId" type="s" direction="in"/>
      <arg name="data" type="v" direction="in"/>
      <arg name="timestamp" type="u" direction="in"/>
    </method>
    <method name="EventGroup">
      <arg name="events" type="a(isvu)" direction="in"/>
      <arg name="idErrors" type="ai" direction="out"/>
    </method>
    <method name="AboutToShow">
      <arg name="id" type="i" direction="in"/>
      <arg name="needUpdate" type="b" direction="out"/>
    </method>
    <method name="AboutToShowGroup">
      <arg name="ids" type="ai" direction="in"/>
      <arg name="updatesNeeded" type="ai" direction="out"/>
      <arg name="idErrors" type="ai" direction="out"/>
    </method>
    <property name="Version" type="u" access="read"/>
    <property name="TextDirection" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconThemePath" type="as" access="read"/>
    <signal name="ItemsPropertiesUpdated">
      <arg name="updatedProps" type="a(ia{sv})"/>
      <arg name="removedProps" type="a(ias)"/>
    </signal>
    <signal name="LayoutUpdated">
      <arg name="revision" type="u"/>
      <arg name="parent" type="i"/>
    </signal>
    <signal name="ItemActivationRequested">
      <arg name="id" type="i"/>
      <arg name="timestamp" type="u"/>
    </signal>
  </interface>
</node>
"""

_WATCHER_NAME = "org.kde.StatusNotifierWatcher"
_ITEM_PATH = "/StatusNotifierItem"
_MENU_PATH = "/Menu"

_counter = itertools.count(1)


@dataclass
class MenuItem:
    """One entry of the tray menu (children make it a submenu)."""

    label: str
    action: Callable[[], None] | None = None
    enabled: bool = True
    visible: bool = True
    is_separator: bool = False
    children: list[MenuItem] = field(default_factory=list)
    item_id: int = 0


class StatusNotifierItem:
    """Owns the SNI name + object and serves its dbusmenu."""

    def __init__(
        self,
        connection: Gio.DBusConnection,
        *,
        app_id: str,
        icon_name: str,
        title: str = "Runciter",
        on_activate: Callable[[], None] | None = None,
    ) -> None:
        self.connection = connection
        self.app_id = app_id
        self.icon_name = icon_name
        self.title = title
        self.on_activate = on_activate
        self.menu_items: list[MenuItem] = []
        self._revision = 1
        self._item_name = f"org.kde.StatusNotifierItem-{os.getpid()}-{next(_counter)}"
        self._item_registration = 0
        self._menu_registration = 0
        self._name_owner = 0
        self._registered_with_watcher = False

    # -- lifecycle -------------------------------------------------------

    def start(self) -> bool:
        """Own the item name and register with the watcher if present."""
        node = Gio.DBusNodeInfo.new_for_xml(_ITEM_XML)
        iface = node.lookup_interface("org.kde.StatusNotifierItem")
        menu_node = Gio.DBusNodeInfo.new_for_xml(_MENU_XML)
        menu_iface = menu_node.lookup_interface("com.canonical.dbusmenu")
        if iface is None or menu_iface is None:
            return False
        self._item_registration = self.connection.register_object(
            _ITEM_PATH,
            iface,
            self._on_item_method,
            self._on_item_property,
            None,
        )
        self._menu_registration = self.connection.register_object(
            _MENU_PATH,
            menu_iface,
            self._on_menu_method,
            self._on_menu_property,
            None,
        )
        if os.environ.get("FLATPAK_ID", "").strip():
            # Inside Flatpak, xdg-dbus-proxy does not allow owning hyphenated
            # org.kde.StatusNotifierItem-<pid>-<n> names; register the object
            # path directly so the watcher uses our unique bus name.
            self._register_with_watcher(_ITEM_PATH)
        else:
            self._name_owner = Gio.bus_own_name_on_connection(
                self.connection,
                self._item_name,
                Gio.BusNameOwnerFlags.NONE,
                lambda _conn, name: self._register_with_watcher(name),
                None,
            )
        return True

    def _register_with_watcher(self, service: str | None = None) -> None:
        if not watcher_available(self.connection):
            return
        self.connection.call(
            _WATCHER_NAME,
            "/StatusNotifierWatcher",
            _WATCHER_NAME,
            "RegisterStatusNotifierItem",
            GLib.Variant("(s)", (service or self._item_name,)),
            None,
            Gio.DBusCallFlags.NONE,
            5000,
            None,
            self._on_registered,
        )

    def _on_registered(self, connection: Gio.DBusConnection, result) -> None:
        try:
            connection.call_finish(result)
        except GLib.Error:
            return
        self._registered_with_watcher = True

    def stop(self) -> None:
        if self._item_registration:
            self.connection.unregister_object(self._item_registration)
            self._item_registration = 0
        if self._menu_registration:
            self.connection.unregister_object(self._menu_registration)
            self._menu_registration = 0
        if self._name_owner:
            Gio.bus_unown_name(self._name_owner)
            self._name_owner = 0

    # -- menu model ------------------------------------------------------

    def set_menu(self, items: list[MenuItem]) -> None:
        self.menu_items = items
        self._assign_ids()
        self._revision += 1
        if not self._menu_registration:
            return
        with contextlib.suppress(GLib.Error):
            self.connection.emit_signal(
                None,
                _MENU_PATH,
                "com.canonical.dbusmenu",
                "LayoutUpdated",
                GLib.Variant("(ui)", (self._revision, 0)),
            )

    def _assign_ids(self) -> None:
        counter = itertools.count(1)

        def assign(item: MenuItem) -> None:
            item.item_id = next(counter)
            for child in item.children:
                assign(child)

        for item in self.menu_items:
            assign(item)

    def _find(self, item_id: int) -> MenuItem | None:
        def walk(items: list[MenuItem]) -> MenuItem | None:
            for item in items:
                if item.item_id == item_id:
                    return item
                found = walk(item.children)
                if found is not None:
                    return found
            return None

        return walk(self.menu_items)

    def _root(self) -> MenuItem:
        return MenuItem(label="", children=self.menu_items, item_id=0)

    def _properties(self, item: MenuItem) -> dict[str, GLib.Variant]:
        if item.is_separator:
            return {"type": GLib.Variant("s", "separator"), "visible": GLib.Variant("b", True)}
        return {
            "label": GLib.Variant("s", item.label),
            "enabled": GLib.Variant("b", item.enabled),
            "visible": GLib.Variant("b", item.visible),
        }

    def _layout(self, item: MenuItem, depth: int) -> GLib.Variant:
        children: list[GLib.Variant] = []
        if depth != 0:
            for child in item.children:
                children.append(self._layout(child, depth - 1))
        return GLib.Variant.new_tuple(
            GLib.Variant("i", item.item_id),
            GLib.Variant("a{sv}", self._properties(item)),
            GLib.Variant("av", children),
        )

    # -- D-Bus handlers ---------------------------------------------------

    def _on_item_method(
        self,
        _connection: Gio.DBusConnection,
        _sender: str,
        _path: str,
        _iface: str,
        method: str,
        _params: GLib.Variant | None,
        invocation: Gio.DBusMethodInvocation,
    ) -> None:
        try:
            if method == "Activate" and self.on_activate is not None:
                self.on_activate()
            invocation.return_value(None)
        except Exception as exc:  # noqa: BLE001 - never leave D-Bus invocation unanswered
            log.exception("StatusNotifierItem.%s handler failed", method)
            invocation.return_dbus_error("org.freedesktop.DBus.Error.Failed", str(exc))

    def _on_item_property(
        self,
        _connection: Gio.DBusConnection,
        _sender: str,
        _path: str,
        _iface: str,
        prop: str,
    ) -> GLib.Variant | None:
        tooltip = GLib.Variant("(sa(iiay)ss)", (self.icon_name, [], self.title, ""))
        values = {
            "Category": GLib.Variant("s", "ApplicationStatus"),
            "Id": GLib.Variant("s", self.app_id),
            "Title": GLib.Variant("s", self.title),
            "Status": GLib.Variant("s", "Active"),
            "WindowId": GLib.Variant("i", 0),
            "IconName": GLib.Variant("s", self.icon_name),
            "IconPixmap": GLib.Variant("a(iiay)", []),
            "OverlayIconName": GLib.Variant("s", ""),
            "OverlayIconPixmap": GLib.Variant("a(iiay)", []),
            "AttentionIconName": GLib.Variant("s", ""),
            "AttentionIconPixmap": GLib.Variant("a(iiay)", []),
            "AttentionMovieName": GLib.Variant("s", ""),
            "ToolTip": tooltip,
            "ItemIsMenu": GLib.Variant("b", True),
            "Menu": GLib.Variant("o", _MENU_PATH),
        }
        return values.get(prop)

    def _on_menu_method(
        self,
        _connection: Gio.DBusConnection,
        _sender: str,
        _path: str,
        _iface: str,
        method: str,
        params: GLib.Variant | None,
        invocation: Gio.DBusMethodInvocation,
    ) -> None:
        try:
            if method == "GetLayout":
                parent_id, depth, _names = params.unpack() if params is not None else (0, -1, [])
                target = self._root() if parent_id == 0 else self._find(parent_id)
                if target is None:
                    invocation.return_value(
                        GLib.Variant.new_tuple(
                            GLib.Variant("u", self._revision), self._layout(self._root(), 0)
                        )
                    )
                    return
                layout = self._layout(target, depth)
                invocation.return_value(
                    GLib.Variant.new_tuple(GLib.Variant("u", self._revision), layout)
                )
            elif method == "GetGroupProperties":
                ids, _names = params.unpack() if params is not None else ([], [])
                result = []
                for item_id in ids or [0]:
                    item = self._root() if item_id == 0 else self._find(item_id)
                    if item is not None:
                        result.append((item_id, self._properties(item)))
                invocation.return_value(GLib.Variant("(a(ia{sv}))", (result,)))
            elif method == "GetProperty":
                item_id, name = params.unpack()
                item = self._root() if item_id == 0 else self._find(item_id)
                value = self._properties(item).get(name) if item is not None else None
                invocation.return_value(
                    GLib.Variant("(v)", (value if value is not None else GLib.Variant("s", ""),))
                )
            elif method == "Event":
                item_id, event_id, _data, _timestamp = params.unpack()
                if event_id == "clicked":
                    item = self._find(item_id)
                    if item is not None and item.action is not None and item.enabled:
                        item.action()
                invocation.return_value(None)
            elif method == "EventGroup":
                (events,) = params.unpack()
                errors = []
                for item_id, event_id, _data, _timestamp in events:
                    if event_id == "clicked":
                        item = self._find(item_id)
                        if item is not None and item.action is not None and item.enabled:
                            item.action()
                        else:
                            errors.append(item_id)
                invocation.return_value(GLib.Variant("(ai)", (errors,)))
            elif method == "AboutToShow":
                invocation.return_value(GLib.Variant("(b)", (False,)))
            elif method == "AboutToShowGroup":
                (ids,) = params.unpack()
                id_errors = [i for i in ids if i != 0 and self._find(i) is None]
                invocation.return_value(GLib.Variant("(aiai)", ([], id_errors)))
            else:
                invocation.return_value(None)
        except Exception as exc:  # noqa: BLE001 - never leave D-Bus invocation unanswered
            log.exception("dbusmenu.%s handler failed", method)
            invocation.return_dbus_error("org.freedesktop.DBus.Error.Failed", str(exc))

    def _on_menu_property(
        self,
        _connection: Gio.DBusConnection,
        _sender: str,
        _path: str,
        _iface: str,
        prop: str,
    ) -> GLib.Variant | None:
        values = {
            "Version": GLib.Variant("u", 3),
            "TextDirection": GLib.Variant("s", "ltr"),
            "Status": GLib.Variant("s", "normal"),
            "IconThemePath": GLib.Variant("as", []),
        }
        return values.get(prop)


def watcher_available(connection: Gio.DBusConnection) -> bool:
    """True when a StatusNotifierWatcher owns its name on the bus."""
    try:
        reply = connection.call_sync(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            "NameHasOwner",
            GLib.Variant("(s)", (_WATCHER_NAME,)),
            None,
            Gio.DBusCallFlags.NONE,
            2000,
            None,
        )
    except GLib.Error:
        return False
    return bool(reply.unpack()[0])
