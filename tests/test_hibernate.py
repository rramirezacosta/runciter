"""Unit tests for hibernate-to-disk manifests and safety checks."""

from __future__ import annotations

import json
import os
from pathlib import Path

from runciter.core import hibernate, presets
from runciter.core.models import VmConfig


def make_vm() -> VmConfig:
    vm = presets.build_vm("Hibernate Test", preset_id="generic")
    vm.system.firmware = "bios"
    return vm


def make_manifest(
    vm: VmConfig, vm_dir: Path, *, state_size: int = 128
) -> hibernate.HibernateManifest:
    vm_dir.mkdir(parents=True, exist_ok=True)
    disk = vm_dir / "disks" / "disk0.qcow2"
    disk.parent.mkdir(parents=True, exist_ok=True)
    disk.write_bytes(b"qcow2")
    nvram = vm_dir / "nvram.fd"
    nvram.write_bytes(b"nvram")
    state = hibernate.prepare_state_file(vm_dir)
    state.write_bytes(b"")
    hibernate.state_path(vm_dir).write_bytes(b"x" * state_size)
    return hibernate.HibernateManifest.create(
        vm,
        qemu_version="11.1.3",
        accel="kvm",
        gl=False,
        display="dbus",
        was_paused=False,
        state_size=state_size,
        firmware_code=None,
        nvram_path=nvram,
        disk_paths=[disk],
        media_paths=[],
        key_paths=[],
    )


def test_vm_fingerprint_tracks_hardware_only() -> None:
    vm = make_vm()
    original = hibernate.vm_fingerprint(vm)
    vm.name = "Renamed"
    vm.notes = "notes"
    vm.modified = "2030-01-01T00:00:00Z"
    vm.power.shutdown_timeout_s = 42
    vm.color_tag = "teal"
    vm.os_version = "42"
    assert hibernate.vm_fingerprint(vm) == original

    vm.memory.mb += 512
    assert hibernate.vm_fingerprint(vm) != original


def test_file_stamp_matches_and_detects_changes(tmp_path: Path) -> None:
    path = tmp_path / "disk.qcow2"
    path.write_bytes(b"data")
    stamp = hibernate.FileStamp.capture(path)
    assert stamp is not None
    assert stamp.matches()

    path.write_bytes(b"data changed")
    assert not stamp.matches()

    # Same content and size, but a different inode: still a mismatch.
    path2 = tmp_path / "disk.qcow2"
    original = path2.read_bytes()
    path2.unlink()
    path2.write_bytes(original)
    assert not stamp.matches()

    assert hibernate.FileStamp.capture(tmp_path / "missing") is None


def test_manifest_roundtrip(tmp_path: Path) -> None:
    vm = make_vm()
    vm_dir = tmp_path / "vm"
    manifest = make_manifest(vm, vm_dir)
    hibernate.write_manifest(vm_dir, manifest)

    loaded = hibernate.load_manifest(vm_dir)
    assert loaded == manifest
    assert loaded is not None
    assert loaded.disks[0].path.endswith("disk0.qcow2")


def test_manifest_is_written_atomically_readable_json(tmp_path: Path) -> None:
    vm_dir = tmp_path / "vm"
    manifest = make_manifest(make_vm(), vm_dir)
    hibernate.write_manifest(vm_dir, manifest)
    data = json.loads(hibernate.manifest_path(vm_dir).read_text(encoding="utf-8"))
    assert data["schema_version"] == hibernate.MANIFEST_SCHEMA_VERSION
    assert data["vm_id"] == manifest.vm_id


def test_load_manifest_drops_truncated_state(tmp_path: Path) -> None:
    vm_dir = tmp_path / "vm"
    manifest = make_manifest(make_vm(), vm_dir, state_size=128)
    hibernate.write_manifest(vm_dir, manifest)
    hibernate.state_path(vm_dir).write_bytes(b"short")

    assert hibernate.load_manifest(vm_dir) is None
    assert not hibernate.hibernate_dir(vm_dir).exists()


def test_load_manifest_cleans_partial_without_manifest(tmp_path: Path) -> None:
    vm_dir = tmp_path / "vm"
    partial = hibernate.prepare_state_file(vm_dir)
    partial.write_bytes(b"half")

    assert hibernate.load_manifest(vm_dir) is None
    assert not partial.exists()


