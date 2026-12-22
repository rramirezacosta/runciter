"""Tests for VirtIO Windows guest driver management and live CD-ROM hot-swap."""

from __future__ import annotations

import http.server
import shutil
import socket
import threading
from pathlib import Path

import pytest

from runciter.cli import main as cli_main
from runciter.core import presets, storage, virtio
from runciter.core.manager import VmManager
from runciter.core.qemu_args import LaunchOptions, RuntimePaths, build_argv
from runciter.core.store import Paths, Store


def _paths(tmp_path: Path) -> Paths:
    return Paths(
        config_dir=tmp_path / "config",
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        runtime_dir=tmp_path / "run",
    )


def _fake_iso_bytes(payload: bytes = b"") -> bytes:
    """A minimal buffer that passes the ISO9660 magic check."""
    head = bytearray(16 * 2048 + 6)
    head[16 * 2048 + 1 : 16 * 2048 + 6] = b"CD001"
    return bytes(head) + payload


def _start_test_server(payload: bytes) -> tuple[http.server.ThreadingHTTPServer, str]:
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}/virtio-win.iso"


def test_find_virtio_iso_env_override_and_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _paths(tmp_path)
    monkeypatch.delenv("RUNCITER_VIRTIO_ISO", raising=False)
    monkeypatch.setattr(virtio, "_SYSTEM_VIRTIO_PATHS", ())
    assert virtio.find_virtio_iso(paths) is None

    cached = virtio.cached_iso_path(paths)
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_bytes(_fake_iso_bytes(b"cached-iso"))
    assert virtio.find_virtio_iso(paths) == cached

    # A corrupted cache entry is ignored instead of being attached to a guest.
    cached.write_bytes(b"cached-iso")
    assert virtio.find_virtio_iso(paths) is None
    cached.write_bytes(_fake_iso_bytes(b"cached-iso"))

    override = tmp_path / "custom-virtio.iso"
    override.write_bytes(b"override-iso")
    monkeypatch.setenv("RUNCITER_VIRTIO_ISO", str(override))
    assert virtio.find_virtio_iso(paths) == override


@pytest.mark.asyncio
async def test_download_virtio_iso_with_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _paths(tmp_path)
    monkeypatch.delenv("RUNCITER_VIRTIO_ISO", raising=False)
    monkeypatch.setattr(virtio, "_SYSTEM_VIRTIO_PATHS", ())

    payload = _fake_iso_bytes(b"VIRTIO-ISO-DATA" * 4096)
    server, url = _start_test_server(payload)
    progress: list[tuple[int, int | None]] = []
    try:
        dest = await virtio.download_virtio_iso(
            paths,
            url=url,
            on_progress=lambda done, total: progress.append((done, total)),
        )
    finally:
        server.shutdown()
        server.server_close()

    assert dest == virtio.cached_iso_path(paths)
    assert dest.read_bytes() == payload
    assert progress[0] == (0, len(payload))
    assert progress[-1] == (len(payload), len(payload))
    assert virtio.find_virtio_iso(paths) == dest


