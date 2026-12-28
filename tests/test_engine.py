"""Engine integration tests against a real QEMU (TCG, no KVM needed)."""

import asyncio
import os
import shutil
import socket
import subprocess
import sys
import threading
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import pytest

from runciter.core import hibernate, presets, storage
from runciter.core.events import VmState
from runciter.core.instance import VmError
from runciter.core.manager import VmManager
from runciter.core.store import Store

pytestmark = pytest.mark.skipif(
    shutil.which("qemu-system-x86_64") is None or shutil.which("qemu-img") is None,
    reason="QEMU not installed",
)


async def wait_for(condition: Callable[[], bool], timeout: float = 20.0) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if condition():
            return True
        await asyncio.sleep(0.05)
    return condition()


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def make_vm(store: Store, name: str = "Engine Test"):
    vm = presets.build_vm(name, preset_id="generic")
    vm.system.firmware = "bios"  # no firmware files needed in CI
    vm.power.shutdown_timeout_s = 1
    vm.nics[0].hostfwd[0].host_port = free_port()
    store.create(vm)
    return vm


async def prepare(store: Store):
    vm = make_vm(store)
    await storage.create_disk(store.resolve_path(vm, vm.disks[0].path), 1)
    return vm


def run_in_thread(coro: Coroutine[Any, Any, Any]) -> Any:
    """Run a coroutine on its own event loop in a thread (simulates app exit)."""
    result: dict[str, Any] = {}

    def runner() -> None:
        result["value"] = asyncio.run(coro)

    thread = threading.Thread(target=runner)
    thread.start()
    thread.join(timeout=60)
    return result.get("value")


def hold_pidfile_lock(pid_path: Path) -> subprocess.Popen[bytes]:
    """Spawn a child process holding QEMU's exclusive lock on `pid_path`.

    POSIX locks are per-process, so the lock cannot be taken from the test
    process itself. The caller must terminate the returned process.
    """
    pid_path.parent.mkdir(parents=True, exist_ok=True)
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import fcntl, os, sys, time\n"
            "fd = os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT, 0o644)\n"
            "fcntl.lockf(fd, fcntl.LOCK_EX)\n"
            "print('locked', flush=True)\n"
            "time.sleep(60)\n",
            str(pid_path),
        ],
        stdout=subprocess.PIPE,
    )
    assert holder.stdout is not None
    assert holder.stdout.readline().strip() == b"locked"
    return holder


@pytest.fixture
def store(isolated_env: Path) -> Store:
    store = Store()
    store.ensure_dirs()
    return store


@pytest.mark.asyncio
async def test_pause_resume(store: Store) -> None:
    vm = await prepare(store)
    manager = VmManager(store)
    instance = manager.instance(vm.id)
    await instance.start(display="none", accel="tcg")
    try:
        assert instance.state == VmState.RUNNING
        await instance.pause()
        assert await wait_for(lambda: instance.state == VmState.PAUSED)
        await instance.resume()
        assert await wait_for(lambda: instance.state == VmState.RUNNING)
    finally:
        await instance.stop()
    assert instance.state == VmState.STOPPED


@pytest.mark.asyncio
async def test_guest_shutdown_is_not_an_error(store: Store) -> None:
    vm = await prepare(store)
    manager = VmManager(store)
    instance = manager.instance(vm.id)
    await instance.start(display="none", accel="tcg")
    assert instance.qmp is not None
    await instance.qmp.execute("quit")
    assert await wait_for(lambda: instance.state == VmState.STOPPED)
    assert "guest" in instance.state_detail


@pytest.mark.asyncio
async def test_crash_is_an_error(store: Store) -> None:
    vm = await prepare(store)
    manager = VmManager(store)
    instance = manager.instance(vm.id)
    await instance.start(display="none", accel="tcg")
    assert instance.process is not None
    instance.process.kill()
    assert await wait_for(lambda: instance.state == VmState.ERROR)
    await instance.stop(force=True)
    assert instance.state == VmState.STOPPED


@pytest.mark.asyncio
async def test_reattach_after_app_exit(store: Store) -> None:
    vm = await prepare(store)

    async def start_and_abandon() -> int:
        manager = VmManager(store)
        instance = manager.instance(vm.id)
        await instance.start(display="none", accel="tcg")
        assert instance.runtime is not None
        # Simulate the app going away: drop the QMP connection but leave QEMU
        # running (a real crash closes the socket with the process).
        if instance.qmp is not None:
            await instance.qmp.disconnect()
            await asyncio.sleep(0.15)
        return instance.runtime.pid

    pid = run_in_thread(start_and_abandon())
    assert pid

    manager = VmManager(store)
    instance = manager.instance(vm.id)
    assert await instance.attach() is True
    assert instance.state == VmState.RUNNING
    await instance.stop(force=True)
    assert instance.state == VmState.STOPPED


