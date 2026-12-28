from pathlib import Path

import pytest

from runciter.core import presets
from runciter.core.store import Paths, Store


def make_store(tmp_path: Path) -> Store:
    paths = Paths(
        config_dir=tmp_path / "config",
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        runtime_dir=tmp_path / "run",
    )
    store = Store(paths)
    store.ensure_dirs()
    return store


def test_create_and_load(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    vm = presets.build_vm("Alpha", preset_id="linux")
    store.create(vm)
    loaded = store.load(vm.id)
    assert loaded.name == "Alpha"
    assert store.config_path(vm.id).is_file()


def test_list_sorted_by_name(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    for name in ("Zeta", "alpha", "Beta"):
        store.create(presets.build_vm(name))
    assert [vm.name for vm in store.list_vms()] == ["alpha", "Beta", "Zeta"]


def test_save_is_atomic_and_keeps_backup(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    vm = presets.build_vm("Atomic")
    store.create(vm)
    vm.name = "Atomic 2"
    store.save(vm)
    assert store.load(vm.id).name == "Atomic 2"
    leftover = [p for p in store.vm_dir(vm.id).iterdir() if p.suffix == ".tmp"]
    assert leftover == []
    assert (store.vm_dir(vm.id) / "vm.toml.bak").is_file()


def test_delete_removes_tree(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    vm = presets.build_vm("Doomed")
    store.create(vm)
    store.delete(vm.id)
    assert not store.vm_dir(vm.id).exists()


def test_staged_delete_can_be_undone_or_purged(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    vm = presets.build_vm("Undoable")
    store.create(vm)

    store.stage_delete(vm.id)
    assert store.list_vms() == []
    assert store.vm_dir(vm.id).is_dir()  # files are kept during the undo window

    store.unstage_delete(vm.id)
    assert [saved.id for saved in store.list_vms()] == [vm.id]

    store.stage_delete(vm.id)
    store.purge_staged_deletions()
    assert not store.vm_dir(vm.id).exists()


def test_load_caches_but_tracks_file_changes(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    vm = presets.build_vm("Cached", preset_id="linux")
    store.create(vm)

    # Every load returns a fresh object: mutating it must not poison the cache.
    loaded = store.load(vm.id)
    loaded.name = "Mutated in memory"
    assert store.load(vm.id).name == "Cached"

    # External edits are still picked up: the cache is stamped with the file's
    # (mtime_ns, size), so another Store/CLI process writing vm.toml invalidates it.
    path = store.config_path(vm.id)
    path.write_text(path.read_text().replace("Cached", "External"))
    assert store.load(vm.id).name == "External"

    # Saving through the store refreshes the cache.
    fresh = store.load(vm.id)
    fresh.name = "Saved"
    store.save(fresh)
    assert store.load(vm.id).name == "Saved"

    # Deleting the VM drops the cache entry.
    store.delete(vm.id)
    with pytest.raises(OSError):
        store.load(vm.id)


def test_runtime_state_roundtrip(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.write_state("abc", {"pid": 123})
    assert store.read_state("abc") == {"pid": 123}
    store.clear_state("abc")
    assert store.read_state("abc") == {}


def test_read_state_ignores_non_object_json(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    runtime = store.runtime_dir("abc")
    runtime.mkdir(parents=True)
    (runtime / "state.json").write_text("[1, 2, 3]", encoding="utf-8")
    assert store.read_state("abc") == {}
    (runtime / "state.json").write_text("not json", encoding="utf-8")
    assert store.read_state("abc") == {}


def test_settings_roundtrip(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.save_settings({"theme": "dark"})
    assert store.load_settings() == {"theme": "dark"}


def test_relative_and_absolute_paths(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    vm = presets.build_vm("Paths")
    store.create(vm)
    inside = store.vm_dir(vm.id) / "disks" / "disk0.qcow2"
    assert store.resolve_path(vm, "disks/disk0.qcow2") == inside
    assert store.relative_path(vm, inside) == "disks/disk0.qcow2"
    outside = tmp_path / "elsewhere" / "other.qcow2"
    assert store.relative_path(vm, outside) == str(outside)
    assert store.is_internal_path(vm, inside)
    assert not store.is_internal_path(vm, outside)


def test_default_disk_path_uses_settings_and_override(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    vm = presets.build_vm("CustomLoc")
    assert store.default_disk_path(vm) == store.vm_dir(vm.id) / "disks" / "disk0.qcow2"

    global_dir = tmp_path / "global-disks"
    store.save_settings({"disks_dir": str(global_dir)})
    assert store.default_disk_path(vm) == global_dir / vm.id / "disk0.qcow2"

    explicit = tmp_path / "explicit"
    assert store.default_disk_path(vm, "disk1.qcow2", base_dir=explicit) == (
        explicit / vm.id / "disk1.qcow2"
    )


def test_delete_external_disk_safety(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    ext_dir = tmp_path / "ext"
    vm1 = presets.build_vm("KeepExt")
    disk1 = ext_dir / vm1.id / "disk0.qcow2"
    disk1.parent.mkdir(parents=True)
    disk1.write_bytes(b"data")
    vm1.disks[0].path = str(disk1)
    vm1.disks[0].managed = False
    store.create(vm1)

    loaded = store.load(vm1.id)
    assert loaded.disks[0].managed is False

    store.delete(vm1.id, remove_external_disks=False)
    assert disk1.is_file()

    vm2 = presets.build_vm("RemoveExt")
    disk2 = ext_dir / vm2.id / "disk0.qcow2"
    disk2.parent.mkdir(parents=True)
    disk2.write_bytes(b"data")
    vm2.disks[0].path = str(disk2)
    store.create(vm2)

    store.delete(vm2.id, remove_external_disks=True)
    assert not disk2.exists()
    assert not disk2.parent.exists()


def test_flatpak_runtime_dir(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("FLATPAK_ID", "io.github.rramirezacosta.runciter")
    paths = Paths.default()
    assert paths.runtime_dir == tmp_path / "app" / "io.github.rramirezacosta.runciter"

    monkeypatch.delenv("FLATPAK_ID")
    paths_native = Paths.default()
    assert paths_native.runtime_dir == tmp_path / "runciter"


def test_store_rejects_path_traversal_and_id_mismatch(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    for bad_id in ("", ".", "..", "../evil", "a/b", "a\\b", "bad id"):
        with pytest.raises(ValueError):
            store.vm_dir(bad_id)
        with pytest.raises(ValueError):
            store.runtime_dir(bad_id)

    vm = presets.build_vm("Mismatch")
    store.create(vm)
    cfg_path = store.config_path(vm.id)
    cfg_path.write_text(
        cfg_path.read_text(encoding="utf-8").replace(vm.id, "00000000-0000-0000-0000-000000000000"),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="does not match"):
        store.load(vm.id)


def test_delete_keep_files_unregisters_vm_without_deleting_disks(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    vm = presets.build_vm("KeepMyDisk")
    store.create(vm)
    disk = store.vm_dir(vm.id) / "disks" / "disk0.qcow2"
    disk.parent.mkdir(parents=True, exist_ok=True)
    disk.write_bytes(b"disk")

    store.delete(vm.id, remove_files=False)
    assert store.list_vms() == []
    assert disk.is_file()
    assert not store.config_path(vm.id).exists()


def test_empty_or_relative_xdg_env_vars_fall_back(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", "")
    monkeypatch.setenv("XDG_DATA_HOME", "relative/path")
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.delenv("FLATPAK_ID", raising=False)
    paths = Paths.default()
    assert paths.config_dir.is_absolute()
    assert paths.data_dir.is_absolute()
    assert paths.runtime_dir.name.startswith("runciter-")
