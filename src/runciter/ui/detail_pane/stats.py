"""Detail pane live stat cards, guest IP/SSH helpers, and hardware chips."""

from __future__ import annotations

import asyncio

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from runciter.core import network, qemu_args, storage  # noqa: E402
from runciter.core.events import VmState  # noqa: E402
from runciter.i18n import _, ngettext  # noqa: E402
from runciter.ui.widgets import label  # noqa: E402


class DetailStatsMixin:
    """Stat cards (CPU/RAM/disk/network), guest agent IP/SSH, and hardware grid."""

    def _rebuild_stats(self) -> None:
        for card in (self.cpu_card, self.mem_card, self.net_card):
            card.reset()
        self.disk_card.reset()
        self._update_stats_labels()

    def _sync_stats_layout(self) -> None:
        """Swap the live cards for one summary card while the VM is offline."""
        idle = self.state not in (VmState.RUNNING, VmState.PAUSED)
        if idle == self._stats_idle:
            return
        self._stats_idle = idle
        for widget in (
            self.cpu_card,
            self.mem_card,
            self.disk_card,
            self.net_card,
            self._idle_card,
        ):
            if widget.get_parent() is self._stats_grid:
                self._stats_grid.remove(widget)
        if idle:
            self._stats_grid.attach(self._idle_card, 0, 0, 2, 1)
            self._stats_grid.attach(self.disk_card, 0, 1, 2, 1)
        else:
            self._stats_grid.attach(self.cpu_card, 0, 0, 1, 1)
            self._stats_grid.attach(self.mem_card, 1, 0, 1, 1)
            self._stats_grid.attach(self.disk_card, 0, 1, 1, 1)
            self._stats_grid.attach(self.net_card, 1, 1, 1, 1)

    def _update_idle_card(self) -> None:
        if self.vm is None:
            return
        if self.state == VmState.ERROR:
            title = _("Could not start")
        elif self.state == VmState.HIBERNATED:
            title = _("Hibernated")
        elif self.state == VmState.STARTING:
            title = _("Starting…")
        elif self.state == VmState.STOPPING:
            title = _("Stopping…")
        else:
            title = _("Not running")
        firmware = "UEFI" if self.vm.system.firmware == "uefi" else "BIOS"
        summary = " · ".join(
            (
                f"{self.vm.cpu.count} vCPU",
                f"{storage.format_bytes(self.vm.memory.mb * 1024 * 1024)} RAM",
                firmware,
                self._net_label(),
            )
        )
        if self.state == VmState.ERROR:
            detail = self.state_detail.strip().splitlines()
            hint = detail[0] if detail else _("QEMU exited before the VM could start.")
        elif self.state == VmState.HIBERNATED:
            hint = _("Memory state saved to disk. Resume to continue where it left off.")
        elif self.state == VmState.STARTING:
            hint = _("Waiting for QEMU to boot…")
        elif self.state == VmState.STOPPING:
            hint = _("Waiting for QEMU to exit…")
        else:
            hint = _("Run the VM to see live CPU, memory and network stats.")
        self._idle_title.set_text(title)
        self._idle_summary.set_text(summary)
        self._idle_summary.set_tooltip_text(summary)
        self._idle_hint.set_text(hint)
        if self.state == VmState.ERROR:
            self._idle_hint.add_css_class("vm-sub-error")
        else:
            self._idle_hint.remove_css_class("vm-sub-error")

    def _update_stats_labels(self) -> None:
        if self.vm is None:
            return
        self._sync_stats_layout()
        if self.state not in (VmState.RUNNING, VmState.PAUSED):
            self._update_idle_card()
        if self.state == VmState.RUNNING:
            self.cpu_card.update("…", f"{self.vm.cpu.count} vCPU", active=True)
            self.mem_card.update("…", _("measuring"), active=True)
            self.net_card.update(self._net_label(), self._net_sub(), active=True)
        elif self.state == VmState.PAUSED:
            # Freeze the last measurements instead of blanking them: a paused
            # VM produces no new samples, but the last ones are still true.
            self.cpu_card.update(self._last_cpu or "0%", _("paused"), active=False)
            self.mem_card.update(
                self._last_mem or storage.format_bytes(self.vm.memory.mb * 1024 * 1024),
                _("paused"),
                active=False,
            )
            self.net_card.update(self._net_label(), _("paused"), active=False)
        # Offline states are rendered by the summary card; the live cards are
        # not in the layout, so they are left untouched.
        self._update_ssh_button()
        self._update_disk_card()

    def _update_disk_card(self) -> None:
        if self.vm is None:
            return
        disk_cfg = self.vm.disks[0] if self.vm.disks else None
        disk = self.window.store.resolve_path(self.vm, disk_cfg.path) if disk_cfg else None
        if disk is None or disk_cfg is None:
            self.disk_card.update("—", "no disk configured", active=False)
            self.disk_card.set_tooltip_text(None)
            self.disk_card.push_fraction(0.0)
            return
        self.disk_card.set_tooltip_text(str(disk))
        self._disk_stat_gen += 1
        gen = self._disk_stat_gen
        vm_id = self.vm.id
        disk_fmt = disk_cfg.format

        def measure() -> tuple[int, int | None]:
            try:
                size = disk.stat().st_size
            except OSError:
                return -1, None
            virtual = storage.qcow2_virtual_size(disk) if disk_fmt == "qcow2" else size
            return size, virtual

        def done(result: tuple[int, int | None]) -> None:
            if self.vm is None or self.vm.id != vm_id or self._disk_stat_gen != gen:
                return
            size, virtual = result
            if size < 0:
                self.disk_card.update("—", "disk missing (unmounted?)", active=False)
                self.disk_card.push_fraction(0.0)
                return
            if virtual and virtual > 0:
                fraction = min(1.0, size / virtual)
                self.disk_card.update(
                    f"{storage.format_bytes(size)} / {storage.format_bytes(virtual)}",
                    f"{disk.name} · on disk",
                    active=True,
                )
                self.disk_card.push_fraction(fraction)
            else:
                self.disk_card.update(
                    storage.format_bytes(size), f"{disk.name} · on disk", active=True
                )
                self.disk_card.push_fraction(0.0)

        def failed(_exc: BaseException) -> None:
            if self.vm is None or self.vm.id != vm_id or self._disk_stat_gen != gen:
                return
            self.disk_card.update("—", "disk missing (unmounted?)", active=False)
            self.disk_card.push_fraction(0.0)

        self.window.bridge.submit(asyncio.to_thread(measure), on_done=done, on_error=failed)

    def _runtime_hostfwds(self) -> list[dict[str, object]] | None:
        if self.vm is None or self.state not in (VmState.RUNNING, VmState.PAUSED):
            return None
        cache = self._runtime_hostfwd_cache
        if cache is not None and cache[0] == self.vm.id and cache[1] == self.state:
            return cache[2]
        runtime_state = self.window.store.read_state(self.vm.id)
        raw = runtime_state.get("hostfwd")
        result = raw if isinstance(raw, list) else None
        self._runtime_hostfwd_cache = (self.vm.id, self.state, result)
        return result

    def _net_label(self) -> str:
        if self.vm is None:
            return "None"
        if not self.vm.nics:
            return "None"
        nic = self.vm.nics[0]
        if nic.mode == "none":
            return "None"
        if nic.mode == "bridge":
            bridge = _("Bridge")
            return f"{bridge} · {nic.bridge}" if nic.bridge else bridge
        forward = ""
        runtime_fwds = self._runtime_hostfwds()
        if runtime_fwds:
            first = runtime_fwds[0]
            if isinstance(first, dict) and "host_port" in first and "guest_port" in first:
                forward = f" · {first['host_port']}→{first['guest_port']}"
        if not forward and nic.hostfwd:
            rule = nic.hostfwd[0]
            forward = f" · {rule.host_port}→{rule.guest_port}"
        return f"User{forward}"

    def _net_sub(self) -> str:
        if self.vm is not None and self.vm.nics and self.vm.nics[0].mode == "bridge":
            return _("bridged network")
        if self._guest_ip:
            return f"slirp · guest {self._guest_ip}"
        return "slirp · 10.0.2.0/24"

    def _fetch_guest_ip(self) -> None:
        """Probe the guest agent in the background for its status and IP."""
        if self.vm is None or self.state != VmState.RUNNING:
            return
        manager = self.window.bridge.manager
        if manager is None:
            return
        vm_id = self.vm.id
        self._guest_ip_gen += 1
        gen = self._guest_ip_gen

        self.window.bridge.submit(
            manager.guest_info(vm_id),
            on_done=lambda result: self._on_guest_info(gen, vm_id, *result),
            on_error=lambda _exc: self._on_guest_info(gen, vm_id, False, None),
        )

    def _on_guest_info(self, gen: int, vm_id: str, online: bool, ip: str | None) -> None:
        if gen != self._guest_ip_gen or self.vm is None or self.vm.id != vm_id:
            return
        changed = (online, ip) != (self._agent_online, self._guest_ip)
        self._agent_online = online
        self._guest_ip = ip
        if not changed or self.state != VmState.RUNNING:
            return
        self._rebuild_badges()
        self._update_ssh_button()
        self.net_card.update(self._net_label(), self._net_sub(), active=True)

    def _current_ssh_command(self) -> str | None:
        if self.vm is None:
            return None
        return network.ssh_command(self.vm, self._runtime_hostfwds(), self._guest_ip)

    def _update_ssh_button(self) -> None:
        cmd = self._current_ssh_command()
        if cmd is None:
            self._copy_ssh_btn.set_visible(False)
            return
        self._copy_ssh_btn.set_tooltip_text(_("Copy SSH command ({})").format(cmd))
        self._copy_ssh_btn.set_visible(True)

    def _copy_ssh_command(self) -> None:
        cmd = self._current_ssh_command()
        if not cmd:
            return
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set(cmd)
            self.window._toast(_("Copied: {}").format(cmd))

    def _rebuild_hardware(self) -> None:
        if self.vm is None:
            return
        self._clear(self._hardware_card)
        self._hardware_card.append(label(_("Hardware"), "card-title"))
        grid = Gtk.Grid()
        grid.set_column_homogeneous(True)
        grid.set_column_spacing(8)
        grid.set_row_spacing(8)
        use_gl = qemu_args.effective_gl(self.vm, self.window.gl_supported)
        if self.vm.system.arch == "aarch64":
            display_device = "virtio-gpu-gl-pci" if use_gl else "virtio-gpu-pci"
        else:
            display_device = "virtio-vga-gl" if use_gl else "virtio-vga"
        chips = [
            (
                f"{self.vm.cpu.count} vCPU",
                "virtio",
                "system",
                _("Open CPU and memory settings"),
            ),
            (
                f"{storage.format_bytes(self.vm.memory.mb * 1024 * 1024)} RAM",
                "balloon" if self.vm.extras.balloon else "static",
                "system",
                _("Open CPU and memory settings"),
            ),
            (
                self.vm.disks[0].path.split("/")[-1] if self.vm.disks else _("no disk"),
                "boot",
                "drives",
                _("Open drive settings"),
            ),
            (
                display_device,
                "3D GL" if use_gl else "2D",
                "display",
                _("Open display settings"),
            ),
            (
                self.vm.system.firmware.upper(),
                "firmware",
                "system",
                _("Open firmware settings"),
            ),
            (
                self.vm.nics[0].mode if self.vm.nics else "none",
                "network",
                "network",
                _("Open network settings"),
            ),
        ]
        enabled_shares = [s for s in self.vm.shares if s.enabled]
        if enabled_shares:
            count = len(enabled_shares)
            shares_label = ngettext("{} folder", "{} folders", count).format(count)
            chips.append((shares_label, "virtiofs", "sharing", _("Open shared folder settings")))
        for index, (key, value, target, tooltip) in enumerate(chips):
            chip = self._hardware_chip(key, value, target, tooltip)
            grid.attach(chip, index % 3, index // 3, 1, 1)
        self._hardware_card.append(grid)

    def _hardware_chip(self, key: str, value: str, target: str, tooltip: str) -> Gtk.Button:
        """A hardware summary chip that opens the matching settings page."""
        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        key_label = label(key, "chip-value")
        key_label.set_hexpand(True)
        key_label.set_halign(Gtk.Align.CENTER)
        value_label = label(value)
        value_label.set_halign(Gtk.Align.CENTER)
        content.append(key_label)
        content.append(value_label)
        chip = Gtk.Button()
        chip.add_css_class("chip")
        chip.add_css_class("chip-button")
        chip.set_hexpand(True)
        chip.set_tooltip_text(tooltip)
        chip.set_child(content)
        chip.connect(
            "clicked",
            lambda _b: self.window.activate_action("win.edit-page", GLib.Variant("s", target)),
        )
        return chip