@pytest.mark.asyncio
async def test_download_virtio_iso_cancel_cleans_part_file(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    payload = b"X" * (1024 * 512)
    server, url = _start_test_server(payload)
    cancel = threading.Event()
    cancel.set()
    try:
        with pytest.raises(virtio.VirtioDownloadCancelled):
            await virtio.download_virtio_iso(paths, url=url, cancel_event=cancel)
    finally:
        server.shutdown()
        server.server_close()

    assert not virtio.cached_iso_path(paths).exists()
    assert list(virtio.drivers_dir(paths).glob("*.part")) == []


@pytest.mark.asyncio
async def test_download_virtio_iso_rejects_non_iso(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    server, url = _start_test_server(b"definitely not an iso")
    try:
        with pytest.raises(virtio.VirtioDownloadError, match="not an ISO"):
            await virtio.download_virtio_iso(paths, url=url)
    finally:
        server.shutdown()
        server.server_close()
    assert not virtio.cached_iso_path(paths).exists()
    assert list(virtio.drivers_dir(paths).glob("*.part")) == []


@pytest.mark.asyncio
async def test_download_virtio_iso_verifies_sha256(tmp_path: Path) -> None:
    import hashlib

    paths = _paths(tmp_path)
    payload = _fake_iso_bytes(b"checksum me")
    server, url = _start_test_server(payload)
    try:
        with pytest.raises(virtio.VirtioDownloadError, match="checksum"):
            await virtio.download_virtio_iso(paths, url=url, expected_sha256="0" * 64)
        assert not virtio.cached_iso_path(paths).exists()

        digest = hashlib.sha256(payload).hexdigest()
        dest = await virtio.download_virtio_iso(paths, url=url, expected_sha256=digest)
    finally:
        server.shutdown()
        server.server_close()
    assert dest.read_bytes() == payload


def test_attach_and_detach_virtio_preserves_installer_iso(tmp_path: Path) -> None:
    vm = presets.build_vm("Win11", preset_id="windows11", iso_path="/isos/win11.iso")
    iso = tmp_path / "virtio-win.iso"
    assert not virtio.has_virtio_iso(vm)

    virtio.attach_virtio_iso(vm, iso)
    assert virtio.has_virtio_iso(vm)
    assert len(vm.media) == 2
    assert vm.media[0].path == "/isos/win11.iso"
    assert vm.media[1].id == virtio.VIRTIO_MEDIA_ID
    assert vm.media[1].path == str(iso)

    # Re-attaching updates in place instead of duplicating.
    iso2 = tmp_path / "virtio-win-2.iso"
    virtio.attach_virtio_iso(vm, iso2)
    assert len(vm.media) == 2
    assert vm.media[1].path == str(iso2)

    assert virtio.detach_virtio_iso(vm) is True
    assert not virtio.has_virtio_iso(vm)
    assert len(vm.media) == 1
    assert vm.media[0].path == "/isos/win11.iso"
    assert virtio.detach_virtio_iso(vm) is False


def test_qemu_args_exposes_virtio_cdrom_slot(tmp_path: Path) -> None:
    vm = presets.build_vm("Win11", preset_id="windows11", iso_path="/isos/win11.iso")
    rpaths = RuntimePaths(
        vm_dir=tmp_path,
        runtime_dir=tmp_path / "run",
        log_path=tmp_path / "logs" / "qemu.log",
        nvram_path=tmp_path / "nvram.fd",
        disk_paths=(tmp_path / "disks" / "disk0.qcow2",),
        media_paths=(Path("/isos/win11.iso"),),
    )
    text = " ".join(build_argv(vm, rpaths, LaunchOptions()))
    assert "-device ide-cd,drive=cd0,bus=ide.0,id=cdrom-0" in text
    assert f"-device ide-cd,bus=ide.1,id={virtio.VIRTIO_DEVICE_ID}" in text

    # When virtio-win.iso is already attached, it occupies cdrom-virtio directly.
    virtio.attach_virtio_iso(vm, Path("/drivers/virtio-win.iso"))
    rpaths2 = RuntimePaths(
        vm_dir=tmp_path,
        runtime_dir=tmp_path / "run",
        log_path=tmp_path / "logs" / "qemu.log",
        nvram_path=tmp_path / "nvram.fd",
        disk_paths=(tmp_path / "disks" / "disk0.qcow2",),
        media_paths=(Path("/isos/win11.iso"), Path("/drivers/virtio-win.iso")),
    )
    text2 = " ".join(build_argv(vm, rpaths2, LaunchOptions()))
    assert f"-device ide-cd,drive=cd1,bus=ide.1,id={virtio.VIRTIO_DEVICE_ID}" in text2
    assert text2.count(f"id={virtio.VIRTIO_DEVICE_ID}") == 1


def test_qemu_args_aarch64_uses_scsi_cd(tmp_path: Path) -> None:
    vm = presets.build_vm("ArmWin", preset_id="windows11", arch="aarch64")
    rpaths = RuntimePaths(
        vm_dir=tmp_path,
        runtime_dir=tmp_path / "run",
        log_path=tmp_path / "logs" / "qemu.log",
        nvram_path=tmp_path / "nvram.fd",
        disk_paths=(tmp_path / "disks" / "disk0.qcow2",),
    )
    text = " ".join(build_argv(vm, rpaths, LaunchOptions()))
    assert "-device virtio-scsi-pci,id=scsi-cd" in text
    assert f"-device scsi-cd,bus=scsi-cd.0,id={virtio.VIRTIO_DEVICE_ID}" in text


@pytest.mark.skipif(
    shutil.which("qemu-system-x86_64") is None or shutil.which("qemu-img") is None,
    reason="QEMU not installed",
)
@pytest.mark.asyncio
async def test_live_insert_and_eject_cdrom_qmp(isolated_env: Path) -> None:
    store = Store()
    store.ensure_dirs()
    vm = presets.build_vm("HotSwap", preset_id="generic")
    vm.system.firmware = "bios"
    vm.power.shutdown_timeout_s = 1
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        vm.nics[0].hostfwd[0].host_port = int(sock.getsockname()[1])
    store.create(vm)
    await storage.create_disk(store.resolve_path(vm, vm.disks[0].path), 1)

    dummy_iso = isolated_env / "virtio-win.iso"
    dummy_iso.write_bytes(b"\x00" * 65536)

    manager = VmManager(store)
    inst = manager.instance(vm.id)
    await inst.start(display="none", accel="tcg")
    try:
        await manager.insert_cdrom(vm.id, dummy_iso)
        await manager.eject_cdrom(vm.id)
    finally:
        await inst.stop()


@pytest.mark.skipif(shutil.which("qemu-img") is None, reason="qemu-img not installed")
def test_cli_drivers_attach_detach_and_create(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_iso = isolated_env / "virtio-win.iso"
    fake_iso.write_bytes(b"fake-virtio-iso")
    monkeypatch.setenv("RUNCITER_VIRTIO_ISO", str(fake_iso))

    assert cli_main(["drivers", "status"]) == 0
    assert str(fake_iso) in capsys.readouterr().out

    assert (
        cli_main(
            [
                "create",
                "WinCLI",
                "--preset",
                "windows11",
                "--disk-size",
                "1",
                "--virtio-drivers",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "virtio" in out

    store = Store()
    vm = next(v for v in store.list_vms() if v.name == "WinCLI")
    assert virtio.has_virtio_iso(vm)

    assert cli_main(["drivers", "detach", "WinCLI"]) == 0
    capsys.readouterr()
    vm = store.load(vm.id)
    assert not virtio.has_virtio_iso(vm)

    assert cli_main(["drivers", "attach", "WinCLI"]) == 0
    capsys.readouterr()
    vm = store.load(vm.id)
    assert virtio.has_virtio_iso(vm)
