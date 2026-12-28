"""Network settings page: NIC mode, bridge selection, and port forwards."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gtk  # noqa: E402

from runciter.core import host  # noqa: E402
from runciter.core.models import HostFwd, ValidationError  # noqa: E402
from runciter.i18n import _  # noqa: E402
from runciter.ui.settings.base import SettingsPage, _children, _clear_rows  # noqa: E402


class NetworkPage(SettingsPage):
    title = "Network"
    icon_name = "network-wired-symbolic"

    def build(self) -> None:
        self._port_rows: list[Gtk.Widget] = []
        nic = self.vm.nics[0] if self.vm.nics else None

        adapter = self.group(_("Adapter"))
        if nic is None:
            adapter.add(self.action(_("No network adapter"), _("Re-create the VM to add one")))
            self.nic = None
        else:
            self.nic = nic
            mode_index = {"user": 0, "bridge": 1, "none": 2}.get(nic.mode, 0)
            self.mode_row = self.combo(
                adapter,
                _("Mode"),
                [_("User (NAT)"), _("Bridge"), _("None")],
                mode_index,
                self._set_mode,
                default=0,
            )
            self.bridge_row = self.entry(
                adapter,
                _("Bridge interface (e.g. virbr0)"),
                nic.bridge,
                lambda value: setattr(nic, "bridge", value.strip()),
                default="",
                validator=(
                    lambda: (
                        _("Bridge mode needs a bridge interface")
                        if nic.mode == "bridge" and not nic.bridge.strip()
                        else None
                    )
                ),
            )
            mac_row = Adw.ActionRow(title=_("MAC address"), subtitle=nic.mac)
            copy_mac = self.button(None, "edit-copy-symbolic")
            copy_mac.set_tooltip_text(_("Copy MAC address"))
            copy_mac.connect("clicked", lambda *_: self._copy_mac())
            regenerate = self.button(None, "view-refresh-symbolic")
            regenerate.set_tooltip_text(_("Generate a new MAC address"))
            regenerate.connect("clicked", lambda *_: self._regenerate_mac(mac_row))
            mac_row.add_suffix(copy_mac)
            mac_row.add_suffix(regenerate)
            adapter.add(mac_row)
            self._locked.append(regenerate)
            nic_models = ["virtio-net-pci", "e1000e"]
            if nic.model not in nic_models:
                nic_models.append(nic.model)
            model_labels = {
                "virtio-net-pci": _("VirtIO (virtio-net-pci)"),
                "e1000e": _("Intel e1000e (Windows-compatible)"),
            }
            self.model_row = self.combo(
                adapter,
                _("Model"),
                [model_labels.get(m, m) for m in nic_models],
                nic_models.index(nic.model),
                lambda idx, models=nic_models: setattr(nic, "model", models[idx]),
            )

        self.ports_group = self.group(_("Port forwarding"))
        add_button = self.button(None, "list-add-symbolic")
        add_button.set_tooltip_text(_("Add a port forward"))
        add_button.connect("clicked", lambda *_: self._add_forward())
        self.ports_group.set_header_suffix(add_button)
        self._locked.append(add_button)
        self._rebuild_ports()
        self._sync_mode_rows()

    def _set_mode(self, index: int) -> None:
        if self.nic is not None:
            self.nic.mode = ("user", "bridge", "none")[index]
            if self.nic.mode == "bridge" and not self.nic.bridge:
                bridges = host.list_bridge_interfaces()
                self.nic.bridge = bridges[0] if bridges else ""
                if hasattr(self, "bridge_row"):
                    self.bridge_row.set_text(self.nic.bridge)
        self._sync_mode_rows()
        if hasattr(self, "ports_group"):
            self._rebuild_ports()

    def _sync_mode_rows(self) -> None:
        if self.nic is None:
            return
        if hasattr(self, "bridge_row"):
            self.bridge_row.set_visible(self.nic.mode == "bridge")
        if hasattr(self, "ports_group"):
            self.ports_group.set_visible(self.nic.mode == "user")

    def _copy_mac(self) -> None:
        if self.nic is None:
            return
        self.dialog.window.get_clipboard().set(self.nic.mac)
        self.toast(_("Copied MAC address"))

    def _regenerate_mac(self, row: Adw.ActionRow) -> None:
        from runciter.core.models import new_mac

        if self.nic is None:
            return
        self.nic.mac = new_mac()
        row.set_subtitle(self.nic.mac)
        self.dialog.save()

    def _rebuild_ports(self) -> None:
        _clear_rows(self.ports_group, self._port_rows)
        self._locked = [w for w in self._locked if w.get_parent() is not None]
        if self.nic is None or not self.nic.hostfwd:
            empty = self.action(
                _("No port forwards"), _("The guest is reachable at its NAT address")
            )
            self.ports_group.add(empty)
            self._port_rows.append(empty)
            self.update_lock()
            return
        for index, rule in enumerate(self.nic.hostfwd):
            row = Adw.ActionRow(
                title=f"{rule.proto.upper()} {rule.host_port} → {rule.guest_port}",
                subtitle=_("127.0.0.1:{} forwards to guest port {}").format(
                    rule.host_port, rule.guest_port
                ),
            )
            remove = self.button(None, "user-trash-symbolic")
            remove.set_tooltip_text(_("Remove this forward"))
            remove.connect("clicked", lambda _b, i=index: self._remove_forward(i))
            row.add_suffix(remove)
            self._locked.append(remove)
            self.ports_group.add(row)
            self._port_rows.append(row)
        self.update_lock()

    def _add_forward(self) -> None:
        if self.nic is None:
            return
        dialog = Adw.AlertDialog(heading=_("Add port forward"))
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        proto = Adw.ComboRow()
        proto.set_title(_("Protocol"))
        proto.set_model(Gtk.StringList.new(["TCP", "UDP"]))
        host_spin = Adw.SpinRow.new_with_range(1, 65535, 1)
        host_spin.set_title(_("Host port"))
        host_spin.set_value(2222)
        guest_spin = Adw.SpinRow.new_with_range(1, 65535, 1)
        guest_spin.set_title(_("Guest port"))
        guest_spin.set_value(22)
        box.append(proto)
        box.append(host_spin)
        box.append(guest_spin)
        dialog.set_extra_child(box)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("add", _("Add"))
        dialog.set_response_appearance("add", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("add")

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            if response == "add":
                self.create_forward(
                    "tcp" if proto.get_selected() == 0 else "udp",
                    int(host_spin.get_value()),
                    int(guest_spin.get_value()),
                )

        dialog.connect("response", on_response)
        dialog.present(self.dialog)

    def create_forward(self, proto: str, host_port: int, guest_port: int) -> bool:
        if self.nic is None:
            return False
        self.nic.hostfwd.append(HostFwd(proto=proto, host_port=host_port, guest_port=guest_port))
        try:
            self.vm.validate()
        except ValidationError as exc:
            self.nic.hostfwd.pop()
            self.toast(str(exc))
            return False
        self.dialog.save()
        self._rebuild_ports()
        return True

    def _remove_forward(self, index: int) -> None:
        if self.nic is None:
            return
        self.nic.hostfwd.pop(index)
        self.dialog.save()
        self._rebuild_ports()

    def on_lock_changed(self) -> None:
        super().on_lock_changed()
        if self.nic is not None:
            user_mode = self.nic.mode == "user"
            for child in _children(self.ports_group):
                child.set_sensitive(not self.dialog.running and user_mode)