@pytest.mark.asyncio
async def test_reattach_without_state_json(store: Store) -> None:
    """Re-attach falls back to qemu.pid + qmp.sock if state.json was cleared."""
    vm = await prepare(store)

    async def start_and_abandon() -> int:
        manager = VmManager(store)
        instance = manager.instance(vm.id)
        await instance.start(display="none", accel="tcg")
        assert instance.runtime is not None
        if instance.qmp is not None:
            await instance.qmp.disconnect()
            await asyncio.sleep(0.15)
        return instance.runtime.pid

    pid = run_in_thread(start_and_abandon())
    assert pid
    store.clear_state(vm.id)

    manager = VmManager(store)
    instance = manager.instance(vm.id)
    attached = await instance.attach()
    try:
        if not attached or instance.qmp is None:
            wait_info = "running"
            try:
                wpid, wstatus = os.waitpid(pid, os.WNOHANG)
                if wpid == pid:
                    wait_info = f"exited={os.waitstatus_to_exitcode(wstatus)}"
            except ChildProcessError:
                wait_info = "not-child"
            qemu_log = (store.vm_dir(vm.id) / "logs" / "qemu.log").read_text(
                encoding="utf-8", errors="replace"
            )
            raise AssertionError(
                f"reattach failed: attached={attached}, qmp={instance.qmp}, "
                f"pid={pid} ({wait_info}), log={qemu_log!r}"
            )
        assert instance.state == VmState.RUNNING
    finally:
        await instance.stop(force=True)
    assert instance.state == VmState.STOPPED


@pytest.mark.asyncio
async def test_reattach_when_qmp_unavailable(store: Store) -> None:
    """A live QEMU process is still recognized as RUNNING if QMP cannot connect."""
    vm = await prepare(store)

    async def start_and_abandon() -> int:
        manager = VmManager(store)
        instance = manager.instance(vm.id)
        await instance.start(display="none", accel="tcg")
        assert instance.runtime is not None
        if instance.qmp is not None:
            await instance.qmp.disconnect()
        return instance.runtime.pid

    pid = run_in_thread(start_and_abandon())
    assert pid
    (store.runtime_dir(vm.id) / "qmp.sock").unlink()

    manager = VmManager(store)
    instance = manager.instance(vm.id)
    assert await instance.attach() is True
    assert instance.state == VmState.RUNNING
    assert instance.qmp is None
    await instance.stop(force=True)
    assert instance.state == VmState.STOPPED


def test_pid_owns_pidfile_requires_positive_evidence(store: Store) -> None:
    from runciter.core.instance import _pid_owns_pidfile

    vm = make_vm(store)
    pid_path = store.runtime_dir(vm.id) / "qemu.pid"
    pid_path.parent.mkdir(parents=True, exist_ok=True)
    pid_path.write_text("1\n", encoding="utf-8")
    # Our own process has not opened the pidfile...
    assert not _pid_owns_pidfile(os.getpid(), pid_path)
    # ...an unreadable /proc entry is no match either...
    assert not _pid_owns_pidfile(99999999, pid_path)
    # ...but the process holding QEMU's lock is positively identified.
    holder = hold_pidfile_lock(pid_path)
    try:
        assert _pid_owns_pidfile(holder.pid, pid_path)
    finally:
        holder.terminate()
        holder.wait(timeout=10)


def test_vm_is_running_detects_locked_pidfile(store: Store) -> None:
    from runciter.core.instance import vm_is_running

    vm = make_vm(store)
    assert vm_is_running(store, vm.id) is False
    holder = hold_pidfile_lock(store.runtime_dir(vm.id) / "qemu.pid")
    try:
        # The lock marks the VM as running even when /proc/<pid> is invisible.
        assert vm_is_running(store, vm.id) is True
    finally:
        holder.terminate()
        holder.wait(timeout=10)
    assert vm_is_running(store, vm.id) is False


@pytest.mark.asyncio
async def test_external_pid_reuse_is_not_signalled(store: Store) -> None:
    vm = make_vm(store)
    instance = VmManager(store).instance(vm.id)
    # A live PID that is not this VM's QEMU must never be adopted as ours.
    instance._external_pid = os.getpid()
    assert instance._owned_external_pid() is None


