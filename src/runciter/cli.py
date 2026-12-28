"""Headless CLI: create, start, stop, inspect and snapshot VMs.

Runs the same engine as the GUI on a plain asyncio loop, which keeps the core
honest (no GTK imports anywhere below `runciter.core`).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import signal
import sys
from collections.abc import AsyncIterator
from pathlib import Path

from runciter import __version__
from runciter.core import (
    hibernate,
    host,
    network,
    os_detect,
    presets,
    storage,
    unattend,
    virtio,
    virtiofs,
)
from runciter.core.events import StateChanged, VmState
from runciter.core.instance import VmInstance, running_vm_pid, vm_is_running
from runciter.core.manager import VmManager
from runciter.core.models import AUDIO_MODELS, SharedDirConfig, ValidationError, VmConfig
from runciter.core.store import Store


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="runciter",
        description="Run and manage virtual machines with QEMU.",
    )
    parser.add_argument("--version", action="version", version=f"runciter {__version__}")
    sub = parser.add_subparsers(dest="command", required=False, metavar="COMMAND")

    p_list = sub.add_parser("list", help="list VMs")
    p_list.set_defaults(func=_cmd_list)

    p_create = sub.add_parser("create", help="create a VM")
    p_create.add_argument("name")
    p_create.add_argument(
        "--preset", default=presets.DEFAULT_PRESET, choices=sorted(presets.PRESETS)
    )
    p_create.add_argument("--iso", help="installer ISO to attach")
    p_create.add_argument("--cpus", type=int)
    p_create.add_argument("--memory", type=int, metavar="MB")
    p_create.add_argument("--disk-size", type=int, metavar="GB")
    p_create.add_argument(
        "--disk-dir",
        metavar="PATH",
        help="directory where the new disk image should be created",
    )
    p_create.add_argument(
        "--disk",
        metavar="PATH",
        help="attach an existing qcow2 or raw disk image instead of creating one",
    )
    p_create.add_argument("--arch", default=host.host_arch(), choices=("x86_64", "aarch64"))
    p_create.add_argument(
        "--virtio-drivers",
        action="store_true",
        help="download (if needed) and attach the Windows VirtIO drivers ISO",
    )
    p_create.add_argument(
        "--unattended",
        action="store_true",
        help="generate and attach a Windows autounattend.xml ISO",
    )
    p_create.add_argument("--win-user", default=None, help="Windows local username")
    p_create.add_argument("--win-password", default="", help="Windows local password")
    p_create.add_argument(
        "--win-password-stdin",
        action="store_true",
        help="read the Windows local password from stdin (avoids exposing it in process args)",
    )
    p_create.add_argument("--win-locale", default=None, help="Windows locale/keyboard (e.g. en-US)")
    p_create.add_argument("--win-product-key", default="", help="Windows product key (optional)")
    p_create.add_argument(
        "--no-auto-logon",
        action="store_true",
        help="do not enable automatic sign-in for unattended Windows install",
    )
    p_create.add_argument(
        "--share",
        action="append",
        default=[],
        metavar="PATH[:TAG][:ro]",
        help="share a host directory with the VM via virtiofs (repeatable)",
    )
    p_create.add_argument(
        "--no-audio",
        action="store_true",
        help="disable the virtual audio device",
    )
    p_create.add_argument(
        "--audio-model",
        choices=AUDIO_MODELS,
        default=None,
        help="virtual audio device model (hda or virtio)",
    )
    p_create.add_argument(
        "--microphone",
        action="store_true",
        help="enable guest microphone input (Intel HDA duplex)",
    )
    p_create.set_defaults(func=_cmd_create)

    p_info = sub.add_parser("info", help="show a VM's configuration")
    p_info.add_argument("vm")
    p_info.set_defaults(func=_cmd_info)

    p_start = sub.add_parser("start", help="start a VM (foreground)")
    p_start.add_argument("vm")
    p_start.add_argument("--headless", action="store_true", help="no console display")
    p_start.add_argument("--tcg", action="store_true", help="force TCG (no KVM)")
    p_start.add_argument("--timeout", type=float, help="stop automatically after N seconds")
    p_start.set_defaults(func=_cmd_start)

    p_stop = sub.add_parser("stop", help="stop a running VM")
    p_stop.add_argument("vm")
    p_stop.add_argument("--force", action="store_true", help="skip the graceful shutdown")
    p_stop.set_defaults(func=_cmd_stop)

    p_status = sub.add_parser("status", help="show VM state")
    p_status.add_argument("vm", nargs="?")
    p_status.set_defaults(func=_cmd_status)

    p_delete = sub.add_parser("delete", help="delete a VM and its files")
    p_delete.add_argument("vm")
    p_delete.add_argument("--keep-files", action="store_true")
    p_delete.add_argument(
        "--delete-external-disks",
        action="store_true",
        help="also delete disk images stored outside the VM folder",
    )
    p_delete.set_defaults(func=_cmd_delete)

    p_console = sub.add_parser("console", help="open the console window for a running VM")
    p_console.add_argument("vm")
    p_console.set_defaults(func=_cmd_console)

    p_snap = sub.add_parser("snapshot", help="stopped-state snapshots (qcow2 internal)")
    snap_sub = p_snap.add_subparsers(dest="snapshot_command", required=True, metavar="ACTION")
    for action in ("create", "list", "restore", "delete"):
        p = snap_sub.add_parser(action)
        p.add_argument("vm")
        if action != "list":
            p.add_argument("name")
    p_snap.set_defaults(func=_cmd_snapshot)

    p_hib = sub.add_parser(
        "hibernate", help="save a VM's memory state to disk and restore it later"
    )
    hib_sub = p_hib.add_subparsers(dest="hibernate_command", required=True, metavar="ACTION")
    for action, action_help in (
        ("save", "freeze the VM and write its state to disk"),
        ("restore", "boot the VM from its saved state"),
        ("discard", "delete the saved state"),
        ("status", "show the saved state"),
    ):
        p = hib_sub.add_parser(action, help=action_help)
        p.add_argument("vm")
        if action in ("save", "restore"):
            p.add_argument(
                "--force",
                action="store_true",
                help="override configuration/QEMU version compatibility checks",
            )
    p_hib.set_defaults(func=_cmd_hibernate)

    p_drv = sub.add_parser("drivers", help="manage Windows VirtIO guest drivers ISO")
    drv_sub = p_drv.add_subparsers(dest="drivers_command", required=True, metavar="ACTION")
    drv_sub.add_parser("status", help="show whether virtio-win.iso is cached")
    drv_sub.add_parser("download", help="download and cache virtio-win.iso")
    for action in ("attach", "detach"):
        p = drv_sub.add_parser(action, help=f"{action} virtio-win.iso on a VM")
        p.add_argument("vm")
    p_drv.set_defaults(func=_cmd_drivers)

    p_unattend = sub.add_parser("unattend", help="manage Windows unattended install media")
    unattend_sub = p_unattend.add_subparsers(
        dest="unattend_command", required=True, metavar="ACTION"
    )
    p_unattend_rm = unattend_sub.add_parser(
        "remove", help="detach and delete unattend.iso from a VM"
    )
    p_unattend_rm.add_argument("vm")
    p_unattend.set_defaults(func=_cmd_unattend)

    p_share = sub.add_parser("share", help="manage shared directories (virtiofs)")
    share_sub = p_share.add_subparsers(dest="share_command", required=True, metavar="ACTION")
    p_share_list = share_sub.add_parser("list", help="list shared directories on a VM")
    p_share_list.add_argument("vm")
    p_share_add = share_sub.add_parser("add", help="add a shared host directory to a VM")
    p_share_add.add_argument("vm")
    p_share_add.add_argument("path", help="host directory path to share")
    p_share_add.add_argument(
        "--tag", default=None, help="virtiofs mount tag (auto-generated if omitted)"
    )
    p_share_add.add_argument(
        "--read-only", action="store_true", help="mount read-only in the guest"
    )
    for action in ("remove", "enable", "disable"):
        p = share_sub.add_parser(action, help=f"{action} a shared directory on a VM")
        p.add_argument("vm")
        p.add_argument("target", help="share id or mount tag")
    p_share.set_defaults(func=_cmd_share)

    return parser


# -- helpers ---------------------------------------------------------------


def _store() -> Store:
    store = Store()
    store.ensure_dirs()
    return store


def _resolve_vm(store: Store, needle: str) -> VmConfig:
    cleaned = needle.strip()
    if not cleaned:
        raise SystemExit("error: VM name or id must not be empty")
    vms = store.list_vms()
    lowered = cleaned.lower()
    for vm in vms:
        if vm.id.lower() == lowered:
            return vm
    matches = [vm for vm in vms if vm.id.lower().startswith(lowered)]
    if len(matches) == 1:
        return matches[0]
    named = [vm for vm in vms if vm.name.lower() == lowered]
    if len(named) == 1:
        return named[0]
    partial = [vm for vm in vms if lowered in vm.name.lower()]
    # One VM can match both by id prefix and by name substring; dedupe by id
    # so that is not reported as an ambiguity.
    candidates = {vm.id: vm for vm in (*matches, *partial)}
    if len(candidates) > 1:
        raise SystemExit(f"error: {needle!r} matches several VMs; use the id")
    if candidates:
        return next(iter(candidates.values()))
    raise SystemExit(f"error: no VM matches {needle!r}")


def _primary_disk(store: Store, vm: VmConfig) -> Path:
    return store.resolve_path(vm, vm.disks[0].path)


@contextlib.asynccontextmanager
async def _attached_instance(store: Store, vm_id: str) -> AsyncIterator[VmInstance | None]:
    """Attach to a running VM for a one-shot command, then detach cleanly."""
    instance = VmManager(store).instance(vm_id)
    attached = await instance.attach()
    try:
        yield instance if attached else None
    finally:
        await instance.detach()


def _state_summary(store: Store, vm_id: str) -> str:
    manifest = hibernate.load_manifest(store.vm_dir(vm_id))
    if manifest is not None:
        size = storage.format_bytes(manifest.state_size)
        return f"hibernated ({size}, {manifest.created})"
    pid = running_vm_pid(store, vm_id)
    if pid is not None:
        return f"running (pid {pid})"
    if vm_is_running(store, vm_id):
        return "running"
    if store.read_state(vm_id):
        return "stopped (stale state)"
    return "stopped"


# -- sync commands -----------------------------------------------------------


def _cmd_list(args: argparse.Namespace) -> int:
    store = _store()
    vms = store.list_vms()
    if not vms:
        print("no VMs yet; create one with: runciter create NAME --iso /path/to.iso")
        return 0
    for vm in vms:
        print(
            f"{vm.id[:8]}  {vm.name:<28} {vm.cpu.count} vCPU · "
            f"{storage.format_bytes(vm.memory.mb * 1024 * 1024)} · "
            f"{vm.system.firmware:<4} · {_state_summary(store, vm.id)}"
        )
    return 0


def _cmd_create(args: argparse.Namespace) -> int:
    if args.disk and (args.disk_dir or args.disk_size is not None):
        raise SystemExit("error: --disk cannot be combined with --disk-dir or --disk-size")
    if args.disk_size is not None and args.disk_size < 1:
        raise RuntimeError("disk size must be at least 1 GB")
    iso_resolved: Path | None = None
    if args.iso:
        iso_resolved = Path(args.iso).expanduser().resolve()
        if not iso_resolved.is_file():
            raise SystemExit(f"error: ISO not found: {args.iso}")

    store = _store()
    vm = presets.build_vm(
        args.name,
        preset_id=args.preset,
        arch=args.arch,
        iso_path=str(iso_resolved) if iso_resolved is not None else None,
        cpus=args.cpus,
        memory_mb=args.memory,
    )
    iso_volume = storage.iso_volume_label(iso_resolved) if iso_resolved is not None else None
    vm.os_hint = os_detect.detect_os_hint(
        iso_path=str(iso_resolved) if iso_resolved is not None else None,
        volume_label=iso_volume,
        name=args.name,
        fallback=vm.os_hint,
    )
    if vm.nics and vm.nics[0].mode == "user" and vm.nics[0].hostfwd:
        used_ports = network.configured_host_ports(store.list_vms())
        rule = vm.nics[0].hostfwd[0]
        rule.host_port = network.pick_free_port(rule.proto, rule.host_port, reserved=used_ports)

    if getattr(args, "no_audio", False):
        vm.audio.enabled = False
    if getattr(args, "audio_model", None):
        vm.audio.model = args.audio_model
    if getattr(args, "microphone", False):
        vm.audio.microphone = True

    for raw_spec in getattr(args, "share", []) or []:
        try:
            share = virtiofs.parse_share_spec(raw_spec, vm.shares)
        except ValueError as exc:
            raise SystemExit(f"error: {exc}") from None
        if not Path(share.path).expanduser().is_dir():
            raise SystemExit(f"error: shared directory not found: {share.path}")
        vm.shares.append(share)

    wants_virtio = bool(getattr(args, "virtio_drivers", False))

    unattend_cfg: unattend.UnattendConfig | None = None
    if getattr(args, "unattended", False):
        raw_user = args.win_user if args.win_user is not None else unattend.default_username()
        try:
            username = unattend.validate_username(raw_user)
        except ValueError as exc:
            raise SystemExit(f"error: {exc}") from None
        win_password = (
            sys.stdin.readline().rstrip("\r\n")
            if getattr(args, "win_password_stdin", False)
            else (args.win_password or "")
        )
        unattend_cfg = unattend.UnattendConfig(
            username=username,
            password=win_password,
            computer_name=vm.name,
            locale=args.win_locale or unattend.detect_host_locale(),
            product_key=(args.win_product_key or "").strip(),
            firmware=vm.system.firmware,
            arch=args.arch,
            auto_logon=not getattr(args, "no_auto_logon", False),
            bypass_checks=not (vm.system.tpm and vm.system.secure_boot),
            install_virtio_tools=wants_virtio,
        )
        unattend.attach_unattend_iso(vm, unattend.UNATTEND_FILENAME)

    if args.disk:
        disk = Path(args.disk).expanduser().resolve()
        if not disk.is_file():
            raise SystemExit(f"error: disk image not found: {args.disk}")
        vm.disks[0].path = store.relative_path(vm, disk)
        vm.disks[0].format = storage.detect_disk_format(disk)
        vm.disks[0].managed = False
        size = None
    else:
        base_dir = Path(args.disk_dir).expanduser() if args.disk_dir else None
        disk = store.default_disk_path(vm, "disk0.qcow2", base_dir=base_dir)
        vm.disks[0].path = store.relative_path(vm, disk)
        size = presets.disk_size_for(args.preset, args.disk_size)

    # Validate the entire VM config before triggering a large VirtIO ISO download.
    vm.validate()
    if wants_virtio:
        iso_path = asyncio.run(virtio.ensure_virtio_iso(store.paths))
        virtio.attach_virtio_iso(vm, iso_path)

    vm_dir = store.create(vm)
    try:
        if unattend_cfg is not None:
            unattend.build_unattend_iso(unattend.unattend_iso_path(vm_dir), unattend_cfg)
        if size is not None:
            asyncio.run(storage.create_disk(disk, size))
    except BaseException:
        # Do not leave a half-created VM (config without a usable disk) behind.
        # A freshly created disk is ours to delete; an existing one is not.
        store.delete(vm.id, remove_files=True, remove_external_disks=size is not None)
        raise

    print(f"created {vm.name} ({vm.id})")
    print(f"  config: {vm_dir / 'vm.toml'}")
    if size is not None:
        print(f"  disk:   {disk} ({size} GB)")
    else:
        print(f"  disk:   {disk} (existing {vm.disks[0].format})")

    for item in vm.media:
        if item.attached:
            if virtio.is_virtio_media(item):
                label_name = "virtio"
            elif unattend.is_unattend_media(item):
                label_name = "unattend"
            else:
                label_name = "iso"
            print(f"  {label_name:<8} {item.path}")
    for share in vm.shares:
        mode = "ro" if share.read_only else "rw"
        print(f"  share    {share.tag} -> {share.path} ({mode})")
    print(f"start it with: runciter start {vm.id[:8]}")
    return 0


def _cmd_info(args: argparse.Namespace) -> int:
    store = _store()
    vm = _resolve_vm(store, args.vm)
    import tomli_w

    print(f"# {vm.name} ({vm.id})")
    print(tomli_w.dumps(vm.to_dict()), end="")
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    store = _store()
    if args.vm:
        vm = _resolve_vm(store, args.vm)
        print(f"{vm.name} ({vm.id[:8]}): {_state_summary(store, vm.id)}")
        manifest = hibernate.load_manifest(store.vm_dir(vm.id))
        if manifest is not None:
            print(
                f"  hibernate: {manifest.created} · "
                f"{storage.format_bytes(manifest.state_size)} · "
                f"QEMU {manifest.qemu_version or 'unknown'}"
            )
            return 0
        state = store.read_state(vm.id)
        for key in ("pid", "display", "gl", "bus_address"):
            if key in state and state[key] not in (None, ""):
                print(f"  {key}: {state[key]}")
        return 0
    for vm in store.list_vms():
        print(f"{vm.id[:8]}  {vm.name:<28} {_state_summary(store, vm.id)}")
    return 0


def _cmd_delete(args: argparse.Namespace) -> int:
    if args.keep_files and args.delete_external_disks:
        raise SystemExit("error: --keep-files cannot be combined with --delete-external-disks")
    store = _store()
    vm = _resolve_vm(store, args.vm)
    if vm_is_running(store, vm.id):
        raise SystemExit("error: VM is running; stop it first")
    external = store.external_disk_paths(vm)
    store.delete(
        vm.id,
        remove_files=not args.keep_files,
        remove_external_disks=bool(args.delete_external_disks),
    )
    print(f"deleted {vm.name} ({vm.id})")
    if external and not args.keep_files and not args.delete_external_disks:
        for path, _managed in external:
            print(f"  kept external disk: {path}")
    return 0


# -- async commands ----------------------------------------------------------


async def _cmd_start_async(args: argparse.Namespace) -> int:
    store = _store()
    vm = _resolve_vm(store, args.vm)
    manager = VmManager(store)
    instance = manager.instance(vm.id)

    finished = asyncio.Event()

    def on_event(event: object) -> None:
        if isinstance(event, StateChanged) and event.vm_id == vm.id:
            suffix = f" ({event.detail})" if event.detail else ""
            print(f"[{event.state.value}]{suffix}", flush=True)
            if event.state in (VmState.STOPPED, VmState.ERROR):
                finished.set()

    unsubscribe = manager.events.subscribe(on_event)
    interrupted = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, interrupted.set)

    try:
        await instance.start(
            display="none" if args.headless else "dbus",
            accel="tcg" if args.tcg else None,
            serial="stdio" if args.headless else "socket",
        )
        waiter = asyncio.create_task(finished.wait())
        interrupter = asyncio.create_task(interrupted.wait())
        try:
            await asyncio.wait(
                {waiter, interrupter},
                timeout=args.timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            for task in (waiter, interrupter):
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        if instance.state not in (VmState.STOPPED, VmState.ERROR):
            print("stopping VM…", flush=True)
            await instance.stop()
    finally:
        unsubscribe()
        for sig in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError):
                loop.remove_signal_handler(sig)
    return 0 if instance.state != VmState.ERROR else 1


async def _cmd_stop_async(args: argparse.Namespace) -> int:
    store = _store()
    vm = _resolve_vm(store, args.vm)
    manager = VmManager(store)
    instance = manager.instance(vm.id)
    if not await instance.attach():
        print(f"{vm.name} is not running")
        return 0
    try:
        await instance.stop(force=args.force)
    finally:
        if instance.qmp is not None:
            await instance.detach()
    print(f"stopped {vm.name}")
    return 0


def _cmd_start(args: argparse.Namespace) -> int:
    return asyncio.run(_cmd_start_async(args))


def _cmd_stop(args: argparse.Namespace) -> int:
    return asyncio.run(_cmd_stop_async(args))


def _cmd_console(args: argparse.Namespace) -> int:
    store = _store()
    vm = _resolve_vm(store, args.vm)
    if hibernate.load_manifest(store.vm_dir(vm.id)) is not None:
        raise SystemExit("error: VM is hibernated; restore it first")
    try:
        from runciter.ui.console_window import open_console
    except ImportError as exc:
        raise SystemExit(f"error: console is not available: {exc}") from exc
    return open_console(vm)


def _cmd_snapshot(args: argparse.Namespace) -> int:
    store = _store()
    vm = _resolve_vm(store, args.vm)
    if vm_is_running(store, vm.id):
        raise SystemExit("error: snapshots require the VM to be stopped")
    if hibernate.load_manifest(store.vm_dir(vm.id)) is not None:
        raise SystemExit("error: restore or discard the saved hibernation state first")
    disk = _primary_disk(store, vm)
    if vm.disks[0].format != "qcow2":
        raise SystemExit("error: snapshots are only supported on qcow2 disks")
    if vm.disks[0].encrypted:
        raise SystemExit("error: snapshots are not supported on encrypted disks yet")
    action = args.snapshot_command
    if action != "list" and not args.name.strip():
        raise SystemExit("error: snapshot name must not be empty")
    if action == "list":
        snapshots = asyncio.run(storage.list_snapshots(disk))
        if not snapshots:
            print("no snapshots")
        for snap in snapshots:
            print(f"{snap.tag:<32} {snap.date:<24} {storage.format_bytes(snap.vm_size)}")
    elif action == "create":
        asyncio.run(storage.create_snapshot(disk, args.name))
        print(f"created snapshot {args.name!r} of {vm.name}")
    elif action == "restore":
        asyncio.run(storage.restore_snapshot(disk, args.name))
        print(f"restored snapshot {args.name!r} of {vm.name}")
    elif action == "delete":
        asyncio.run(storage.delete_snapshot(disk, args.name))
        print(f"deleted snapshot {args.name!r} of {vm.name}")
    return 0


def _cmd_hibernate(args: argparse.Namespace) -> int:
    store = _store()
    vm = _resolve_vm(store, args.vm)
    action = args.hibernate_command
    if action == "status":
        manifest = hibernate.load_manifest(store.vm_dir(vm.id))
        if manifest is None:
            print(f"{vm.name} has no saved hibernation state")
            return 0
        print(f"saved state of {vm.name}:")
        print(f"  created: {manifest.created}")
        print(f"  size:    {storage.format_bytes(manifest.state_size)}")
        print(
            f"  qemu:    {manifest.qemu_version or 'unknown'} · "
            f"accel={manifest.accel} · gl={manifest.gl}"
        )
        if manifest.was_paused:
            print("  guest was paused when saved")
        return 0
    return asyncio.run(_cmd_hibernate_async(args, store, vm))


async def _cmd_hibernate_async(args: argparse.Namespace, store: Store, vm: VmConfig) -> int:
    manager = VmManager(store)
    instance = manager.instance(vm.id)
    action = args.hibernate_command
    if action == "save":
        if not instance.is_running and not await instance.attach():
            if instance.state == VmState.HIBERNATED:
                raise SystemExit("error: VM is already hibernated; restore or discard it first")
            raise SystemExit("error: VM is not running")
        try:
            manifest = await instance.hibernate(force=args.force)
        finally:
            if instance.qmp is not None:
                await instance.detach()
        print(f"hibernated {vm.name}: {storage.format_bytes(manifest.state_size)} saved to disk")
    elif action == "restore":
        await manager.restore(vm.id, force=args.force)
        await instance.detach()
        print(f"restored {vm.name}")
    else:  # discard
        await manager.discard_hibernate(vm.id)
        print(f"discarded the saved state of {vm.name}")
    return 0


def _cmd_drivers(args: argparse.Namespace) -> int:
    store = _store()
    action = args.drivers_command
    if action == "status":
        found = virtio.find_virtio_iso(store.paths)
        if found is None:
            print(f"not downloaded (target: {virtio.cached_iso_path(store.paths)})")
            return 0
        size = storage.format_bytes(found.stat().st_size)
        print(f"{found} ({size})")
        return 0
    if action == "download":
        path = asyncio.run(virtio.download_virtio_iso(store.paths))
        print(f"downloaded VirtIO drivers ISO: {path}")
        return 0
    vm = _resolve_vm(store, args.vm)
    if hibernate.load_manifest(store.vm_dir(vm.id)) is not None:
        raise SystemExit("error: restore or discard the saved hibernation state first")
    if action == "attach":
        iso_path = asyncio.run(virtio.ensure_virtio_iso(store.paths))

        async def _live_insert() -> bool:
            async with _attached_instance(store, vm.id) as inst:
                if inst is None:
                    return False
                await inst.insert_cdrom(iso_path)
                return True

        live = asyncio.run(_live_insert())
        virtio.attach_virtio_iso(vm, iso_path)
        store.save(vm)
        suffix = " (inserted into running VM)" if live else ""
        print(f"attached VirtIO drivers ISO to {vm.name}{suffix}: {iso_path}")
        return 0
    if action == "detach":
        changed = virtio.detach_virtio_iso(vm)
        live = False
        if changed:

            async def _live_eject() -> bool:
                async with _attached_instance(store, vm.id) as inst:
                    if inst is None:
                        return False
                    with contextlib.suppress(RuntimeError):
                        await inst.eject_cdrom()
                    return True

            live = asyncio.run(_live_eject())
            store.save(vm)
        suffix = " (ejected from running VM)" if live else ""
        print(f"detached VirtIO drivers ISO from {vm.name}{suffix}")
        return 0
    return 0


def _cmd_unattend(args: argparse.Namespace) -> int:
    store = _store()
    vm = _resolve_vm(store, args.vm)
    if hibernate.load_manifest(store.vm_dir(vm.id)) is not None:
        raise SystemExit("error: restore or discard the saved hibernation state first")
    if args.unattend_command == "remove":
        iso_path = unattend.unattend_iso_path(store.vm_dir(vm.id))
        had_media = unattend.has_unattend_iso(vm)
        live = False
        if had_media:

            async def _live_eject() -> bool:
                async with _attached_instance(store, vm.id) as inst:
                    if inst is None:
                        return False
                    with contextlib.suppress(RuntimeError):
                        await inst.eject_cdrom(device_id=unattend.UNATTEND_DEVICE_ID)
                    return True

            live = asyncio.run(_live_eject())
        changed = unattend.detach_unattend_iso(vm, delete_file=iso_path)
        if changed:
            store.save(vm)
        suffix = " (ejected from running VM)" if live else ""
        print(f"removed unattended install media from {vm.name}{suffix}")
    return 0


def _find_share(vm: VmConfig, target: str) -> SharedDirConfig | None:
    lowered = target.lower()
    for share in vm.shares:
        if share.id.lower() == lowered or share.tag.lower() == lowered:
            return share
    return None


def _cmd_share(args: argparse.Namespace) -> int:
    store = _store()
    vm = _resolve_vm(store, args.vm)
    action = args.share_command

    if action == "list":
        if not vm.shares:
            print("no shared directories")
            return 0
        for item in vm.shares:
            mode = "ro" if item.read_only else "rw"
            status = "enabled" if item.enabled else "disabled"
            print(f"{item.id:<4} {item.tag:<20} {mode:<3} {status:<9} {item.path}")
            if item.enabled:
                print(f"     guest mount: {virtiofs.linux_mount_command(item.tag)}")
        return 0

    if vm_is_running(store, vm.id):
        raise SystemExit("error: VM is running; stop it before editing shared directories")
    if hibernate.load_manifest(store.vm_dir(vm.id)) is not None:
        raise SystemExit("error: restore or discard the saved hibernation state first")

    if action == "add":
        resolved = Path(args.path).expanduser().resolve()
        if not resolved.is_dir():
            raise SystemExit(f"error: directory not found: {args.path}")
        tag = args.tag or virtiofs.default_tag(resolved, (s.tag for s in vm.shares))
        new_share = SharedDirConfig(
            id=virtiofs.next_share_id(vm.shares),
            path=str(resolved),
            tag=tag,
            read_only=bool(args.read_only),
            enabled=True,
        )
        vm.shares.append(new_share)
        store.save(vm)
        mode = "ro" if new_share.read_only else "rw"
        print(f"added share {new_share.tag!r} ({mode}) -> {new_share.path}")
        print(f"  guest mount: {virtiofs.linux_mount_command(new_share.tag)}")
        return 0

    share = _find_share(vm, args.target)
    if share is None:
        raise SystemExit(f"error: no shared directory matches {args.target!r}")

    if action == "remove":
        vm.shares = [s for s in vm.shares if s.id != share.id]
        store.save(vm)
        print(f"removed share {share.tag!r} from {vm.name}")
    elif action == "enable":
        share.enabled = True
        store.save(vm)
        print(f"enabled share {share.tag!r} on {vm.name}")
    elif action == "disable":
        share.enabled = False
        store.save(vm)
        print(f"disabled share {share.tag!r} on {vm.name}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = sys.argv[1:] if argv is None else argv
    if not args:
        # No subcommand: launch the GUI.
        try:
            from runciter.app import RunciterApp
        except ImportError as exc:
            print(
                f"error: GUI requires PyGObject and GTK 4 ({exc}); "
                "use a CLI subcommand (runciter --help) or install PyGObject",
                file=sys.stderr,
            )
            return 1

        return int(RunciterApp().run([sys.argv[0]]))
    parsed = parser.parse_args(args)
    if parsed.command is None:
        parser.print_help()
        return 0
    try:
        return int(parsed.func(parsed) or 0)
    except ValidationError as exc:
        print(f"error: invalid VM configuration: {exc}", file=sys.stderr)
        return 2
    except (storage.StorageError, RuntimeError, OSError, ValueError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
