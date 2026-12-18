"""Networking helpers (user-mode slirp for 0.1; bridge helper later)."""

from __future__ import annotations

from runciter.core.models import HostFwd, NicConfig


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