def test_migration_blockers() -> None:
    from runciter.core.models import SharedDirConfig

    vm = make_vm()
    assert hibernate.migration_blockers(vm, gl=False) == []

    vm.shares = [SharedDirConfig(id="s0", path="/tmp", tag="tmp", enabled=True)]
    assert any("virtiofs" in reason for reason in hibernate.migration_blockers(vm, gl=False))

    vm.shares = []
    vm.system.tpm = True
    assert any("TPM" in reason for reason in hibernate.migration_blockers(vm, gl=False))
    vm.system.tpm = False

    assert any("virgl" in reason for reason in hibernate.migration_blockers(vm, gl=True))


def test_free_space_problem(tmp_path: Path, monkeypatch) -> None:
    from types import SimpleNamespace

    monkeypatch.setattr(
        hibernate.shutil,
        "disk_usage",
        lambda _path: SimpleNamespace(free=10 * 1024 * 1024 * 1024),
    )
    assert hibernate.free_space_problem(tmp_path, 4096) is None

    monkeypatch.setattr(hibernate.shutil, "disk_usage", lambda _path: SimpleNamespace(free=1024))
    problem = hibernate.free_space_problem(tmp_path, 4096)
    assert problem is not None and "not enough free disk space" in problem


def test_check_restorable(tmp_path: Path) -> None:
    vm = make_vm()
    vm_dir = tmp_path / "vm"
    manifest = make_manifest(vm, vm_dir)
    hibernate.write_manifest(vm_dir, manifest)

    assert hibernate.check_restorable(vm, vm_dir, manifest) == []

    vm.memory.mb += 512
    problems = hibernate.check_restorable(vm, vm_dir, manifest)
    assert any("configuration changed" in problem for problem in problems)
    # force skips the configuration check...
    assert hibernate.check_restorable(vm, vm_dir, manifest, force=True) == []
    vm.memory.mb -= 512

    # ...but never the disk check.
    disk = Path(manifest.disks[0].path)
    os.utime(disk, ns=(1, 1))
    problems = hibernate.check_restorable(vm, vm_dir, manifest, force=True)
    assert any("disk changed" in problem for problem in problems)

    # Truncated state file is always fatal.
    hibernate.state_path(vm_dir).write_bytes(b"short")
    problems = hibernate.check_restorable(vm, vm_dir, manifest, force=True)
    assert any("truncated" in problem for problem in problems)


def test_migration_uri_directions(tmp_path: Path) -> None:
    state = tmp_path / "state.bin"
    assert hibernate.migration_uri(state, incoming=False) == f"file:{state}"
    assert hibernate.migration_uri(state, incoming=True) == f"file:{state}"
    assert hibernate.migration_uri(state, incoming=False, transport="exec") == f"exec:cat > {state}"
    assert hibernate.migration_uri(state, incoming=True, transport="exec") == f"exec:cat < {state}"


def test_prepare_state_file_permissions(tmp_path: Path) -> None:
    vm_dir = tmp_path / "vm"
    path = hibernate.prepare_state_file(vm_dir)
    assert path.is_file()
    assert path.stat().st_mode & 0o777 == 0o600
    assert hibernate.hibernate_dir(vm_dir).stat().st_mode & 0o777 == 0o700


def test_save_lock_protects_partial_state_from_load_manifest(tmp_path: Path) -> None:
    vm_dir = tmp_path / "vm"
    lock_fd = hibernate.acquire_save_lock(vm_dir)
    try:
        partial = hibernate.prepare_state_file(vm_dir)
        partial.write_bytes(b"in-flight")
        assert hibernate.is_saving(vm_dir)
        assert hibernate.load_manifest(vm_dir) is None
        assert partial.is_file()
    finally:
        hibernate.release_save_lock(lock_fd, vm_dir)

    assert not hibernate.is_saving(vm_dir)
    assert hibernate.load_manifest(vm_dir) is None
    assert not partial.exists()


def test_migration_uri_escapes_commas_in_file_path(tmp_path: Path) -> None:
    state = tmp_path / "a,b" / "state.bin"
    assert hibernate.migration_uri(state, incoming=False) == f"file:{tmp_path}/a,,b/state.bin"
