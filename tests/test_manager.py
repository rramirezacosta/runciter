"""Unit tests for VmManager registry, reconciliation, and async UI facade."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

from runciter.core import presets
from runciter.core.events import VmState
from runciter.core.manager import VmManager
from runciter.core.models import UsbDeviceConfig
from runciter.core.store import Paths, Store


def _make_store(tmp_path: Path) -> Store:
    paths = Paths(
        config_dir=tmp_path / "config",
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        runtime_dir=tmp_path / "run",
    )
    store = Store(paths)
    store.ensure_dirs()
    return store


async def test_registry_and_forget_vm(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    vm = presets.build_vm("Alpha", preset_id="linux")
    store.create(vm)
    manager = VmManager(store)

    inst1 = manager.instance(vm.id)
    assert manager.instance(vm.id) is inst1
    assert manager.instances() == [inst1]
    assert manager.running_ids() == []

    await manager.forget_vm(vm.id)
    assert manager.instances() == []
    inst2 = manager.instance(vm.id)
    assert inst2 is not inst1


async def test_reconcile_runs_concurrently_and_isolates_errors(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    vm_a = presets.build_vm("Alpha", preset_id="linux")
    vm_b = presets.build_vm("Beta", preset_id="linux")
    vm_c = presets.build_vm("Gamma", preset_id="linux")
    for vm in (vm_a, vm_b, vm_c):
        store.create(vm)

    manager = VmManager(store)
    inst_a = manager.instance(vm_a.id)
    inst_b = manager.instance(vm_b.id)
    inst_c = manager.instance(vm_c.id)
    inst_a.attach = AsyncMock(return_value=True)
    inst_b.attach = AsyncMock(side_effect=RuntimeError("corrupt state"))
    inst_c.attach = AsyncMock(return_value=False)

    attached = await manager.reconcile()
    assert attached == [vm_a.id]


async def test_facade_delegates_pause_balloon_usb_and_guest_info(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    vm = presets.build_vm("Facade", preset_id="linux")
    store.create(vm)
    manager = VmManager(store)
    inst = manager.instance(vm.id)

    inst.pause = AsyncMock()
    inst.resume = AsyncMock()
    inst.set_balloon = AsyncMock()
    inst.usb_attach = AsyncMock()
    inst.usb_detach = AsyncMock()
    inst.guest_ping = AsyncMock(return_value=True)
    inst.guest_ip = AsyncMock(return_value="10.0.2.15")
    inst.trim_disks = AsyncMock(return_value=True)

    inst.state = VmState.RUNNING
    await manager.toggle_pause(vm.id)
    inst.pause.assert_awaited_once()

    inst.state = VmState.PAUSED
    await manager.toggle_pause(vm.id)
    inst.resume.assert_awaited_once()

    await manager.set_balloon(vm.id, 1024)
    inst.set_balloon.assert_awaited_once_with(1024)

    dev = UsbDeviceConfig(id="usb0", vendor_id="046d", product_id="c52b", label="Mouse")
    await manager.usb_attach(vm.id, dev)
    inst.usb_attach.assert_awaited_once_with(dev)
    await manager.usb_detach(vm.id, dev)
    inst.usb_detach.assert_awaited_once_with(dev)

    assert await manager.guest_info(vm.id) == (True, "10.0.2.15")
    assert await manager.trim_disks(vm.id) is True

    inst.guest_ping = AsyncMock(return_value=False)
    assert await manager.guest_info(vm.id) == (False, None)


async def test_shutdown_all_stops_running_and_stopping_vms(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    vm_run = presets.build_vm("Running", preset_id="linux")
    vm_stopping = presets.build_vm("Stopping", preset_id="linux")
    vm_stopped = presets.build_vm("Stopped", preset_id="linux")
    for vm in (vm_run, vm_stopping, vm_stopped):
        store.create(vm)

    manager = VmManager(store)
    inst_run = manager.instance(vm_run.id)
    inst_stopping = manager.instance(vm_stopping.id)
    inst_stopped = manager.instance(vm_stopped.id)

    inst_run.state = VmState.RUNNING
    inst_stopping.state = VmState.STOPPING
    inst_stopped.state = VmState.STOPPED

    inst_run.stop = AsyncMock()
    inst_stopping.stop = AsyncMock(side_effect=RuntimeError("already stopping"))
    inst_stopped.stop = AsyncMock()

    await manager.shutdown_all()
    inst_run.stop.assert_awaited_once()
    inst_stopping.stop.assert_awaited_once()
    inst_stopped.stop.assert_not_awaited()
