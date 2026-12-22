"""Tests for host port conflict detection and runtime hostfwd reassignment."""

from __future__ import annotations

import socket

from runciter.core import network, presets
from runciter.core.models import HostFwd


def test_ssh_command_prefers_forward_then_guest_ip() -> None:
    vm = presets.build_vm("SSH", preset_id="linux")
    vm.nics[0].hostfwd = []
    assert network.ssh_command(vm, guest_ip=None) is None
    assert network.ssh_command(vm, guest_ip="192.168.1.7") == "ssh 192.168.1.7"

    vm.nics[0].hostfwd = [HostFwd(host_port=2222, guest_port=22)]
    assert network.ssh_command(vm, guest_ip="192.168.1.7") == "ssh -p 2222 localhost"


def test_guest_ipv4_from_agent() -> None:
    interfaces = [
        {
            "name": "lo",
            "ip-addresses": [{"ip-address-type": "ipv4", "ip-address": "127.0.0.1"}],
        },
        {
            "name": "eth0",
            "ip-addresses": [
                {"ip-address-type": "ipv6", "ip-address": "fe80::1"},
                {"ip-address-type": "ipv4", "ip-address": "10.0.2.15"},
            ],
        },
        {
            "name": "eth1",
            "ip-addresses": [{"ip-address-type": "ipv4", "ip-address": "192.168.1.5"}],
        },
    ]
    assert network.guest_ipv4(interfaces) == "10.0.2.15"
    assert network.guest_ipv4([]) is None
    loopback_only = [{"name": "lo", "ip-addresses": interfaces[0]["ip-addresses"]}]
    assert network.guest_ipv4(loopback_only) is None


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


def test_ssh_command_configured_and_runtime_override() -> None:
    vm = presets.build_vm("SSH VM", preset_id="linux")
    vm.nics[0].hostfwd[0].host_port = 2225
    assert network.ssh_host_port(vm) == 2225
    assert network.ssh_command(vm) == "ssh -p 2225 localhost"

    runtime = [{"proto": "tcp", "host_port": 2299, "guest_port": 22}]
    assert network.ssh_host_port(vm, runtime) == 2299
    assert network.ssh_command(vm, runtime) == "ssh -p 2299 localhost"

    vm.nics[0].hostfwd[0].host_port = 22
    assert network.ssh_command(vm) == "ssh localhost"

    vm.nics[0].hostfwd[0].guest_port = 8080
    assert network.ssh_command(vm) is None

    vm.nics[0].mode = "none"
    assert network.ssh_command(vm) is None