@pytest.mark.asyncio
async def test_finalize_keeps_handles_while_qemu_alive(store: Store) -> None:
    vm = make_vm(store)
    instance = VmManager(store).instance(vm.id)

    class AliveProcess:
        pid = os.getpid()
        returncode = None

    instance.process = AliveProcess()  # type: ignore[assignment]
    assert await instance._finalize() is False
    # The handle survives so a later stop() can still reach the process.
    assert instance.process is not None


@pytest.mark.asyncio
async def test_reattach_across_pid_namespace(store: Store) -> None:
    """When PID isn't visible (e.g. Flatpak PID namespace), re-attach via QMP."""
    vm = await prepare(store)

    async def start_and_abandon() -> int:
        manager = VmManager(store)
        instance = manager.instance(vm.id)
        await instance.start(display="none", accel="tcg")
        assert instance.runtime is not None
        if instance.qmp is not None:
            await instance.qmp.disconnect()
        return instance.runtime.pid

    pid = run_in_thread(start_and_abandon())
    assert pid
    # Overwrite saved PIDs with a non-existent PID to simulate a different PID namespace.
    saved = store.read_state(vm.id)
    saved["pid"] = 99999999
    store.write_state(vm.id, saved)
    (store.runtime_dir(vm.id) / "qemu.pid").write_text("99999999\n", encoding="utf-8")

    manager = VmManager(store)
    instance = manager.instance(vm.id)
    assert await instance.attach() is True
    assert instance.state == VmState.RUNNING
    assert instance.qmp is not None
    assert instance._external_pid is None
    await instance.stop(force=True)
    assert instance.state == VmState.STOPPED


@pytest.mark.asyncio
async def test_start_encrypted_disk(store: Store) -> None:
    from runciter.core.instance import VmError

    vm = make_vm(store)
    disk = store.resolve_path(vm, vm.disks[0].path)
    key = storage.disk_key_path(store.vm_dir(vm.id), vm.disks[0].id)
    await storage.create_encrypted_disk(disk, 1, key)
    vm.disks[0].encrypted = True
    store.save(vm)

    manager = VmManager(store)
    instance = manager.instance(vm.id)
    await instance.start(display="none", accel="tcg")
    try:
        assert instance.state == VmState.RUNNING
    finally:
        await instance.stop(force=True)

    # A missing key is a clear error before QEMU is even spawned.
    key.unlink()
    with pytest.raises(VmError, match="encryption key missing"):
        await instance.start(display="none", accel="tcg")


@pytest.mark.asyncio
async def test_start_missing_disk_fails(store: Store) -> None:
    from runciter.core.instance import VmError

    vm = make_vm(store)
    manager = VmManager(store)
    instance = manager.instance(vm.id)
    with pytest.raises(VmError):
        await instance.start(display="none", accel="tcg")
    assert instance.state == VmState.ERROR


@pytest.mark.asyncio
async def test_start_reloads_updated_disk_config(store: Store) -> None:
    from runciter.core.models import DiskConfig

    vm = await prepare(store)
    manager = VmManager(store)
    # Cache the instance before editing vm.toml (mirrors app startup reconcile()).
    instance = manager.instance(vm.id)
    assert len(instance.vm.disks) == 1

    # Add a second disk and switch bus, then persist via store.save().
    disk1 = store.vm_dir(vm.id) / "disks" / "disk1.qcow2"
    await storage.create_disk(disk1, 1)
    updated = store.load(vm.id)
    updated.disks[0].bus = "sata"
    updated.disks.append(DiskConfig(id="d1", path="disks/disk1.qcow2", bus="sata", boot_index=0))
    store.save(updated)

    await instance.start(display="none", accel="tcg")
    try:
        assert len(instance.vm.disks) == 2
        assert instance.qmp is not None
        blocks = await instance.qmp.execute("query-block")
        devices = {entry["device"] for entry in blocks["value"]}
        assert {"d0", "d1"}.issubset(devices)
    finally:
        await instance.stop(force=True)


@pytest.mark.asyncio
async def test_start_missing_shared_dir_fails(store: Store, tmp_path: Path) -> None:
    from runciter.core import host
    from runciter.core.instance import VmError
    from runciter.core.models import SharedDirConfig

    if host.find_virtiofsd() is None:
        pytest.skip("virtiofsd not installed")

    vm = await prepare(store)
    vm.shares.append(SharedDirConfig(id="s0", path=str(tmp_path / "does-not-exist"), tag="missing"))
    store.save(vm)

    manager = VmManager(store)
    instance = manager.instance(vm.id)
    with pytest.raises(VmError, match="shared directory missing"):
        await instance.start(display="none", accel="tcg")
    assert instance.state == VmState.ERROR


