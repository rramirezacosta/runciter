"""Engine facade: VM registry and lifecycle orchestration."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from runciter.core import virtio
from runciter.core.events import EventBus, VmState
from runciter.core.hibernate import HibernateManifest
from runciter.core.instance import VmInstance
from runciter.core.models import UsbDeviceConfig, VmConfig
from runciter.core.store import Store

log = logging.getLogger(__name__)


class VmManager:
    """Coordinates VmInstance objects; lives on the engine's asyncio loop."""

    def __init__(self, store: Store, events: EventBus | None = None) -> None:
        self.store = store
        self.events = events or EventBus()
        self._instances: dict[str, VmInstance] = {}

    # -- registry -------------------------------------------------------

    def list_vms(self) -> list[VmConfig]:
        return self.store.list_vms()

    def get_vm(self, vm_id: str) -> VmConfig:
        return self.store.load(vm_id)

    def instance(self, vm_id: str) -> VmInstance:
        instance = self._instances.get(vm_id)
        if instance is None:
            instance = VmInstance(self.store.load(vm_id), self.store, self.events)
            self._instances[vm_id] = instance
        return instance

    def instances(self) -> list[VmInstance]:
        return list(self._instances.values())

    def running_ids(self) -> list[str]:
        return [vm_id for vm_id, inst in self._instances.items() if inst.is_running]

    def forget(self, vm_id: str) -> None:
        self._instances.pop(vm_id, None)

    # -- reconciliation ---------------------------------------------------

    async def reconcile(self) -> list[str]:
        """Re-attach to VMs still running from a previous session.

        Attaches run concurrently (each one polls its own QMP socket), so a
        machine with several leftover VMs no longer pays their timeouts in
        sequence. Returns the ids that were re-attached; everything else is
        left STOPPED (stale runtime state files are cleared by attach()).
        """
        vms = self.store.list_vms()
        instances = [self.instance(vm.id) for vm in vms]
        results = await asyncio.gather(
            *(instance.attach() for instance in instances), return_exceptions=True
        )
        attached: list[str] = []
        for vm, result in zip(vms, results, strict=True):
            if result is True:
                attached.append(vm.id)
            elif isinstance(result, BaseException):
                log.warning("re-attaching VM %s failed: %r", vm.id, result)
        return attached

    # -- commands ----------------------------------------------------------

    async def start(
        self,
        vm_id: str,
        *,
        display: str = "dbus",
        accel: str | None = None,
        gl: bool | None = None,
        serial: str = "socket",
        extra_args: tuple[str, ...] = (),
    ) -> VmInstance:
        instance = self.instance(vm_id)
        await instance.start(
            display=display, accel=accel, gl=gl, serial=serial, extra_args=extra_args
        )
        return instance

    async def stop(self, vm_id: str, *, force: bool = False) -> None:
        instance = self.instance(vm_id)
        await instance.stop(force=force)

    async def pause(self, vm_id: str) -> None:
        await self.instance(vm_id).pause()

    async def resume(self, vm_id: str) -> None:
        await self.instance(vm_id).resume()

    async def toggle_pause(self, vm_id: str) -> None:
        inst = self.instance(vm_id)
        if inst.state == VmState.PAUSED:
            await inst.resume()
        else:
            await inst.pause()

    async def reset(self, vm_id: str) -> None:
        await self.instance(vm_id).reset()

    async def set_balloon(self, vm_id: str, mb: int) -> None:
        await self.instance(vm_id).set_balloon(mb)

    async def usb_attach(self, vm_id: str, device: UsbDeviceConfig) -> None:
        await self.instance(vm_id).usb_attach(device)

    async def usb_detach(self, vm_id: str, device: UsbDeviceConfig) -> None:
        await self.instance(vm_id).usb_detach(device)

    async def guest_info(self, vm_id: str) -> tuple[bool, str | None]:
        inst = self.instance(vm_id)
        if not await inst.guest_ping():
            return False, None
        return True, await inst.guest_ip()

    async def trim_disks(self, vm_id: str) -> bool:
        return await self.instance(vm_id).trim_disks()

    async def forget_vm(self, vm_id: str) -> None:
        self.forget(vm_id)

    async def hibernate(self, vm_id: str, *, force: bool = False) -> HibernateManifest:
        return await self.instance(vm_id).hibernate(force=force)

    async def restore(self, vm_id: str, *, force: bool = False) -> None:
        await self.instance(vm_id).restore(force=force)

    async def discard_hibernate(self, vm_id: str) -> None:
        await self.instance(vm_id).discard_hibernate()

    async def insert_cdrom(
        self, vm_id: str, iso_path: Path, *, device_id: str = virtio.VIRTIO_DEVICE_ID
    ) -> None:
        await self.instance(vm_id).insert_cdrom(iso_path, device_id=device_id)

    async def eject_cdrom(self, vm_id: str, *, device_id: str = virtio.VIRTIO_DEVICE_ID) -> None:
        await self.instance(vm_id).eject_cdrom(device_id=device_id)

    async def shutdown_all(self) -> None:
        """Gracefully stop every active VM (used on app quit)."""
        active = [
            inst
            for inst in self._instances.values()
            if inst.is_running
            or inst.state == VmState.STOPPING
            or (inst.process is not None and inst.process.returncode is None)
        ]
        if not active:
            return
        results = await asyncio.gather(*(inst.stop() for inst in active), return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                log.warning("stop during shutdown failed: %r", result)
