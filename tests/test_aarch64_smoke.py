"""Native aarch64 smoke test.

Runs only on an aarch64 host with UEFI firmware and QEMU installed; on
x86_64 (and in the default CI) it is skipped. An aarch64 machine or the
aarch64 Flatpak build is the intended environment for this check.
"""

from __future__ import annotations

import platform
import shutil
from pathlib import Path

import pytest

from runciter.core import host, presets, storage
from runciter.core.events import VmState
from runciter.core.manager import VmManager
from runciter.core.store import Store

pytestmark = pytest.mark.skipif(
    platform.machine().lower() not in ("aarch64", "arm64"),
    reason="needs a native aarch64 host",
)


@pytest.fixture
def store(isolated_env: Path) -> Store:
    store = Store()
    store.ensure_dirs()
    return store


@pytest.mark.asyncio
async def test_native_aarch64_vm_launches(store: Store) -> None:
    """Boot a native aarch64 guest with UEFI firmware and stop it again."""
    if shutil.which("qemu-img") is None:
        pytest.skip("qemu-img not installed")
    if host.find_qemu_binary("aarch64") is None:
        pytest.skip("qemu-system-aarch64 not installed")
    if host.find_firmware("aarch64") is None:
        pytest.skip("aarch64 UEFI firmware not installed")

    vm = presets.build_vm("Arm Native", preset_id="linux", arch="aarch64")
    store.create(vm)
    await storage.create_disk(store.resolve_path(vm, vm.disks[0].path), 1)

    instance = VmManager(store).instance(vm.id)
    await instance.start(display="none")
    try:
        assert instance.state == VmState.RUNNING
        assert instance.accel in ("kvm", "tcg")
    finally:
        await instance.stop(force=True)
    assert instance.state == VmState.STOPPED