@pytest.mark.asyncio
async def test_virtiofsd_fallback_and_cleanup(
    store: Store, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """virtiofsd retries with --sandbox=none if namespace fails, and cleans up on finalize."""
    import sys

    from runciter.core.models import SharedDirConfig

    fake_bin = tmp_path / "fake-virtiofsd"
    fake_bin.write_text(
        f"#!{sys.executable}\n"
        "import os, signal, socket, sys, time\n"
        "args = sys.argv[1:]\n"
        "sandbox = args[args.index('--sandbox') + 1]\n"
        "sock_path = args[args.index('--socket-path') + 1]\n"
        "if sandbox == 'namespace':\n"
        "    sys.stderr.write('userns unavailable\\n')\n"
        "    sys.exit(1)\n"
        "srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\n"
        "srv.bind(sock_path)\n"
        "srv.listen(1)\n"
        "signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))\n"
        "while True:\n"
        "    time.sleep(0.2)\n",
        encoding="utf-8",
    )
    fake_bin.chmod(0o755)
    monkeypatch.setenv("RUNCITER_VIRTIOFSD", str(fake_bin))
    monkeypatch.delenv("FLATPAK_ID", raising=False)

    shared = tmp_path / "host-share"
    shared.mkdir()
    vm = await prepare(store)
    share = SharedDirConfig(id="s0", path=str(shared), tag="hostshare", read_only=True)
    vm.shares.append(share)
    store.save(vm)

    manager = VmManager(store)
    instance = manager.instance(vm.id)
    runtime_dir = store.runtime_dir(vm.id)
    runtime_dir.mkdir(parents=True, exist_ok=True)
    sockets = await instance._start_virtiofsd([share], runtime_dir, store.vm_dir(vm.id))
    assert len(sockets) == 1
    assert sockets[0] == ("s0", "hostshare", runtime_dir / "vfs-s0.sock")
    assert (runtime_dir / "vfs-s0.sock").exists()
    assert (runtime_dir / "vfs-s0.pid").exists()
    assert len(instance._virtiofsd_processes) == 1

    await instance._finalize()
    assert not instance._virtiofsd_processes
    assert not (runtime_dir / "vfs-s0.sock").exists()
    assert not (runtime_dir / "vfs-s0.pid").exists()


@pytest.mark.asyncio
async def test_start_reattaches_when_pidfile_locked(store: Store) -> None:
    """start() re-attaches instead of spawning a duplicate QEMU when qemu.pid is locked."""
    vm = await prepare(store)

    async def start_and_abandon() -> int:
        manager = VmManager(store)
        instance = manager.instance(vm.id)
        await instance.start(display="none", accel="tcg")
        assert instance.runtime is not None
        if instance.qmp is not None:
            await instance.qmp.disconnect()
            await asyncio.sleep(0.15)
        return instance.runtime.pid

    pid = run_in_thread(start_and_abandon())
    assert pid

    manager = VmManager(store)
    instance = manager.instance(vm.id)
    await instance.start(display="none", accel="tcg")
    try:
        assert instance.state == VmState.RUNNING
        assert instance.qmp is not None
        assert (store.runtime_dir(vm.id) / "qmp.sock").exists()
    finally:
        await instance.stop(force=True)
    assert instance.state == VmState.STOPPED


@pytest.mark.asyncio
async def test_start_locked_pidfile_unreachable_preserves_state(store: Store) -> None:
    """When qemu.pid is locked in another namespace and QMP is gone, fail cleanly and keep state."""
    import os

    from runciter.core.instance import VmError

    vm = await prepare(store)

    async def start_and_abandon() -> int:
        manager = VmManager(store)
        instance = manager.instance(vm.id)
        await instance.start(display="none", accel="tcg")
        assert instance.runtime is not None
        if instance.qmp is not None:
            await instance.qmp.disconnect()
        return instance.runtime.pid

    pid = run_in_thread(start_and_abandon())
    assert pid
    try:
        runtime_dir = store.runtime_dir(vm.id)
        saved = store.read_state(vm.id)
        saved["pid"] = 99999999
        store.write_state(vm.id, saved)
        (runtime_dir / "qemu.pid").write_text("99999999\n", encoding="utf-8")
        (runtime_dir / "qmp.sock").unlink()

        manager = VmManager(store)
        instance = manager.instance(vm.id)
        assert await instance.attach() is False
        assert store.read_state(vm.id).get("pid") == 99999999

        with pytest.raises(VmError, match="already running"):
            await instance.start(display="none", accel="tcg")
        assert store.read_state(vm.id).get("pid") == 99999999
    finally:
        os.kill(pid, 9)


@pytest.mark.asyncio
async def test_reconcile_attaches_concurrently(store: Store, monkeypatch) -> None:
    vm1 = presets.build_vm("One", preset_id="generic")
    vm2 = presets.build_vm("Two", preset_id="generic")
    store.create(vm1)
    store.create(vm2)
    manager = VmManager(store)

    active = 0
    peak = 0

    class FakeInstance:
        def __init__(self, attached: bool) -> None:
            self.attached = attached

        async def attach(self) -> bool:
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.05)
            active -= 1
            return self.attached

    fakes = iter([FakeInstance(True), FakeInstance(False)])
    monkeypatch.setattr(manager, "instance", lambda _vm_id: next(fakes))
    attached = await manager.reconcile()
    assert attached == [vm1.id]
    assert peak == 2  # both attaches were in flight at the same time


