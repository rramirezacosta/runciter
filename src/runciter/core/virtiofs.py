"""Shared directory (virtiofs) helpers: tags, virtiofsd argv and guest hints.

Pure Python: no GTK. `VmInstance` spawns one `virtiofsd` process per enabled
`SharedDirConfig` using the command lines built here.
"""

from __future__ import annotations

import os
import re
import shlex
from collections.abc import Iterable
from pathlib import Path

from runciter.core.models import SHARE_TAG_MAX_BYTES, SharedDirConfig

_SANITIZE_RE = re.compile(r"[^A-Za-z0-9._-]+")


def default_tag(path: str | Path, existing_tags: Iterable[str] = ()) -> str:
    """Derive a clean, unique, <=36-byte virtiofs mount tag from a host path."""
    name = Path(path).expanduser().name or "share"
    base = _SANITIZE_RE.sub("-", name).strip("-.")
    if not base:
        base = "share"
    base = base.lower()[:SHARE_TAG_MAX_BYTES]

    taken = set(existing_tags)
    if base not in taken:
        return base

    index = 2
    while True:
        suffix = f"-{index}"
        candidate = f"{base[: SHARE_TAG_MAX_BYTES - len(suffix)]}{suffix}"
        if candidate not in taken:
            return candidate
        index += 1


def next_share_id(shares: Iterable[SharedDirConfig]) -> str:
    """Return the next unused `s<n>` share id."""
    used = {share.id for share in shares}
    index = 0
    while f"s{index}" in used:
        index += 1
    return f"s{index}"


def parse_share_spec(
    spec: str,
    existing_shares: Iterable[SharedDirConfig] = (),
) -> SharedDirConfig:
    """Parse a CLI `--share PATH[:TAG][:ro]` specification into a `SharedDirConfig`."""
    raw = spec.strip()
    if not raw:
        raise ValueError("share specification must not be empty")

    read_only = False
    tag = ""
    parts = raw.split(":")
    if len(parts) >= 2 and parts[-1].lower() in ("ro", "rw"):
        read_only = parts.pop().lower() == "ro"
        if len(parts) >= 2:
            # Handle both PATH:TAG:ro and PATH::ro (empty explicit tag).
            tag = parts.pop()
    elif len(parts) >= 2 and parts[-1]:
        tag = parts.pop()
    path_str = ":".join(parts)
    if not path_str:
        raise ValueError(f"share specification {spec!r} is missing a directory path")

    resolved = str(Path(path_str).expanduser().resolve())
    shares_list = list(existing_shares)
    if not tag:
        tag = default_tag(resolved, (share.tag for share in shares_list))
    return SharedDirConfig(
        id=next_share_id(shares_list),
        path=resolved,
        tag=tag,
        read_only=read_only,
        enabled=True,
    )


def preferred_sandbox() -> str:
    """Choose the default `virtiofsd --sandbox` mode for the current environment.

    Inside Flatpak (`FLATPAK_ID` set), nested user namespaces are blocked by
    bubblewrap, so `virtiofsd` must run with `--sandbox=none`. Outside Flatpak,
    `namespace` isolates `virtiofsd` without requiring root.
    """
    if os.environ.get("FLATPAK_ID", "").strip():
        return "none"
    return "namespace"


def build_daemon_argv(
    binary: str,
    share: SharedDirConfig,
    socket_path: Path,
    *,
    sandbox: str | None = None,
    shared_dir: Path | None = None,
    thread_pool_size: int = 4,
) -> list[str]:
    """Build the `virtiofsd` command line for one shared directory."""
    resolved_dir = shared_dir if shared_dir is not None else Path(share.path).expanduser()
    mode = sandbox if sandbox is not None else preferred_sandbox()
    argv = [
        binary,
        "--socket-path",
        str(socket_path),
        "--shared-dir",
        str(resolved_dir),
        "--sandbox",
        mode,
        "--cache",
        "auto",
    ]
    if thread_pool_size > 0:
        argv += ["--thread-pool-size", str(thread_pool_size)]
    if mode == "namespace":
        argv += ["--inode-file-handles=prefer"]
    if share.read_only:
        argv.append("--readonly")
    return argv


def linux_mount_command(tag: str) -> str:
    """One-liner to mount a virtiofs share inside a Linux guest."""
    qtag = shlex.quote(tag)
    qmnt = shlex.quote(f"/mnt/{tag}")
    return f"sudo mkdir -p {qmnt} && sudo mount -t virtiofs {qtag} {qmnt}"


def linux_fstab_line(tag: str) -> str:
    """`/etc/fstab` entry to auto-mount a virtiofs share on boot in Linux."""
    return f"{tag} /mnt/{tag} virtiofs defaults,nofail 0 0"
