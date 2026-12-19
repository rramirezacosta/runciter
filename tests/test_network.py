"""Tests for host port conflict detection and runtime hostfwd reassignment."""

from __future__ import annotations

import socket

from runciter.core import network, presets


def test_resolve_runtime_hostfwds_remaps_busy_port() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as holder:
        holder.bind(("127.0.0.1", 0))
        holder.listen(1)
        busy_port = int(holder.getsockname()[1])

        vm = presets.build_vm("Second VM", preset_id="freebsd")
        vm.nics[0].hostfwd[0].host_port = busy_port

        effective, remapped = network.resolve_runtime_hostfwds(vm)

        # Saved config is never mutated.
        assert vm.nics[0].hostfwd[0].host_port == busy_port
        # Runtime config gets a different, available port.
        new_port = effective.nics[0].hostfwd[0].host_port
        assert new_port != busy_port
        assert remapped == [("tcp", busy_port, new_port, 22)]
        assert network.is_port_available("tcp", new_port)


def test_configured_host_ports_and_pick_free_port() -> None:
    vm1 = presets.build_vm("One", preset_id="linux")
    vm1.nics[0].hostfwd[0].host_port = 23000
    vm2 = presets.build_vm("Two", preset_id="freebsd")
    vm2.nics[0].hostfwd[0].host_port = 23001

    used = network.configured_host_ports([vm1, vm2])
    assert ("tcp", 23000) in used
    assert ("tcp", 23001) in used

    picked = network.pick_free_port("tcp", 23000, reserved=used)
    assert picked >= 23002
    assert ("tcp", picked) not in used