@pytest.mark.asyncio
async def test_usb_hotplug_commands(store: Store) -> None:
    from runciter.core.events import EventBus
    from runciter.core.instance import VmInstance
    from runciter.core.models import UsbDeviceConfig

    class FakeQmp:
        connected = True

        def __init__(self) -> None:
            self.calls: list[tuple[str, object]] = []

        async def execute(self, command, arguments=None, *, timeout=30.0):
            self.calls.append((command, arguments))
            return {}

    vm = presets.build_vm("USB Hotplug", preset_id="generic")
    instance = VmInstance(vm, store, EventBus())
    qmp = FakeQmp()
    instance.qmp = qmp  # type: ignore[assignment]

    device = UsbDeviceConfig(id="usb0", vendor_id="046d", product_id="c52b", bus="1", address="5")
    await instance.usb_attach(device)
    await instance.usb_detach(device)

    assert qmp.calls[0] == (
        "device_add",
        {
            "driver": "usb-host",
            "id": "usb-usb0",
            "vendorid": 0x046D,
            "productid": 0xC52B,
            "hostbus": 1,
            "hostaddr": 5,
        },
    )
    assert qmp.calls[1] == ("device_del", {"id": "usb-usb0"})


@pytest.mark.asyncio
async def test_balloon_command(store: Store) -> None:
    from runciter.core.events import EventBus
    from runciter.core.instance import VmInstance

    class FakeQmp:
        connected = True

        def __init__(self) -> None:
            self.calls: list[tuple[str, object]] = []

        async def execute(self, command, arguments=None, *, timeout=30.0):
            self.calls.append((command, arguments))
            return {}

    vm = presets.build_vm("Balloon", preset_id="generic")
    instance = VmInstance(vm, store, EventBus())
    qmp = FakeQmp()
    instance.qmp = qmp  # type: ignore[assignment]

    await instance.set_balloon(2048)
    assert qmp.calls == [("balloon", {"value": 2048 * 1024 * 1024})]


@pytest.mark.asyncio
async def test_guest_agent_channel_and_helpers(store: Store) -> None:
    vm = await prepare(store)
    manager = VmManager(store)
    instance = manager.instance(vm.id)
    await instance.start(display="none", accel="tcg")
    try:
        # QEMU creates the qga socket even when no agent runs in the guest.
        assert (store.runtime_dir(vm.id) / "qga.sock").exists()
        # No agent in the bare test guest: helpers degrade gracefully.
        assert await instance.guest_ping() is False
        assert await instance.guest_ip() is None
        assert await instance.guest_osinfo() is None
        assert await instance.trim_disks() is False
    finally:
        await instance.stop(force=True)


@pytest.mark.asyncio
async def test_guest_os_detection_refines_generic_hint(store: Store) -> None:
    from runciter.core.events import EventBus, OsDetected
    from runciter.core.instance import VmInstance

    class FakeQga:
        async def execute(self, command, arguments=None, *, timeout=3.0):
            if command == "guest-get-osinfo":
                return {
                    "id": "fedora",
                    "pretty-name": "Fedora Linux 42 (Workstation Edition)",
                    "version-id": "42",
                }
            return {}

    events = EventBus()
    seen: list[object] = []
    events.subscribe(seen.append)

    vm = presets.build_vm("Mystery Guest", preset_id="generic")
    instance = VmInstance(vm, store, events)
    instance.qga = FakeQga()  # type: ignore[assignment]
    instance.state = VmState.RUNNING

    assert await instance.detect_guest_os(attempts=1, delay=0) == "fedora"
    assert seen == [OsDetected(vm.id, "fedora", "42")]

    # A specific hint (ISO detection or a manual pick) is never overridden.
    vm.os_hint = "ubuntu"
    instance.qga = FakeQga()  # type: ignore[assignment]
    assert await instance.detect_guest_os(attempts=1, delay=0) is None
    assert len(seen) == 1


