"""VM process lifecycle: spawn QEMU, speak QMP, run the state machine."""

from __future__ import annotations

import asyncio
import contextlib
import errno
import fcntl
import logging
import os
import shutil
import struct
import time
from dataclasses import dataclass
from pathlib import Path

from runciter.core import hibernate as hib
from runciter.core import (
    host,
    network,
    os_detect,
    qemu_args,
    secureboot,
    storage,
    unattend,
    virtio,
    virtiofs,
)
from runciter.core.display import PrivateBus
from runciter.core.events import (
    ErrorEvent,
    EventBus,
    LogLine,
    OsDetected,
    StateChanged,
    StatsTick,
    VmState,
)
from runciter.core.models import SharedDirConfig, UsbDeviceConfig, VmConfig
from runciter.core.qga import QgaClient, QgaError
from runciter.core.qmp import QmpClient, QmpError
from runciter.core.stats import ProcessSample, ProcessSampler
from runciter.core.store import Store, atomic_write_bytes, fsync_dir

log = logging.getLogger(__name__)

LOG_KEEP_BYTES = 1024 * 1024
WAIT_STEP = 0.1
POLL_INITIAL = 0.015
POLL_BACKOFF = 1.5


def _next_poll_delay(current: float, maximum: float = WAIT_STEP) -> float:
    return min(maximum, current * POLL_BACKOFF)


class VmError(RuntimeError):
    """A VM operation failed (bad state, missing firmware, QEMU error)."""


@dataclass(slots=True)
class RuntimeInfo:
    pid: int
    started_at: float
    bus_address: str | None
    display: str
    gl: bool
    qmp_path: Path
    log_path: Path


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _read_pidfile(path: Path) -> int:
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return 0


def running_vm_pid(store: Store, vm_id: str) -> int | None:
    """PID of this VM's live QEMU, if one is running and verifiably ours.

    Both the recorded runtime PID and the QEMU pidfile are considered, and each
    candidate must still belong to this VM (PID reuse guard).
    """
    runtime_dir = store.runtime_dir(vm_id)
    pid_path = runtime_dir / "qemu.pid"
    candidates = (store.read_state(vm_id).get("pid"), _read_pidfile(pid_path))
    for raw in candidates:
        try:
            pid = int(raw or 0)
        except (TypeError, ValueError):
            continue
        if pid > 0 and _pid_alive(pid) and _pid_owns_pidfile(pid, pid_path):
            return pid
    return None


def vm_is_running(store: Store, vm_id: str) -> bool:
    """True when this VM's QEMU is running, from this or another session.

    The pidfile lock also detects QEMU across Flatpak PID namespaces, where
    ``/proc/<pid>`` is not visible.
    """
    if running_vm_pid(store, vm_id) is not None:
        return True
    return _pidfile_is_locked(store.runtime_dir(vm_id) / "qemu.pid")


def _pidfile_is_locked(path: Path) -> bool:
    """Return True if another process holds a POSIX lock on `path`.

    QEMU acquires an exclusive `lockf(F_TLOCK)` lock on its pidfile; testing
    that lock with `F_GETLK` is non-mutating (cannot contend with concurrent
    probes) and works across Flatpak PID namespaces where `os.kill(pid, 0)`
    cannot see the process.
    """
    if not path.is_file():
        return False
    try:
        fd = os.open(path, os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return False
    try:
        try:
            flock = struct.pack("@hhqqi", fcntl.F_WRLCK, os.SEEK_SET, 0, 0, 0)
            result = fcntl.fcntl(fd, fcntl.F_GETLK, flock)
            lock_type = struct.unpack("@hhqqi", result)[0]
            return lock_type != fcntl.F_UNLCK
        except (OSError, struct.error):
            try:
                fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            except OSError as exc:
                return exc.errno in (errno.EAGAIN, errno.EACCES)
            return False
    finally:
        os.close(fd)


def _pid_matches_daemon(pid: int, expected_comm: str, runtime_dir: Path) -> bool:
    """Verify `pid` is the expected helper daemon belonging to this VM's `runtime_dir`."""
    try:
        comm = Path(f"/proc/{pid}/comm").read_text(encoding="utf-8").strip()
        if comm != expected_comm:
            return False
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", "replace")
    except OSError:
        return False
    return str(runtime_dir) in cmdline


async def _terminate_process(process: asyncio.subprocess.Process, timeout: float = 5.0) -> None:
    """Safely terminate a child process, escalating to SIGKILL if needed."""
    if process.returncode is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        process.terminate()
    try:
        await asyncio.wait_for(process.wait(), timeout=timeout)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        await process.wait()


def _pid_owns_pidfile(pid: int, pid_path: Path) -> bool:
    """True when `pid` holds this VM's pidfile open (QEMU locks it for its lifetime).

    This is positive proof that `pid` is the VM's QEMU and not an unrelated
    process that merely reused the PID or mentions the VM in its arguments.
    An unreadable `/proc/<pid>/fd` is never treated as a match: losing track of
    a VM is better than signalling an unrelated process.
    """
    try:
        entries = list((Path("/proc") / str(pid) / "fd").iterdir())
        target = pid_path.resolve()
    except OSError:
        return False
    for entry in entries:
        try:
            if Path(os.readlink(entry)) == target:
                return True
        except OSError:
            continue
    return False


def _read_proc_env(pid: int, key: str) -> str | None:
    """Read an environment variable from `/proc/<pid>/environ`, if accessible."""
    prefix = f"{key}=".encode()
    try:
        raw = Path(f"/proc/{pid}/environ").read_bytes()
    except OSError:
        return None
    for entry in raw.split(b"\x00"):
        if entry.startswith(prefix):
            return entry[len(prefix) :].decode("utf-8", "replace") or None
    return None


def _tail(path: Path, max_bytes: int = 4096) -> str:
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - max_bytes))
            return handle.read().decode("utf-8", "replace")
    except OSError:
        return ""


