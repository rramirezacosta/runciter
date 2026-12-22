"""Host USB device discovery from sysfs, for QEMU `usb-host` passthrough."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

DEFAULT_SYSFS = Path("/sys/bus/usb/devices")
HUB_CLASS = "09"


@dataclass(frozen=True, slots=True)
class HostUsbDevice:
    vendor_id: str
    product_id: str
    label: str = ""
    bus: str = ""
    address: str = ""

    @property
    def display_name(self) -> str:
        ids = f"{self.vendor_id}:{self.product_id}"
        return f"{self.label} ({ids})" if self.label else ids


def _read(entry: Path, name: str) -> str:
    try:
        return (entry / name).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def parse_usb_device(entry: Path) -> HostUsbDevice | None:
    """Build a device from one sysfs entry, or None for hubs/incomplete entries."""
    vendor = _read(entry, "idVendor").lower()
    product = _read(entry, "idProduct").lower()
    if not vendor or not product:
        return None
    if _read(entry, "bDeviceClass") == HUB_CLASS:
        return None  # root hub / hub: not a pass-through candidate
    return HostUsbDevice(
        vendor_id=vendor,
        product_id=product,
        label=_read(entry, "product") or _read(entry, "manufacturer"),
        bus=_read(entry, "busnum"),
        address=_read(entry, "devnum"),
    )


def list_host_usb_devices(sysfs: Path = DEFAULT_SYSFS) -> list[HostUsbDevice]:
    """Enumerate USB devices currently attached to the host, deduplicated."""
    try:
        entries = sorted(sysfs.iterdir())
    except OSError:
        return []
    seen: set[tuple[str, str, str, str]] = set()
    devices: list[HostUsbDevice] = []
    for entry in entries:
        if not entry.is_dir():
            continue
        device = parse_usb_device(entry)
        if device is None:
            continue
        key = (device.vendor_id, device.product_id, device.bus, device.address)
        if key in seen:
            continue
        seen.add(key)
        devices.append(device)
    devices.sort(key=lambda device: (device.label.lower(), device.vendor_id, device.product_id))
    return devices