@pytest.mark.asyncio
async def test_shutdown_prefers_guest_agent_then_acpi(store: Store) -> None:
    from runciter.core.events import EventBus
    from runciter.core.instance import VmInstance
    from runciter.core.qga import QgaError

    class FakeQga:
        def __init__(self, agent_ok: bool) -> None:
            self.agent_ok = agent_ok
            self.calls: list[str] = []

        async def execute(self, command, arguments=None, *, timeout=3.0):
            self.calls.append(command)
            if command == "guest-shutdown" and not self.agent_ok:
                raise QgaError("guest agent is not connected")
            return {}

    class FakeQmp:
        connected = True

        def __init__(self) -> None:
            self.calls: list[str] = []

        async def execute(self, command, arguments=None, *, timeout=30.0):
            self.calls.append(command)
            return {}

    vm = presets.build_vm("Shutdown Order", preset_id="generic")
    instance = VmInstance(vm, store, EventBus())

    qmp = FakeQmp()
    qga_ok = FakeQga(agent_ok=True)
    instance.qmp = qmp  # type: ignore[assignment]
    instance.qga = qga_ok  # type: ignore[assignment]
    await instance._request_shutdown(qmp)  # type: ignore[arg-type]
    assert qga_ok.calls == ["guest-shutdown"]
    assert qmp.calls == []

    qmp2 = FakeQmp()
    qga_missing = FakeQga(agent_ok=False)
    instance.qmp = qmp2  # type: ignore[assignment]
    instance.qga = qga_missing  # type: ignore[assignment]
    await instance._request_shutdown(qmp2)  # type: ignore[arg-type]
    assert qga_missing.calls == ["guest-shutdown"]
    assert qmp2.calls == ["system_powerdown"]


# -- hibernate to disk -------------------------------------------------------

RAM_ADDR = 0x100000
RAM_SIZE = 0x100000


async def ram_window(instance: Any, path: Path) -> bytes:
    """Dump a RAM window while the VM is paused (deterministic contents)."""
    assert instance.qmp is not None
    path.unlink(missing_ok=True)
    await instance.qmp.execute(
        "human-monitor-command",
        {"command-line": f'pmemsave 0x{RAM_ADDR:x} 0x{RAM_SIZE:x} "{path}"'},
        timeout=60,
    )
    for _ in range(200):
        if path.exists() and path.stat().st_size == RAM_SIZE:
            return path.read_bytes()
        await asyncio.sleep(0.05)
    raise AssertionError("pmemsave produced no data")


async def start_small(store: Store) -> tuple[Any, Any]:
    vm = await prepare(store)
    vm.memory.mb = 256
    store.save(vm)
    manager = VmManager(store)
    instance = manager.instance(vm.id)
    await instance.start(display="none", accel="tcg")
    return vm, instance


@pytest.mark.asyncio
async def test_hibernate_roundtrip(store: Store, tmp_path: Path) -> None:
    vm, instance = await start_small(store)
    before_path = tmp_path / "before.bin"
    after_path = tmp_path / "after.bin"
    try:
        await instance.pause()
        assert await wait_for(lambda: instance.state == VmState.PAUSED)
        before = await ram_window(instance, before_path)

        manifest = await instance.hibernate()
        assert instance.state == VmState.HIBERNATED
        assert instance.process is None
        assert manifest.state_size > 0
        assert hibernate.load_manifest(store.vm_dir(vm.id)) is not None
        assert not (store.runtime_dir(vm.id) / "state.json").exists()

        await instance.restore()
        assert instance.state == VmState.PAUSED  # it was paused when saved
        after = await ram_window(instance, after_path)
        assert after == before
        assert hibernate.load_manifest(store.vm_dir(vm.id)) is None
    finally:
        await instance.stop(force=True)
    assert instance.state == VmState.STOPPED


