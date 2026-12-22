from pathlib import Path

from runciter.core import usb


def make_entry(root: Path, name: str, **fields: str) -> Path:
    entry = root / name
    entry.mkdir(parents=True)
    for key, value in fields.items():
        (entry / key).write_text(value + "\n", encoding="utf-8")
    return entry


def test_parse_and_list_host_usb_devices(tmp_path: Path) -> None:
    make_entry(
        tmp_path,
        "1-1",
        idVendor="046d",
        idProduct="c52b",
        product="Unifying Receiver",
        manufacturer="Logitech",
        busnum="1",
        devnum="5",
        bDeviceClass="00",
    )
    # Hubs (including root hubs) are not pass-through candidates.
    make_entry(
        tmp_path,
        "2-1",
        idVendor="1d6b",
        idProduct="0002",
        product="xHCI Host Controller",
        busnum="2",
        devnum="1",
        bDeviceClass="09",
    )
    # Entries without ids are ignored.
    make_entry(tmp_path, "3-1", product="No ids")

    devices = usb.list_host_usb_devices(tmp_path)
    assert len(devices) == 1
    device = devices[0]
    assert (device.vendor_id, device.product_id) == ("046d", "c52b")
    assert device.label == "Unifying Receiver"
    assert (device.bus, device.address) == ("1", "5")
    assert device.display_name == "Unifying Receiver (046d:c52b)"


def test_list_host_usb_devices_missing_sysfs(tmp_path: Path) -> None:
    assert usb.list_host_usb_devices(tmp_path / "missing") == []
