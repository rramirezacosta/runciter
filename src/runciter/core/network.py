"""Networking helpers (user-mode slirp for 0.1; bridge helper later)."""

from __future__ import annotations

import copy
import ipaddress
import socket
from collections.abc import Iterable

from runciter.core.models import HostFwd, NicConfig, VmConfig


def hostfwd_args(rules: list[HostFwd]) -> list[str]:
    """`hostfwd=` fragments for `-netdev user,...`."""
    return [f"hostfwd={rule.to_qemu()}" for rule in rules]


def user_netdev(nic: NicConfig, index: int) -> str:
    """The `-netdev user` argument for one NIC."""
    parts = [f"user,id=n{index}"]
    parts.extend(hostfwd_args(nic.hostfwd))
    return ",".join(parts)


def validate_ports(nics: list[NicConfig]) -> list[str]:
    """Human-readable port conflicts across all NICs."""
    problems: list[str] = []
    seen: dict[tuple[str, int], str] = {}
    for nic in nics:
        if nic.mode != "user":
            continue
        for rule in nic.hostfwd:
            key = (rule.proto, rule.host_port)
            if key in seen:
                problems.append(
                    f"host port {rule.host_port}/{rule.proto} is used by both "
                    f"{seen[key]} and {nic.id}"
                )
            else:
                seen[key] = nic.id
    return problems


def is_port_available(proto: str, port: int, host: str = "127.0.0.1") -> bool:
    """True when `(host, port)` can be bound right now without `SO_REUSEADDR`."""
    sock_type = socket.SOCK_DGRAM if proto == "udp" else socket.SOCK_STREAM
    with socket.socket(socket.AF_INET, sock_type) as sock:
        try:
            sock.bind((host, port))
        except OSError:
            return False
    return True


def pick_free_port(
    proto: str = "tcp",
    start: int = 2222,
    *,
    reserved: set[tuple[str, int]] | None = None,
    max_attempts: int = 200,
) -> int:
    """Find an available host port starting at `start`, skipping `reserved`."""
    taken = reserved or set()
    base = max(1, start)
    for offset in range(max_attempts):
        candidate = base + offset
        if candidate > 65535:
            break
        if (proto, candidate) in taken:
            continue
        if is_port_available(proto, candidate):
            return candidate
    # Fall back to an OS-assigned ephemeral port, avoiding reserved entries.
    sock_type = socket.SOCK_DGRAM if proto == "udp" else socket.SOCK_STREAM
    for _ in range(32):
        with socket.socket(socket.AF_INET, sock_type) as sock:
            sock.bind(("127.0.0.1", 0))
            port = int(sock.getsockname()[1])
        if (proto, port) not in taken:
            return port
    return port


def configured_host_ports(vms: Iterable[VmConfig]) -> set[tuple[str, int]]:
    """Collect all `(proto, host_port)` pairs configured across `vms`."""
    used: set[tuple[str, int]] = set()
    for vm in vms:
        for nic in vm.nics:
            if nic.mode == "user":
                for rule in nic.hostfwd:
                    used.add((rule.proto, rule.host_port))
    return used


def resolve_runtime_hostfwds(
    vm: VmConfig,
) -> tuple[VmConfig, list[tuple[str, int, int, int]]]:
    """Return a copy of `vm` with any busy hostfwd ports reassigned to free ports.

    Returns `(effective_vm, remapped)` where each remapped tuple is
    `(proto, requested_host_port, actual_host_port, guest_port)`.
    """
    effective = copy.deepcopy(vm)
    reserved: set[tuple[str, int]] = set()
    remapped: list[tuple[str, int, int, int]] = []

    for nic in effective.nics:
        if nic.mode != "user":
            continue
        for rule in nic.hostfwd:
            key = (rule.proto, rule.host_port)
            if key not in reserved and is_port_available(rule.proto, rule.host_port):
                reserved.add(key)
                continue
            new_port = pick_free_port(rule.proto, rule.host_port + 1, reserved=reserved)
            reserved.add((rule.proto, new_port))
            remapped.append((rule.proto, rule.host_port, new_port, rule.guest_port))
            rule.host_port = new_port

    return effective, remapped


def _valid_guest_ipv4(raw: str) -> str | None:
    try:
        addr = ipaddress.IPv4Address(raw.strip())
    except ValueError:
        return None
    if addr.is_loopback or addr.is_unspecified:
        return None
    return str(addr)


def guest_ipv4(interfaces: list[dict[str, object]]) -> str | None:
    """First non-loopback IPv4 address from `guest-network-get-interfaces`."""
    for iface in interfaces:
        if not isinstance(iface, dict) or str(iface.get("name", "")) == "lo":
            continue
        addresses = iface.get("ip-addresses")
        if not isinstance(addresses, list):
            continue
        for entry in addresses:
            if not isinstance(entry, dict) or entry.get("ip-address-type") != "ipv4":
                continue
            valid = _valid_guest_ipv4(str(entry.get("ip-address", "")))
            if valid is not None:
                return valid
    return None


def ssh_host_port(
    vm: VmConfig,
    runtime_hostfwds: list[dict[str, object]] | None = None,
) -> int | None:
    """Return the active (or configured) host TCP port forwarding to guest port 22."""
    if runtime_hostfwds:
        for entry in runtime_hostfwds:
            if not isinstance(entry, dict):
                continue
            proto = entry.get("proto", "tcp")
            guest_port = entry.get("guest_port")
            host_port = entry.get("host_port")
            if proto == "tcp" and guest_port == 22 and isinstance(host_port, int):
                return host_port
    for nic in vm.nics:
        if nic.mode != "user":
            continue
        for rule in nic.hostfwd:
            if rule.proto == "tcp" and rule.guest_port == 22:
                return rule.host_port
    return None


def ssh_command(
    vm: VmConfig,
    runtime_hostfwds: list[dict[str, object]] | None = None,
    guest_ip: str | None = None,
) -> str | None:
    """Return a ready-to-paste `ssh` command when the guest is reachable.

    Prefers a forwarded host port; with bridged networking (no hostfwd) it
    falls back to the guest IP reported by the guest agent.
    """
    port = ssh_host_port(vm, runtime_hostfwds)
    if port is None:
        valid_ip = _valid_guest_ipv4(guest_ip) if guest_ip else None
        return f"ssh {valid_ip}" if valid_ip else None
    if port == 22:
        return "ssh localhost"
    return f"ssh -p {port} localhost"