@pytest.mark.asyncio
async def test_start_refused_while_hibernated(store: Store) -> None:
    _vm, instance = await start_small(store)
    try:
        await instance.hibernate()
        with pytest.raises(VmError, match="hibernation state"):
            await instance.start(display="none", accel="tcg")
        await instance.discard_hibernate()
        assert instance.state == VmState.STOPPED
        # After discarding, the VM boots normally again.
        await instance.start(display="none", accel="tcg")
        assert instance.state == VmState.RUNNING
    finally:
        await instance.stop(force=True)


@pytest.mark.asyncio
async def test_restore_refuses_qemu_version_mismatch(store: Store) -> None:
    vm, instance = await start_small(store)
    try:
        await instance.hibernate()
        vm_dir = store.vm_dir(vm.id)
        manifest = hibernate.load_manifest(vm_dir)
        assert manifest is not None
        manifest.qemu_version = "0.0.1"
        hibernate.write_manifest(vm_dir, manifest)

        with pytest.raises(VmError, match="QEMU"):
            await instance.restore()
        assert instance.state == VmState.HIBERNATED
        assert hibernate.load_manifest(vm_dir) is not None
        await instance.discard_hibernate()
    finally:
        await instance.stop(force=True)


@pytest.mark.asyncio
async def test_restore_refuses_changed_disk(store: Store) -> None:
    vm, instance = await start_small(store)
    try:
        await instance.hibernate()
        disk = store.resolve_path(vm, vm.disks[0].path)
        os.utime(disk, ns=(1, 1))
        with pytest.raises(VmError, match="disk changed"):
            await instance.restore()
        assert hibernate.load_manifest(store.vm_dir(vm.id)) is not None
        await instance.discard_hibernate()
    finally:
        await instance.stop(force=True)


@pytest.mark.asyncio
async def test_hibernate_blocked_with_gl(store: Store) -> None:
    _vm, instance = await start_small(store)
    instance.gl = True
    try:
        with pytest.raises(VmError, match="virgl"):
            await instance.hibernate()
        assert instance.state == VmState.RUNNING
    finally:
        await instance.stop(force=True)


@pytest.mark.asyncio
async def test_hibernated_vm_is_visible_after_restart(store: Store) -> None:
    vm, instance = await start_small(store)
    await instance.hibernate()

    manager = VmManager(store)
    fresh = manager.instance(vm.id)
    assert await fresh.attach() is False
    assert fresh.state == VmState.HIBERNATED
    await fresh.discard_hibernate()
    assert fresh.state == VmState.STOPPED


# -- lifecycle hardening ------------------------------------------------------


@pytest.mark.asyncio
async def test_detach_leaves_qemu_running(store: Store) -> None:
    from runciter.core.instance import running_vm_pid

    vm = await prepare(store)
    instance = VmManager(store).instance(vm.id)
    await instance.start(display="none", accel="tcg")
    try:
        assert instance.process is not None
        pid = instance.process.pid
        await instance.detach()
        assert instance.qmp is None
        assert instance._monitor_task is None
        # QEMU is untouched and still findable by a later session.
        assert running_vm_pid(store, vm.id) == pid

        fresh = VmManager(store).instance(vm.id)
        assert await fresh.attach() is True
        await fresh.stop(force=True)
        assert fresh.state == VmState.STOPPED
    finally:
        if instance.qmp is not None:
            await instance.qmp.disconnect()


@pytest.mark.asyncio
async def test_stop_does_not_signal_a_reused_pid(store: Store) -> None:
    vm = make_vm(store)
    instance = VmManager(store).instance(vm.id)
    holder = hold_pidfile_lock(store.runtime_dir(vm.id) / "qemu.pid")
    unrelated = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        # The recorded PID now belongs to an unrelated process.
        instance._external_pid = unrelated.pid
        await instance.stop(force=True)
        assert unrelated.poll() is None  # it was not signalled
        # The VM is still running elsewhere: do not claim it stopped.
        assert instance.state == VmState.ERROR
    finally:
        unrelated.terminate()
        unrelated.wait(timeout=10)
        holder.terminate()
        holder.wait(timeout=10)
    # Once the real owner is gone, cleanup can converge.
    assert await instance._finalize() is True
    assert instance._external_pid is None


@pytest.mark.asyncio
async def test_start_with_virtual_tpm(store: Store) -> None:
    if shutil.which("swtpm") is None:
        pytest.skip("swtpm not installed")
    vm = await prepare(store)
    vm.system.tpm = True
    store.save(vm)
    instance = VmManager(store).instance(vm.id)
    await instance.start(display="none", accel="tcg")
    try:
        assert instance.state == VmState.RUNNING
        assert (store.runtime_dir(vm.id) / "swtpm.sock").exists()
        assert instance._swtpm_process is not None
    finally:
        await instance.stop(force=True)
    assert instance._swtpm_process is None


