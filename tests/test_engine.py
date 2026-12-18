"""Engine integration tests against a real QEMU (TCG, no KVM needed)."""

import asyncio
import shutil
import socket
import threading
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import pytest

from runciter.core import presets, storage
from runciter.core.events import VmState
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
async def test_start_missing_disk_fails(store: Store) -> None:
    from runciter.core.instance import VmError

    vm = make_vm(store)
    manager = VmManager(store)
    instance = manager.instance(vm.id)
    with pytest.raises(VmError):
        await instance.start(display="none", accel="tcg")
    assert instance.state == VmState.ERROR