class VmInstance:
    """One VM: owns the QEMU process, its QMP connection and display bus."""

    def __init__(self, vm: VmConfig, store: Store, events: EventBus) -> None:
        self.vm = vm
        self.store = store
        self.events = events
        self.state = VmState.STOPPED
        self.state_detail = ""
        self.process: asyncio.subprocess.Process | None = None
        self.qmp: QmpClient | None = None
        self.qga: QgaClient | None = None
        self.bus: PrivateBus | None = None
        self.bus_address: str | None = None
        self.gl = False
        self.display_mode = "dbus"
        self.runtime: RuntimeInfo | None = None
        self.last_stats: StatsTick | None = None
        self._external_pid: int | None = None
        self._monitor_task: asyncio.Task[None] | None = None
        self._boot_key_task: asyncio.Task[None] | None = None
        self._sampler: ProcessSampler | None = None
        self._stop_requested = False
        self._hibernating = False
        self._guest_shutdown_seen = False
        self._cleanup_lock = asyncio.Lock()
        self._lifecycle_lock = asyncio.Lock()
        self._suppress_runstate_events = False
        self.accel = "kvm"
        self._firmware_code: Path | None = None
        self._swtpm_process: asyncio.subprocess.Process | None = None
        self._virtiofsd_processes: list[asyncio.subprocess.Process] = []

    # -- state -----------------------------------------------------------

    @property
    def is_running(self) -> bool:
        return self.state in (VmState.STARTING, VmState.RUNNING, VmState.PAUSED)

    def _set_state(self, state: VmState, detail: str = "") -> None:
        if state == self.state and detail == self.state_detail:
            return
        self.state = state
        self.state_detail = detail
        log.info("VM %s: %s%s", self.vm.name, state.value, f" ({detail})" if detail else "")
        self.events.publish(StateChanged(self.vm.id, state, detail))

    # -- lifecycle ---------------------------------------------------------

    async def start(
        self,
        *,
        display: str = "dbus",
        accel: str | None = None,
        gl: bool | None = None,
        serial: str = "socket",
        extra_args: tuple[str, ...] = (),
    ) -> None:
        async with self._lifecycle_lock:
            await self._start_public(
                display=display, accel=accel, gl=gl, serial=serial, extra_args=extra_args
            )

    async def _start_public(
        self,
        *,
        display: str,
        accel: str | None,
        gl: bool | None,
        serial: str,
        extra_args: tuple[str, ...],
    ) -> None:
        if self.is_running or self.state == VmState.STOPPING:
            raise VmError(f"VM is {self.state.value}; cannot start")
        pid_path = self.store.runtime_dir(self.vm.id) / "qemu.pid"
        if _pidfile_is_locked(pid_path):
            if await self._attach_locked():
                log.info("VM %s is already running; re-attached", self.vm.name)
                return
            raise VmError(
                f"VM {self.vm.name!r} is already running in another session "
                f"(PID file {pid_path} is locked by an active QEMU process). "
                "Stop the existing QEMU process before starting it again."
            )
        manifest = hib.load_manifest(self.store.vm_dir(self.vm.id))
        if manifest is not None:
            raise VmError(
                f"VM {self.vm.name!r} has a saved hibernation state ({manifest.created}). "
                "Restore it (runciter hibernate restore) or discard it first."
            )
        self._stop_requested = False
        self._hibernating = False
        self._guest_shutdown_seen = False
        self._set_state(VmState.STARTING)
        try:
            await self._start_locked(
                display=display, accel=accel, gl=gl, serial=serial, extra_args=extra_args
            )
        except asyncio.CancelledError:
            if self.process is not None and self.process.returncode is None:
                await _terminate_process(self.process, timeout=2.0)
            self._set_state(VmState.STOPPED, "start cancelled")
            await self._finalize()
            raise
        except BaseException as exc:
            if self.process is not None and self.process.returncode is None:
                await _terminate_process(self.process, timeout=2.0)
            self._set_state(VmState.ERROR, str(exc))
            await self._finalize()
            raise

    async def _start_locked(
        self,
        *,
        display: str,
        accel: str | None,
        gl: bool | None,
        serial: str,
        extra_args: tuple[str, ...],
        incoming: hib.HibernateManifest | None = None,
        force: bool = False,
    ) -> None:
        if self.store.config_path(self.vm.id).is_file():
            self.vm = self.store.load(self.vm.id)
        vm = self.vm
        vm_dir = self.store.vm_dir(vm.id)
        runtime_dir = self.store.runtime_dir(vm.id)
        runtime_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        with contextlib.suppress(OSError):
            os.chmod(runtime_dir, 0o700)
        log_path = vm_dir / "logs" / "qemu.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(_rotate_log, log_path)
        restoring = incoming is not None

        # Firmware (UEFI)
        firmware = None
        nvram_path = vm_dir / "nvram.fd"
        if vm.system.firmware == "uefi":
            firmware = host.find_firmware(vm.system.arch, secure_boot=vm.system.secure_boot)
            if firmware is None:
                raise VmError(
                    "edk2 UEFI firmware not found; install edk2-ovmf (or set RUNCITER_FIRMWARE_DIR)"
                )
            if not restoring and firmware.vars_template is not None and not nvram_path.exists():
                await asyncio.to_thread(shutil.copyfile, firmware.vars_template, nvram_path)
            if (
                not restoring
                and vm.system.secure_boot
                and nvram_path.exists()
                and not await asyncio.to_thread(secureboot.has_enrolled_keys, nvram_path)
            ):
                try:
                    await asyncio.to_thread(secureboot.enroll_microsoft, nvram_path)
                    log.info("enrolled Microsoft Secure Boot keys in %s", nvram_path)
                except (OSError, secureboot.VariableStoreError) as exc:
                    log.warning("could not enroll Secure Boot keys: %s", exc)

        binary = host.find_qemu_binary(vm.system.arch)
        if binary is None:
            raise VmError(
                f"{host.QEMU_BINARIES.get(vm.system.arch, 'qemu')} not found "
                "(install QEMU or set RUNCITER_QEMU_DIR)"
            )

        # Display (fall back to QEMU's native window if dbus or libmks isn't available)
        if display == "dbus":
            supported = await asyncio.to_thread(host.qemu_displays, binary)
            missing_reason = ""
            if supported and "dbus" not in supported:
                missing_reason = "QEMU 'dbus' display is not available (install qemu-ui-dbus)"
            elif not host.libmks_available():
                missing_reason = (
                    "libmks >= 1.0 is not installed (install libmks >= 1.0 or use the Flatpak)"
                )

            if missing_reason:
                if "gtk" in supported:
                    log.warning(
                        "%s; falling back to QEMU's native 'gtk' window",
                        missing_reason,
                    )
                    display = "gtk"
                elif "sdl" in supported:
                    log.warning(
                        "%s; falling back to QEMU's native 'sdl' window",
                        missing_reason,
                    )
                    display = "sdl"
                elif "dbus" not in supported:
                    raise VmError(missing_reason)

        if incoming is not None:
            # Restore must reproduce the device model that was saved.
            gl = incoming.gl
            accel = incoming.accel
        else:
            if display == "none":
                gl = False
            elif gl is None:
                gl = qemu_args.effective_gl(vm, host.gl_available())
            elif gl:
                gl = host.gl_available()
            accel = qemu_args.accel_for(accel, vm.system.arch)
        enabled_shares = [share for share in vm.shares if share.enabled]

        # Launch independent pre-start helpers (D-Bus display, swtpm, virtiofsd)
        # concurrently to reduce VM startup latency.
        bus_task: asyncio.Task[PrivateBus] | None = (
            asyncio.create_task(PrivateBus.start(), name=f"vm-dbus-{vm.id}")
            if display == "dbus"
            else None
        )
        tpm_task: asyncio.Task[Path] | None = (
            asyncio.create_task(self._start_swtpm(runtime_dir, vm_dir), name=f"vm-swtpm-{vm.id}")
            if vm.system.tpm
            else None
        )
        shares_task: asyncio.Task[tuple[tuple[str, str, Path], ...]] | None = (
            asyncio.create_task(
                self._start_virtiofsd(enabled_shares, runtime_dir, vm_dir),
                name=f"vm-virtiofsd-{vm.id}",
            )
            if enabled_shares
            else None
        )
        helper_tasks = [t for t in (bus_task, tpm_task, shares_task) if t is not None]
        if helper_tasks:
            try:
                results = await asyncio.gather(*helper_tasks, return_exceptions=True)
            finally:
                # Record any started bus even if a sibling failed or start was
                # cancelled, so _finalize() always cleans it up.
                if (
                    bus_task is not None
                    and bus_task.done()
                    and not bus_task.cancelled()
                    and bus_task.exception() is None
                ):
                    self.bus = bus_task.result()
                    self.bus_address = self.bus.address
                for task in helper_tasks:
                    if not task.done():
                        task.cancel()
                        with contextlib.suppress(asyncio.CancelledError, Exception):
                            await task
            for result in results:
                if isinstance(result, BaseException):
                    raise result

        tpm_socket = tpm_task.result() if tpm_task is not None else None
        share_sockets: tuple[tuple[str, str, Path], ...] = (
            shares_task.result() if shares_task is not None else ()
        )

        disk_paths = tuple(self.store.resolve_path(vm, disk.path) for disk in vm.disks)
        for path in disk_paths:
            if not path.exists():
                raise VmError(f"disk image missing: {path}")
        for disk in vm.disks:
            if disk.encrypted:
                key_path = storage.disk_key_path(vm_dir, disk.id)
                if not key_path.is_file():
                    raise VmError(f"encryption key missing for disk {disk.id}: {key_path}")
        for nic in vm.nics:
            if nic.mode != "bridge" or not nic.bridge:
                continue
            if host.find_qemu_bridge_helper() is None:
                raise VmError(
                    "bridge networking needs QEMU's qemu-bridge-helper "
                    "(install the qemu-bridge-helper package)"
                )
            if not host.bridge_allowed(nic.bridge):
                raise VmError(
                    f"bridge {nic.bridge!r} is not allowed by qemu-bridge-helper "
                    f"(add 'allow {nic.bridge}' to /etc/qemu/bridge.conf)"
                )
        media_paths = tuple(
            self.store.resolve_path(vm, item.path) if item.attached else Path() for item in vm.media
        )
        for item, path in zip(vm.media, media_paths, strict=True):
            if item.attached and not path.exists():
                raise VmError(f"media file missing: {path}")

        rpaths = qemu_args.RuntimePaths(
            vm_dir=vm_dir,
            runtime_dir=runtime_dir,
            log_path=log_path,
            nvram_path=nvram_path,
            disk_paths=disk_paths,
            media_paths=media_paths,
            tpm_socket=tpm_socket,
            qga_socket=runtime_dir / "qga.sock",
            share_sockets=share_sockets,
        )
        audio_backend = (
            await asyncio.to_thread(host.preferred_audio_backend, binary)
            if vm.audio.enabled and display != "none"
            else "none"
        )
        audio_server = host.pulse_server_address() if audio_backend == "pa" else None
        qemu_data_dir_env = os.environ.get("RUNCITER_QEMU_DATA_DIR")
        hugepages_available = (
            host.hugepages_free_mb() >= vm.memory.mb if vm.memory.hugepages else False
        )
        options = qemu_args.LaunchOptions(
            qemu_binary=binary,
            qemu_data_dir=Path(qemu_data_dir_env) if qemu_data_dir_env else None,
            accel=accel,
            display=display,
            gl=gl,
            gl_render_node=host.gl_render_node() if gl else None,
            audio_backend=audio_backend,
            audio_server=audio_server,
            disk_aio=host.preferred_disk_aio(),
            firmware=firmware,
            hugepages_available=hugepages_available,
            serial=serial,
            incoming="defer" if restoring else None,
            extra_args=extra_args,
        )
        effective_vm, remapped = await asyncio.to_thread(network.resolve_runtime_hostfwds, vm)
        for proto, requested, actual, guest_port in remapped:
            msg = (
                f"host port {requested}/{proto} already in use; "
                f"forwarding 127.0.0.1:{actual} -> guest:{guest_port}"
            )
            log.warning("VM %s: %s", vm.name, msg)
            self.events.publish(LogLine(vm.id, msg))

        argv = qemu_args.build_argv(effective_vm, rpaths, options)
        log.info("starting VM %s: %s", vm.name, " ".join(argv))

        qmp_path = runtime_dir / "qmp.sock"
        with contextlib.suppress(FileNotFoundError):
            qmp_path.unlink()

        env = dict(os.environ)
        if self.bus_address:
            env["DBUS_SESSION_BUS_ADDRESS"] = self.bus_address
        with open(log_path, "ab") as log_handle:
            process = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                # stdio serial: let the guest console reach the CLI terminal.
                stdout=None if serial == "stdio" else log_handle,
                stderr=log_handle,
                env=env,
            )

        qmp = QmpClient(qmp_path)
        try:
            await self._connect_or_fail(qmp, process, log_path)
        except BaseException:
            await qmp.disconnect()
            await _terminate_process(process, timeout=2.0)
            raise

        self.process = process
        self.qmp = qmp
        self.qga = QgaClient(runtime_dir / "qga.sock")
        self.gl = gl
        self.accel = accel
        self._firmware_code = firmware.code if firmware is not None else None
        self.display_mode = display
        self.runtime = RuntimeInfo(
            pid=process.pid,
            started_at=time.time(),
            bus_address=self.bus_address,
            display=display,
            gl=gl,
            qmp_path=runtime_dir / "qmp.sock",
            log_path=log_path,
        )
        qmp.on_event(self._on_qmp_event)
        self._monitor_task = asyncio.create_task(self._monitor(), name=f"vm-monitor-{vm.id}")
        self._sampler = ProcessSampler(process.pid)
        self._sampler.start(self._on_sample)
        active_hostfwd = [
            rule.to_dict()
            for nic in effective_vm.nics
            if nic.mode == "user"
            for rule in nic.hostfwd
        ]
        self.store.write_state(
            vm.id,
            {
                "pid": process.pid,
                "started_at": self.runtime.started_at,
                "bus_address": self.bus_address,
                "display": display,
                "gl": gl,
                "accel": accel,
                "firmware_code": str(firmware.code) if firmware is not None else "",
                "qmp_path": str(runtime_dir / "qmp.sock"),
                "hostfwd": active_hostfwd,
            },
        )
        if incoming is not None:
            version = await self._qemu_version(qmp)
            if incoming.qemu_version and version != incoming.qemu_version and not force:
                raise VmError(
                    f"saved state was written by QEMU {incoming.qemu_version}, "
                    f"this QEMU is {version}; use --force to restore anyway"
                )
            await self._load_incoming(qmp, hib.state_path(vm_dir), incoming)
            if incoming.was_paused:
                self._set_state(VmState.PAUSED, "restored from disk")
            else:
                await qmp.execute("cont", timeout=10)
                self._set_state(VmState.RUNNING, "restored from disk")
            return
        self._set_state(VmState.RUNNING, f"{accel.upper()} · {'GL' if gl else 'CPU scanout'}")
        if unattend.has_unattend_iso(vm):
            self._boot_key_task = asyncio.create_task(
                self._auto_press_cd_boot_key(), name=f"vm-boot-key-{vm.id}"
            )

    @staticmethod
    async def _qemu_version(qmp: QmpClient) -> str:
        reply = await qmp.execute("query-version", timeout=10)
        version = reply.get("qemu")
        if not isinstance(version, dict):
            return ""
        return ".".join(str(version.get(part, 0)) for part in ("major", "minor", "micro"))

    async def _wait_migration(self, *, label: str) -> dict[str, object]:
        """Poll QEMU's outgoing migration until it completes or fails."""
        loop = asyncio.get_running_loop()
        timeout = max(120.0, self.vm.memory.mb * 1024 * 1024 / (20 * 1024 * 1024))
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            qmp = self.qmp
            if qmp is None or not qmp.connected:
                raise VmError("QMP connection lost while hibernating")
            mig = await qmp.execute("query-migrate", timeout=10)
            status = str(mig.get("status") or "")
            if status == "completed":
                return mig
            if status in ("failed", "cancelled"):
                raise VmError(f"hibernation failed: {mig.get('error-desc') or status}")
            ram = mig.get("ram")
            if isinstance(ram, dict):
                total = int(ram.get("total") or 0)
                transferred = int(ram.get("transferred") or 0)
                if total > 0:
                    pct = min(100, transferred * 100 // total)
                    self._set_state(VmState.STOPPING, f"{label}… {pct}%")
            process = self.process
            if process is not None and process.returncode is not None:
                raise VmError("QEMU exited during hibernation")
            await asyncio.sleep(0.2)
        raise VmError("hibernation timed out")

    async def _load_incoming(
        self, qmp: QmpClient, path: Path, manifest: hib.HibernateManifest
    ) -> None:
        """Load a saved migration stream into the freshly started QEMU."""
        uri = hib.migration_uri(path, incoming=True)
        try:
            await qmp.execute("migrate-incoming", {"uri": uri}, timeout=30)
        except QmpError as exc:
            if "not found" not in str(exc).lower() and "unknown" not in str(exc).lower():
                raise
            await qmp.execute("migrate_incoming", {"uri": uri}, timeout=30)
        loop = asyncio.get_running_loop()
        timeout = max(120.0, manifest.state_size / (20 * 1024 * 1024))
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            try:
                mig = await qmp.execute("query-migrate", timeout=10)
            except QmpError as exc:
                process = self.process
                if process is not None and process.returncode is not None:
                    raise VmError("QEMU exited during restore") from exc
                raise VmError(f"restore failed: {exc}") from exc
            status = str(mig.get("status") or "")
            if status in ("failed", "cancelled"):
                raise VmError(f"restore failed: {mig.get('error-desc') or status}")
            if status == "completed":
                run = await qmp.execute("query-status", timeout=10)
                if str(run.get("status") or "") != "inmigrate":
                    return
            ram = mig.get("ram")
            if isinstance(ram, dict):
                total = int(ram.get("total") or 0)
                transferred = int(ram.get("transferred") or 0)
                if total > 0:
                    pct = min(100, transferred * 100 // total)
                    self._set_state(VmState.STARTING, f"restoring… {pct}%")
            process = self.process
            if process is not None and process.returncode is not None:
                raise VmError("QEMU exited during restore")
            await asyncio.sleep(0.2)
        raise VmError("restore timed out")

    async def _auto_press_cd_boot_key(self) -> None:
        """Send gentle spacebar nudges so UEFI Windows ISOs pass 'Press any key to boot'."""
        for delay in (2.0, 1.5, 1.5, 1.5):
            await asyncio.sleep(delay)
            qmp = self.qmp
            if qmp is None or not qmp.connected or self.state != VmState.RUNNING:
                return
            try:
                await qmp.execute(
                    "send-key",
                    {"keys": [{"type": "qcode", "data": "spc"}], "hold-time": 80},
                    timeout=5,
                )
            except QmpError:
                return

    async def _stop_stale_swtpm(self, pid_path: Path) -> None:
        """Stop a leftover swtpm process recorded in `pid_path`, if verifiably ours."""
        try:
            pid = int(pid_path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return
        if pid > 0 and _pid_alive(pid) and _pid_matches_daemon(pid, "swtpm", pid_path.parent):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, 15)
            if not await self._wait_pid_exit(pid, 2.0):
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.kill(pid, 9)
                await self._wait_pid_exit(pid, 2.0)
        with contextlib.suppress(FileNotFoundError):
            pid_path.unlink()

    async def _start_swtpm(self, runtime_dir: Path, vm_dir: Path) -> Path:
        """Start swtpm for this VM and wait for its control socket."""
        binary = os.environ.get("RUNCITER_SWTPM", "swtpm")
        state_dir = vm_dir / "tpm"
        state_dir.mkdir(parents=True, exist_ok=True)
        socket_path = runtime_dir / "swtpm.sock"
        pid_path = runtime_dir / "swtpm.pid"
        await self._stop_stale_swtpm(pid_path)
        with contextlib.suppress(FileNotFoundError):
            socket_path.unlink()
        log_path = vm_dir / "logs" / "swtpm.log"
        try:
            process = await asyncio.create_subprocess_exec(
                binary,
                "socket",
                "--tpm2",
                "--tpmstate",
                f"dir={state_dir}",
                "--ctrl",
                f"type=unixio,path={socket_path},terminate",
                "--pid",
                f"file={pid_path}",
                "--log",
                f"file={log_path},level=1",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except FileNotFoundError as exc:
            raise VmError("swtpm not found (install swtpm or set RUNCITER_SWTPM)") from exc
        self._swtpm_process = process
        deadline = time.monotonic() + 5.0
        delay = POLL_INITIAL
        while time.monotonic() < deadline:
            if socket_path.exists():
                return socket_path
            if process.returncode is not None:
                raise VmError(f"swtpm exited with code {process.returncode} (see {log_path})")
            await asyncio.sleep(delay)
            delay = _next_poll_delay(delay)
        raise VmError("swtpm did not create its control socket")

    async def _stop_stale_virtiofsd(self, runtime_dir: Path) -> None:
        """Stop any leftover virtiofsd processes recorded in `runtime_dir/vfs-*.pid`."""
        if not runtime_dir.is_dir():
            return
        for pid_path in sorted(runtime_dir.glob("vfs-*.pid")):
            try:
                pid = int(pid_path.read_text(encoding="utf-8").strip())
            except (OSError, ValueError):
                pid = 0
            if pid > 0 and _pid_alive(pid) and _pid_matches_daemon(pid, "virtiofsd", runtime_dir):
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.kill(pid, 15)
                if not await self._wait_pid_exit(pid, 2.0):
                    with contextlib.suppress(ProcessLookupError, PermissionError):
                        os.kill(pid, 9)
                    await self._wait_pid_exit(pid, 2.0)
            with contextlib.suppress(FileNotFoundError):
                pid_path.unlink()
        for sock_path in sorted(runtime_dir.glob("vfs-*.sock")):
            with contextlib.suppress(FileNotFoundError):
                sock_path.unlink()

    async def _spawn_one_virtiofsd(
        self,
        binary: str,
        share: SharedDirConfig,
        shared_dir: Path,
        socket_path: Path,
        pid_path: Path,
        log_path: Path,
        sandbox: str,
    ) -> asyncio.subprocess.Process:
        with contextlib.suppress(FileNotFoundError):
            socket_path.unlink()
        argv = virtiofs.build_daemon_argv(
            binary, share, socket_path, sandbox=sandbox, shared_dir=shared_dir
        )
        with open(log_path, "ab") as log_handle:
            process = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=log_handle,
                stderr=log_handle,
            )
        self._virtiofsd_processes.append(process)
        pid_path.write_text(f"{process.pid}\n", encoding="utf-8")
        deadline = time.monotonic() + 5.0
        delay = POLL_INITIAL
        while time.monotonic() < deadline:
            if process.returncode is not None:
                detail = _tail(log_path, 1024).strip()
                suffix = f":\n{detail}" if detail else f" (see {log_path})"
                raise VmError(
                    f"virtiofsd exited with code {process.returncode} for share {share.tag!r}"
                    f"{suffix}"
                )
            if socket_path.exists():
                # virtiofsd binds its socket before finishing filesystem setup;
                # give it a brief beat to catch immediate startup failures.
                await asyncio.sleep(0.03)
                if process.returncode is not None:
                    detail = _tail(log_path, 1024).strip()
                    suffix = f":\n{detail}" if detail else f" (see {log_path})"
                    raise VmError(
                        f"virtiofsd exited with code {process.returncode} for share {share.tag!r}"
                        f"{suffix}"
                    )
                return process
            await asyncio.sleep(delay)
            delay = _next_poll_delay(delay)
        await _terminate_process(process, timeout=2.0)
        raise VmError(f"virtiofsd did not create its socket for share {share.tag!r}")

    async def _start_virtiofsd(
        self,
        shares: list[SharedDirConfig],
        runtime_dir: Path,
        vm_dir: Path,
    ) -> tuple[tuple[str, str, Path], ...]:
        """Start one virtiofsd daemon per enabled share and wait for its socket."""
        binary = host.find_virtiofsd()
        if binary is None:
            raise VmError("virtiofsd not found (install virtiofsd or set RUNCITER_VIRTIOFSD)")
        resolved_dirs: list[tuple[SharedDirConfig, Path]] = []
        for share in shares:
            resolved = Path(share.path).expanduser()
            if not resolved.is_dir():
                raise VmError(f"shared directory missing: {resolved}")
            resolved_dirs.append((share, resolved))

        await self._stop_stale_virtiofsd(runtime_dir)
        logs_dir = vm_dir / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)

        sandbox = virtiofs.preferred_sandbox()

        async def start_one(
            share: SharedDirConfig, shared_dir: Path
        ) -> tuple[asyncio.subprocess.Process, tuple[str, str, Path]]:
            socket_path = runtime_dir / f"vfs-{share.id}.sock"
            pid_path = runtime_dir / f"vfs-{share.id}.pid"
            log_path = logs_dir / f"virtiofsd-{share.id}.log"
            try:
                process = await self._spawn_one_virtiofsd(
                    binary, share, shared_dir, socket_path, pid_path, log_path, sandbox
                )
            except VmError:
                if sandbox == "namespace":
                    log.warning(
                        "virtiofsd --sandbox=namespace failed for %s; retrying with --sandbox=none",
                        share.tag,
                    )
                    process = await self._spawn_one_virtiofsd(
                        binary, share, shared_dir, socket_path, pid_path, log_path, "none"
                    )
                else:
                    raise
            return process, (share.id, share.tag, socket_path)

        results = await asyncio.gather(
            *(start_one(share, shared_dir) for share, shared_dir in resolved_dirs),
            return_exceptions=True,
        )
        sockets: list[tuple[str, str, Path]] = []
        first_error: BaseException | None = None
        for result in results:
            if isinstance(result, BaseException):
                if first_error is None:
                    first_error = result
            else:
                _process, sock_entry = result
                sockets.append(sock_entry)
        if first_error is not None:
            raise first_error
        return tuple(sockets)

    async def _connect_or_fail(
        self, qmp: QmpClient, process: asyncio.subprocess.Process, log_path: Path
    ) -> None:
        connect = asyncio.create_task(qmp.connect(timeout=20))
        exited = asyncio.create_task(process.wait())
        try:
            done, _pending = await asyncio.wait(
                {connect, exited}, return_when=asyncio.FIRST_COMPLETED
            )
            if connect in done:
                error = connect.exception()
                if error is not None:
                    raise VmError(f"QMP connection failed: {error}")
                if process.returncode is not None:
                    raise VmError(
                        f"QEMU exited (code {process.returncode}):\n{_tail(log_path, 2048)}"
                    )
                return
            raise VmError(f"QEMU exited during startup:\n{_tail(log_path, 2048)}")
        finally:
            for task in (connect, exited):
                if not task.done():
                    task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task

    async def stop(self, *, force: bool = False) -> None:
        async with self._lifecycle_lock:
            if self.state == VmState.HIBERNATED:
                return
            await self._stop_public(force=force)

    async def _stop_public(self, *, force: bool) -> None:
        pid_path = self.store.runtime_dir(self.vm.id) / "qemu.pid"
        if (
            self.state in (VmState.STOPPED, VmState.ERROR)
            and self.process is None
            and self._external_pid is None
            and self.qmp is None
            and not _pidfile_is_locked(pid_path)
        ):
            return
        self._stop_requested = True
        self._set_state(VmState.STOPPING)
        try:
            await self._stop_locked(force=force)
        finally:
            if self._monitor_task is not None:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(asyncio.shield(self._monitor_task), timeout=10)
            if await self._finalize():
                self._set_state(VmState.STOPPED)
            else:
                self._set_state(VmState.ERROR, "QEMU is still running")

    async def _stop_locked(self, *, force: bool) -> None:
        qmp = self.qmp
        process = self.process
        external = self.process is None and (self._external_pid is not None or qmp is not None)

        if external:
            if qmp is not None and qmp.connected:
                if not force:
                    await self._request_shutdown(qmp)
                    exited = (
                        await self._wait_pid_exit(
                            self._external_pid, self.vm.power.shutdown_timeout_s
                        )
                        if self._external_pid is not None
                        else await self._wait_qmp_exit(qmp, self.vm.power.shutdown_timeout_s)
                    )
                    if exited:
                        return
                with contextlib.suppress(QmpError):
                    await qmp.execute("quit", timeout=5)
                exited = (
                    await self._wait_pid_exit(self._external_pid, 3)
                    if self._external_pid is not None
                    else await self._wait_qmp_exit(qmp, 3)
                )
                if exited:
                    return
            if self._external_pid is not None:
                pid = self._owned_external_pid()
                if pid is not None:
                    with contextlib.suppress(ProcessLookupError):
                        os.kill(pid, 15)
                    if await self._wait_pid_exit(pid, 2):
                        return
                    with contextlib.suppress(ProcessLookupError):
                        os.kill(pid, 9)
                    await self._wait_pid_exit(pid, 2)
            return

        if process is None or process.returncode is not None:
            return

        if qmp is not None and qmp.connected and not force:
            await self._request_shutdown(qmp)
            if await self._wait_exit(process, self.vm.power.shutdown_timeout_s):
                return
            self.events.publish(
                LogLine(self.vm.id, "guest did not shut down in time; forcing quit")
            )

        if qmp is not None and qmp.connected:
            with contextlib.suppress(QmpError):
                await qmp.execute("quit", timeout=5)
            if await self._wait_exit(process, 3):
                return

        if process.returncode is None:
            await _terminate_process(process, timeout=2.0)

    async def _wait_exit(self, process: asyncio.subprocess.Process, timeout: float) -> bool:
        if process.returncode is not None:
            return True
        try:
            await asyncio.wait_for(process.wait(), timeout=timeout)
            return True
        except TimeoutError:
            return process.returncode is not None

    async def _await_monitor(self, timeout: float) -> None:
        """Wait for the monitor task to finish (it finalizes the instance)."""
        task = self._monitor_task
        if task is None or task is asyncio.current_task():
            return
        with contextlib.suppress(TimeoutError, asyncio.CancelledError):
            await asyncio.wait_for(asyncio.shield(task), timeout)

    async def _wait_pid_exit(self, pid: int, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        delay = POLL_INITIAL
        while time.monotonic() < deadline:
            if not _pid_alive(pid):
                return True
            await asyncio.sleep(delay)
            delay = _next_poll_delay(delay)
        return not _pid_alive(pid)

    def _owned_external_pid(self) -> int | None:
        """The adopted PID, if it still belongs to this VM's QEMU (PID reuse guard)."""
        pid = self._external_pid
        pid_path = self.store.runtime_dir(self.vm.id) / "qemu.pid"
        if pid is not None and _pid_alive(pid) and _pid_owns_pidfile(pid, pid_path):
            return pid
        return None

    async def _wait_qmp_exit(self, qmp: QmpClient, timeout: float) -> bool:
        pid_path = self.store.runtime_dir(self.vm.id) / "qemu.pid"
        deadline = time.monotonic() + timeout
        delay = POLL_INITIAL
        while time.monotonic() < deadline:
            try:
                await qmp.execute("query-status", timeout=2)
            except QmpError:
                lock_delay = POLL_INITIAL
                while time.monotonic() < deadline and _pidfile_is_locked(pid_path):
                    await asyncio.sleep(lock_delay)
                    lock_delay = _next_poll_delay(lock_delay)
                return not _pidfile_is_locked(pid_path)
            await asyncio.sleep(delay)
            delay = _next_poll_delay(delay)
        return False

    async def pause(self) -> None:
        async with self._lifecycle_lock:
            await self._require_qmp().execute("stop", timeout=10)

    async def resume(self) -> None:
        async with self._lifecycle_lock:
            await self._require_qmp().execute("cont", timeout=10)

    async def reset(self) -> None:
        async with self._lifecycle_lock:
            await self._require_qmp().execute("system_reset", timeout=10)

    # -- hibernate to disk -------------------------------------------------

    def hibernate_status(self) -> hib.HibernateManifest | None:
        """Saved state for this VM, if any (cleans up interrupted saves)."""
        return hib.load_manifest(self.store.vm_dir(self.vm.id))

    async def hibernate(self, *, force: bool = False) -> hib.HibernateManifest:
        """Save RAM + device state to disk and stop QEMU."""
        async with self._lifecycle_lock:
            return await self._hibernate_locked(force=force)

    def _qemu_still_alive(self) -> bool:
        if self.process is not None and self.process.returncode is None:
            return True
        if self._owned_external_pid() is not None:
            return True
        return _pidfile_is_locked(self.store.runtime_dir(self.vm.id) / "qemu.pid")

    async def _hibernate_locked(self, *, force: bool) -> hib.HibernateManifest:
        if self.state not in (VmState.RUNNING, VmState.PAUSED):
            raise VmError(f"VM is {self.state.value}; hibernate needs a running or paused VM")
        qmp = self._require_qmp()
        vm = self.vm
        vm_dir = self.store.vm_dir(vm.id)
        existing = hib.load_manifest(vm_dir)
        if existing is not None and not force:
            raise VmError(
                "a saved hibernation state already exists; restore it or discard it first"
            )
        blockers = hib.migration_blockers(vm, gl=self.gl)
        if blockers:
            raise VmError("cannot hibernate: " + "; ".join(blockers))
        space_problem = hib.free_space_problem(vm_dir, vm.memory.mb)
        if space_problem:
            raise VmError(space_problem)
        if force:
            hib.clear(vm_dir)
        save_lock_fd = hib.acquire_save_lock(vm_dir)
        partial = hib.prepare_state_file(vm_dir)
        was_paused = self.state == VmState.PAUSED
        committed = False
        self._suppress_runstate_events = True
        self._hibernating = True
        try:
            self._set_state(VmState.STOPPING, "hibernating…")
            await qmp.execute("stop", timeout=10)
            version = await self._qemu_version(qmp)
            await qmp.execute("migrate-set-parameters", {"max-bandwidth": 0}, timeout=10)
            await qmp.execute(
                "migrate",
                {"uri": hib.migration_uri(partial, incoming=False)},
                timeout=30,
            )
            await self._wait_migration(label="hibernating")
            self._stop_requested = True
            await qmp.execute("quit", timeout=10)
            # Only commit the saved state once QEMU has really exited: a state
            # file still being written must never get a manifest.
            process = self.process
            if process is not None:
                exited = await self._wait_exit(process, 30)
            elif self._external_pid is not None:
                exited = await self._wait_pid_exit(self._external_pid, 30)
            else:
                exited = await self._wait_qmp_exit(qmp, 30)
            if not exited or _pidfile_is_locked(self.store.runtime_dir(vm.id) / "qemu.pid"):
                raise VmError("QEMU did not exit after hibernation")
            await self._await_monitor(5)
            await self._finalize()
            with contextlib.suppress(OSError):
                with open(partial, "rb") as handle:
                    os.fsync(handle.fileno())
            size = partial.stat().st_size
            manifest = hib.HibernateManifest.create(
                vm,
                qemu_version=version,
                accel=self.accel,
                gl=self.gl,
                display=self.display_mode,
                was_paused=was_paused,
                state_size=size,
                firmware_code=self._firmware_code,
                nvram_path=(
                    vm_dir / "nvram.fd"
                    if vm.system.firmware == "uefi" and (vm_dir / "nvram.fd").exists()
                    else None
                ),
                disk_paths=[self.store.resolve_path(vm, disk.path) for disk in vm.disks],
                media_paths=[
                    self.store.resolve_path(vm, item.path) for item in vm.media if item.attached
                ],
                key_paths=[
                    storage.disk_key_path(vm_dir, disk.id) for disk in vm.disks if disk.encrypted
                ],
            )
            # Atomically move state.bin into place FIRST, then write manifest.json
            # so a crash can never leave a manifest pointing at a missing state file.
            os.replace(partial, hib.state_path(vm_dir))
            fsync_dir(hib.hibernate_dir(vm_dir))
            hib.write_manifest(vm_dir, manifest)
            committed = True
            self._set_state(VmState.HIBERNATED, f"saved {size // (1024 * 1024)} MB")
            return manifest
        except BaseException:
            current = self.qmp
            alive = self._qemu_still_alive()
            if current is not None and current.connected:
                with contextlib.suppress(QmpError):
                    await current.execute("migrate_cancel", timeout=5)
                if alive and not was_paused:
                    with contextlib.suppress(QmpError):
                        await current.execute("cont", timeout=5)
            if not committed:
                hib.clear(vm_dir)
            if alive:
                state = VmState.PAUSED if was_paused else VmState.RUNNING
                self._set_state(state, "hibernation aborted")
            elif self.state not in (VmState.HIBERNATED, VmState.ERROR):
                self._set_state(VmState.STOPPED)
            raise
        finally:
            self._hibernating = False
            self._suppress_runstate_events = False
            hib.release_save_lock(save_lock_fd, vm_dir)

    async def restore(self, *, force: bool = False) -> None:
        """Boot QEMU with the saved state loaded."""
        async with self._lifecycle_lock:
            await self._restore_locked(force=force)

    async def _restore_locked(self, *, force: bool) -> None:
        if self.is_running or self.qmp is not None or self._external_pid is not None:
            raise VmError(f"VM is {self.state.value}; cannot restore")
        if self.store.config_path(self.vm.id).is_file():
            self.vm = self.store.load(self.vm.id)
        vm_dir = self.store.vm_dir(self.vm.id)
        manifest = hib.load_manifest(vm_dir)
        if manifest is None:
            raise VmError("no saved hibernation state")
        problems = hib.check_restorable(self.vm, vm_dir, manifest, force=force)
        if problems:
            raise VmError("cannot restore hibernated VM: " + "; ".join(problems))
        self._stop_requested = False
        self._hibernating = False
        self._guest_shutdown_seen = False
        self._suppress_runstate_events = True
        self._set_state(VmState.STARTING, "restoring…")
        try:
            await self._start_locked(
                display=manifest.display,
                accel=manifest.accel,
                gl=manifest.gl,
                serial="socket",
                extra_args=(),
                incoming=manifest,
                force=force,
            )
        except BaseException as exc:
            self._stop_requested = True
            with contextlib.suppress(Exception):
                await self._stop_locked(force=True)
            await self._await_monitor(5)
            if await self._finalize():
                self._set_state(VmState.HIBERNATED, f"restore failed: {exc}")
            else:
                self._set_state(VmState.ERROR, f"restore failed and QEMU is still running: {exc}")
            raise
        finally:
            self._suppress_runstate_events = False
        hib.clear(vm_dir)

    async def discard_hibernate(self) -> None:
        async with self._lifecycle_lock:
            if self.is_running or self.qmp is not None or self._external_pid is not None:
                raise VmError("VM is running; stop it before discarding the saved state")
            hib.clear(self.store.vm_dir(self.vm.id))
            if self.state == VmState.HIBERNATED:
                self._set_state(VmState.STOPPED, "hibernation state discarded")

    async def insert_cdrom(
        self, iso_path: Path, *, device_id: str = virtio.VIRTIO_DEVICE_ID
    ) -> None:
        """Hot-insert an ISO into a running VM's CD-ROM device via QMP."""
        resolved = Path(iso_path).expanduser().resolve()
        if not resolved.is_file():
            raise VmError(f"ISO file not found: {resolved}")
        qmp = self._require_qmp()
        try:
            await qmp.execute(
                "blockdev-change-medium",
                {
                    "id": device_id,
                    "filename": str(resolved),
                    "format": "raw",
                    "read-only-mode": "read-only",
                },
                timeout=15,
            )
        except QmpError as exc:
            raise VmError(f"could not insert CD-ROM {resolved.name}: {exc}") from exc
        self.events.publish(LogLine(self.vm.id, f"inserted CD-ROM: {resolved.name}"))

    async def eject_cdrom(self, *, device_id: str = virtio.VIRTIO_DEVICE_ID) -> None:
        """Hot-eject the medium from a running VM's CD-ROM device via QMP."""
        qmp = self._require_qmp()
        try:
            await qmp.execute("eject", {"id": device_id, "force": True}, timeout=15)
        except QmpError as exc:
            raise VmError(f"could not eject CD-ROM: {exc}") from exc
        self.events.publish(LogLine(self.vm.id, f"ejected CD-ROM ({device_id})"))

    # -- USB hotplug -------------------------------------------------------

    async def set_balloon(self, mb: int) -> None:
        """Ask the guest's balloon driver to target `mb` megabytes."""
        async with self._lifecycle_lock:
            qmp = self._require_qmp()
            try:
                await qmp.execute("balloon", {"value": mb * 1024 * 1024}, timeout=10)
            except QmpError as exc:
                raise VmError(f"could not set memory balloon: {exc}") from exc
            self.events.publish(LogLine(self.vm.id, f"memory balloon target {mb} MB"))

    async def usb_attach(self, device: UsbDeviceConfig) -> None:
        """Hot-plug a host USB device into the running VM."""
        async with self._lifecycle_lock:
            qmp = self._require_qmp()
            arguments: dict[str, object] = {
                "driver": "usb-host",
                "id": f"usb-{device.id}",
                "vendorid": int(device.vendor_id, 16),
                "productid": int(device.product_id, 16),
            }
            if device.bus and device.address:
                arguments["hostbus"] = int(device.bus)
                arguments["hostaddr"] = int(device.address)
            try:
                await qmp.execute("device_add", arguments, timeout=10)
            except QmpError as exc:
                raise VmError(f"could not attach USB device: {exc}") from exc
            self.events.publish(
                LogLine(self.vm.id, f"attached USB device {device.vendor_id}:{device.product_id}")
            )

    async def usb_detach(self, device: UsbDeviceConfig) -> None:
        """Hot-unplug a previously attached USB device."""
        async with self._lifecycle_lock:
            qmp = self._require_qmp()
            try:
                await qmp.execute("device_del", {"id": f"usb-{device.id}"}, timeout=10)
            except QmpError as exc:
                raise VmError(f"could not detach USB device: {exc}") from exc
            self.events.publish(
                LogLine(self.vm.id, f"detached USB device {device.vendor_id}:{device.product_id}")
            )

    # -- guest agent -------------------------------------------------------
    async def _guest_command(
        self,
        command: str,
        arguments: dict[str, object] | None = None,
        *,
        timeout: float = 3.0,
    ) -> object | None:
        """Run a QEMU Guest Agent command over `qga.sock`; None when absent."""
        qga = self.qga
        if qga is None:
            return None
        try:
            return await qga.execute(command, arguments, timeout=timeout)
        except (QgaError, TimeoutError):
            return None

    async def guest_ping(self) -> bool:
        """True when the QEMU guest agent is running inside the guest."""
        return await self._guest_command("guest-ping", timeout=2.0) is not None

    async def guest_ip(self) -> str | None:
        """First non-loopback IPv4 address reported by the guest agent."""
        reply = await self._guest_command("guest-network-get-interfaces")
        if reply is None:
            return None
        raw = reply.get("value") if isinstance(reply, dict) else reply
        if not isinstance(raw, list):
            return None
        interfaces = [item for item in raw if isinstance(item, dict)]
        return network.guest_ipv4(interfaces)

    async def guest_osinfo(self) -> dict[str, str] | None:
        """OS identity reported by the guest agent (guest-get-osinfo)."""
        reply = await self._guest_command("guest-get-osinfo")
        if reply is None:
            return None
        raw = reply.get("value") if isinstance(reply, dict) and "value" in reply else reply
        if not isinstance(raw, dict):
            return None
        return {
            str(key): str(value)
            for key, value in raw.items()
            if isinstance(value, (str, int, float))
        }

    async def detect_guest_os(self, *, attempts: int = 24, delay: float = 5.0) -> str | None:
        """Refine a generic/linux badge from what the guest agent reports.

        A specific stored os_hint (from the ISO or a manual pick) is never
        overridden. Publishes OsDetected so the UI can persist and refresh.
        """
        current = os_detect.resolve_badge(self.vm.os_hint, self.vm.name)
        if current.id not in ("generic", "linux"):
            return None
        for attempt in range(attempts):
            if attempt:
                await asyncio.sleep(delay)
            if not self.is_running:
                return None
            if not await self.guest_ping():
                continue
            info = await self.guest_osinfo()
            if info is None:
                continue
            badge = os_detect.guest_os_badge(info)
            if badge is None or badge.id == current.id:
                continue
            self.events.publish(OsDetected(self.vm.id, badge.id, os_detect.guest_os_version(info)))
            return badge.id
        return None

    async def trim_disks(self) -> bool:
        """Ask the guest agent to discard unused blocks (fstrim)."""
        return await self._guest_command("guest-fstrim", timeout=120.0) is not None

    async def _request_shutdown(self, qmp: QmpClient) -> None:
        """Prefer a guest-agent poweroff, falling back to the ACPI power button."""
        reply = await self._guest_command("guest-shutdown", {"mode": "powerdown"}, timeout=5.0)
        if reply is not None:
            return
        with contextlib.suppress(QmpError):
            await qmp.execute("system_powerdown", timeout=5)

    def _require_qmp(self) -> QmpClient:
        if self.qmp is None or not self.qmp.connected:
            raise VmError("VM is not running")
        return self.qmp

    # -- monitoring ----------------------------------------------------------

    async def _monitor(self) -> None:
        process = self.process
        if process is None:
            return
        code = await process.wait()
        if self._hibernating:
            # _hibernate_locked owns the STOPPING -> HIBERNATED transition.
            await self._finalize()
            return
        if self._stop_requested:
            self._set_state(VmState.STOPPED, f"QEMU exited with code {code}")
        elif code == 0:
            # The guest powered itself off (or QEMU quit cleanly).
            self._set_state(VmState.STOPPED, "guest shut down")
        else:
            self._set_state(VmState.ERROR, f"QEMU exited unexpectedly (code {code})")
            self.events.publish(
                ErrorEvent(
                    self.vm.id,
                    f"QEMU exited unexpectedly (code {code}).\n"
                    f"{_tail(self.runtime.log_path if self.runtime else Path(), 2048)}",
                    fatal=True,
                )
            )
        await self._finalize()

    async def _monitor_external(self) -> None:
        if self._external_pid is not None:
            while self._owned_external_pid() is not None:
                await asyncio.sleep(1.0)
        elif self.qmp is not None:
            while self.qmp is not None and self.qmp.connected:
                try:
                    await self.qmp.execute("query-status", timeout=5)
                except QmpError:
                    break
                await asyncio.sleep(2.0)
        if not self._hibernating and not self._stop_requested:
            if self._guest_shutdown_seen:
                self._set_state(VmState.STOPPED, "guest shut down")
            else:
                self._set_state(VmState.ERROR, "QEMU exited unexpectedly")
        await self._finalize()

    def _on_qmp_event(self, name: str, data: dict[str, object]) -> None:
        if name == "SHUTDOWN":
            self._guest_shutdown_seen = True
            reason = data.get("reason", "unknown")
            self.events.publish(LogLine(self.vm.id, f"guest shutdown ({reason})"))
        elif name == "STOP":
            if not self._suppress_runstate_events and self.state == VmState.RUNNING:
                self._set_state(VmState.PAUSED)
        elif name == "RESUME":
            if not self._suppress_runstate_events and self.state == VmState.PAUSED:
                self._set_state(VmState.RUNNING)
        elif name == "GUEST_PANICKED":
            self.events.publish(ErrorEvent(self.vm.id, "guest kernel panicked"))
        elif name == "BLOCK_IO_ERROR":
            reason = data.get("reason", "unknown")
            action = data.get("action", "?")
            self.events.publish(
                ErrorEvent(self.vm.id, f"disk I/O error ({reason}, action={action})")
            )
        elif name == "POWERDOWN":
            self.events.publish(LogLine(self.vm.id, "power button pressed"))

    def _on_sample(self, sample: ProcessSample) -> None:
        tick = StatsTick(self.vm.id, sample.cpu_percent, sample.rss_mb)
        self.last_stats = tick
        self.events.publish(tick)

    # -- re-attach -------------------------------------------------------

    async def attach(self) -> bool:
        """Best-effort re-attach to a QEMU left running by a previous session."""
        async with self._lifecycle_lock:
            return await self._attach_locked()

    async def _attach_locked(self) -> bool:
        if self.process is not None and self.process.returncode is None:
            return True
        if self._external_pid is not None and self._owned_external_pid() is not None:
            return True
        runtime_dir = self.store.runtime_dir(self.vm.id)
        saved = self.store.read_state(self.vm.id)
        manifest = hib.load_manifest(self.store.vm_dir(self.vm.id))
        try:
            pid = int(saved.get("pid") or 0)
        except (TypeError, ValueError):
            pid = 0
        pid_local = bool(
            pid and _pid_alive(pid) and _pid_owns_pidfile(pid, runtime_dir / "qemu.pid")
        )
        if not pid_local:
            pidfile_pid = _read_pidfile(runtime_dir / "qemu.pid")
            if (
                pidfile_pid
                and _pid_alive(pidfile_pid)
                and _pid_owns_pidfile(pidfile_pid, runtime_dir / "qemu.pid")
            ):
                pid = pidfile_pid
                pid_local = True

        saved_qmp = str(saved.get("qmp_path") or "").strip()
        qmp_path = Path(saved_qmp) if saved_qmp else (runtime_dir / "qmp.sock")
        if not qmp_path.exists():
            qmp_path = runtime_dir / "qmp.sock"

        # Always try QMP when the socket exists: inside Flatpak each launch gets
        # a new PID namespace so `_pid_alive(pid)` is False even when QEMU is
        # still running on the shared runtime socket.
        qmp: QmpClient | None = None
        status = "running"
        if qmp_path.exists():
            last_error: QmpError | None = None
            # A QMP chardev serves one client at a time. Right after the app
            # exits, the old connection can still occupy that slot, so a fresh
            # connect succeeds but the first command is reset. Retry briefly
            # until QEMU has reaped the stale client.
            for attempt in range(3):
                candidate = QmpClient(qmp_path)
                try:
                    await candidate.connect(timeout=3.0)
                    reply = await candidate.execute("query-status", timeout=5)
                    if isinstance(reply, dict):
                        status = str(reply.get("status", "running"))
                    qmp = candidate
                    break
                except QmpError as exc:
                    last_error = exc
                    await candidate.disconnect()
                    if attempt < 2:
                        await asyncio.sleep(0.2 * (attempt + 1))
            if qmp is None and last_error is not None and pid_local:
                log.warning(
                    "VM %s (pid %d) is running, but QMP re-attach failed: %s",
                    self.vm.name,
                    pid,
                    last_error,
                )

        if not pid_local and qmp is None:
            if _pidfile_is_locked(runtime_dir / "qemu.pid"):
                log.warning(
                    "VM %s appears to be running in another session (qemu.pid is locked), "
                    "but neither its PID nor QMP socket is reachable",
                    self.vm.name,
                )
                return False
            self.store.clear_state(self.vm.id)
            if manifest is not None:
                self._set_state(VmState.HIBERNATED, f"saved {manifest.created}")
            return False

        if manifest is not None:
            log.warning("VM %s is running; discarding stale hibernation state", self.vm.name)
            hib.clear(self.store.vm_dir(self.vm.id))

        self.qmp = qmp
        self.qga = QgaClient(runtime_dir / "qga.sock")
        self._guest_shutdown_seen = False
        self._external_pid = pid if pid_local else None
        self.bus_address = (
            saved.get("bus_address")
            or (_read_proc_env(pid, "DBUS_SESSION_BUS_ADDRESS") if pid_local else None)
            or None
        )
        self.display_mode = str(saved.get("display", "dbus"))
        self.gl = bool(saved.get("gl", False))
        self.accel = str(saved.get("accel") or qemu_args.accel_for(None, self.vm.system.arch))
        firmware_code = str(saved.get("firmware_code") or "").strip()
        self._firmware_code = Path(firmware_code) if firmware_code else None
        self.runtime = RuntimeInfo(
            pid=pid if pid_local else 0,
            started_at=float(saved.get("started_at") or time.time()),
            bus_address=self.bus_address,
            display=self.display_mode,
            gl=self.gl,
            qmp_path=qmp_path,
            log_path=self.store.vm_dir(self.vm.id) / "logs" / "qemu.log",
        )
        if not saved:
            self.store.write_state(
                self.vm.id,
                {
                    "pid": self.runtime.pid,
                    "started_at": self.runtime.started_at,
                    "bus_address": self.bus_address,
                    "display": self.display_mode,
                    "gl": self.gl,
                    "accel": self.accel,
                    "firmware_code": str(self._firmware_code) if self._firmware_code else "",
                    "qmp_path": str(qmp_path),
                },
            )
        if qmp is not None:
            qmp.on_event(self._on_qmp_event)
        self._monitor_task = asyncio.create_task(
            self._monitor_external(), name=f"vm-monitor-{self.vm.id}"
        )
        if pid_local:
            self._sampler = ProcessSampler(pid)
            self._sampler.start(self._on_sample)
        state = VmState.PAUSED if status == "paused" else VmState.RUNNING
        detail = "re-attached" if qmp is not None else "re-attached (no QMP)"
        self._set_state(state, detail)
        return True

    # -- cleanup -----------------------------------------------------------

    async def detach(self) -> None:
        """Drop our QMP connection and monitor without touching a running QEMU.

        For one-shot CLI commands that only need to talk to an already running
        VM for a moment.
        """
        self._stop_requested = True  # QEMU keeps running; this is not an exit
        if self._sampler is not None:
            await self._sampler.stop()
            self._sampler = None
        if self._boot_key_task is not None and self._boot_key_task is not asyncio.current_task():
            self._boot_key_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._boot_key_task
            self._boot_key_task = None
        monitor = self._monitor_task
        if monitor is not None and monitor is not asyncio.current_task():
            monitor.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await monitor
            self._monitor_task = None
        if self.qmp is not None:
            await self.qmp.disconnect()
            self.qmp = None
        self.qga = None

    async def _finalize(self) -> bool:
        """Release per-run helpers; returns True once QEMU is gone.

        While QEMU is still alive (it ignored our signals, or it runs in another
        session) the process/QMP handles are kept so a later stop() can still
        reach it, and the monitor task is left to finish the cleanup when the
        process finally exits.
        """
        async with self._cleanup_lock:
            pid_path = self.store.runtime_dir(self.vm.id) / "qemu.pid"
            # QEMU locks its pidfile for its whole lifetime, which also covers
            # processes we cannot see across PID namespaces.
            still_alive = (
                self.process is not None and self.process.returncode is None
            ) or _pidfile_is_locked(pid_path)
            if not still_alive:
                if self._swtpm_process is not None:
                    with contextlib.suppress(Exception):
                        await _terminate_process(self._swtpm_process, timeout=5.0)
                    self._swtpm_process = None
                with contextlib.suppress(Exception):
                    await self._stop_stale_swtpm(self.store.runtime_dir(self.vm.id) / "swtpm.pid")
                for vfs_proc in list(self._virtiofsd_processes):
                    with contextlib.suppress(Exception):
                        await _terminate_process(vfs_proc, timeout=5.0)
                self._virtiofsd_processes.clear()
                with contextlib.suppress(Exception):
                    await self._stop_stale_virtiofsd(self.store.runtime_dir(self.vm.id))
            if self._sampler is not None:
                with contextlib.suppress(Exception):
                    await self._sampler.stop()
                self._sampler = None
            if not still_alive:
                if self.qmp is not None:
                    with contextlib.suppress(Exception):
                        await self.qmp.disconnect()
                    self.qmp = None
                self.qga = None
                if self.bus is not None:
                    with contextlib.suppress(Exception):
                        await self.bus.stop()
                    self.bus = None
            current = asyncio.current_task()
            if self._boot_key_task is not None and self._boot_key_task is not current:
                self._boot_key_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await self._boot_key_task
                self._boot_key_task = None
            monitor = self._monitor_task
            if monitor is current:
                self._monitor_task = None
            elif monitor is not None and (not still_alive or monitor.done()):
                monitor.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await monitor
                self._monitor_task = None
            if not still_alive:
                self.process = None
                self._external_pid = None
                self.store.clear_state(self.vm.id)
            return not still_alive

    def runtime_info(self) -> dict[str, object]:
        """Small serializable dict for UI display."""
        if self.runtime is None:
            return {}
        return {
            "pid": self.runtime.pid,
            "bus_address": self.runtime.bus_address,
            "display": self.runtime.display,
            "gl": self.runtime.gl,
            "qmp_path": str(self.runtime.qmp_path),
            "log_path": str(self.runtime.log_path),
        }


def _rotate_log(path: Path) -> None:
    """Keep roughly the last 1 MB of the QEMU log."""
    try:
        size = path.stat().st_size
    except OSError:
        return
    if size <= LOG_KEEP_BYTES:
        return
    with open(path, "rb") as handle:
        handle.seek(size - LOG_KEEP_BYTES)
        tail = handle.read()
    atomic_write_bytes(path, tail, mode=0o600)