@pytest.mark.asyncio
async def test_hibernate_does_not_commit_without_qemu_exit(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    vm = await prepare(store)
    instance = VmManager(store).instance(vm.id)
    await instance.start(display="none", accel="tcg")

    async def never_exits(process: object, timeout: float) -> bool:
        return False

    try:
        monkeypatch.setattr(instance, "_wait_exit", never_exits)
        with pytest.raises(VmError, match="did not exit"):
            await instance.hibernate()
        # A state file that QEMU may still be writing must not be committed.
        assert hibernate.load_manifest(store.vm_dir(vm.id)) is None
    finally:
        monkeypatch.undo()
        await instance.stop(force=True)


def test_rotate_log_keeps_the_tail(tmp_path: Path) -> None:
    from runciter.core.instance import LOG_KEEP_BYTES, _rotate_log

    log = tmp_path / "qemu.log"
    log.write_bytes(b"a" * LOG_KEEP_BYTES + b"tail")
    _rotate_log(log)
    assert log.stat().st_size == LOG_KEEP_BYTES
    assert log.read_bytes().endswith(b"tail")

    small = tmp_path / "small.log"
    small.write_bytes(b"tiny")
    _rotate_log(small)
    assert small.read_bytes() == b"tiny"


def test_tail_reads_the_end(tmp_path: Path) -> None:
    from runciter.core.instance import _tail

    path = tmp_path / "log"
    path.write_bytes(b"x" * 100 + b"end")
    assert _tail(path, 10) == "xxxxxxxend"
    assert _tail(tmp_path / "missing") == ""


@pytest.mark.asyncio
async def test_guest_helpers_are_safe_when_stopped(store: Store) -> None:
    vm = make_vm(store)
    instance = VmManager(store).instance(vm.id)
    assert instance.runtime_info() == {}
    assert await instance.guest_ping() is False
    assert await instance.trim_disks() is False
    # A specific stored OS hint is never second-guessed by the guest agent.
    instance.vm.os_hint = "windows"
    assert await instance.detect_guest_os(attempts=1, delay=0) is None


@pytest.mark.asyncio
async def test_start_with_unattend_media_arms_boot_key(store: Store) -> None:
    from runciter.core.models import MediaConfig

    vm = await prepare(store)
    iso = store.vm_dir(vm.id) / "unattend.iso"
    iso.write_bytes(b"\x00" * 4096)
    vm.media.append(MediaConfig(id="unattend", type="cdrom", path=str(iso), attached=True))
    store.save(vm)

    instance = VmManager(store).instance(vm.id)
    await instance.start(display="none", accel="tcg")
    try:
        assert instance.state == VmState.RUNNING
        assert instance._boot_key_task is not None
        assert instance.runtime_info()["pid"] == instance.process.pid
    finally:
        await instance.stop(force=True)
    assert instance._boot_key_task is None


@pytest.mark.asyncio
async def test_windows11_preset_launches_with_secure_boot_and_tpm(store: Store) -> None:
    """Smoke-test the Windows 11 device model: UEFI Secure Boot, vTPM, NVMe disk.

    A real Windows install still needs a manual run with the installer ISO;
    this proves the launch stack QEMU has to accept for it.
    """
    from runciter.core import host, secureboot

    firmware = host.find_firmware("x86_64", secure_boot=True)
    if firmware is None or firmware.vars_template is None:
        pytest.skip("Secure Boot UEFI firmware not installed")
    if shutil.which("swtpm") is None:
        pytest.skip("swtpm not installed")

    vm = presets.build_vm("Win11 Smoke", preset_id="windows11")
    vm.nics[0].hostfwd[0].host_port = free_port()
    store.create(vm)
    await storage.create_disk(store.resolve_path(vm, vm.disks[0].path), 1)

    instance = VmManager(store).instance(vm.id)
    await instance.start(display="none", accel="tcg")
    try:
        assert instance.state == VmState.RUNNING
        assert (store.runtime_dir(vm.id) / "swtpm.sock").exists()
        assert instance._swtpm_process is not None
    finally:
        await instance.stop(force=True)
    nvram = store.vm_dir(vm.id) / "nvram.fd"
    assert nvram.is_file()
    assert secureboot.has_enrolled_keys(nvram)
