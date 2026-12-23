"""CLI integration tests: real qemu-img / QEMU when available."""

import shutil
import socket
from pathlib import Path

import pytest

from runciter.cli import main

pytestmark = pytest.mark.skipif(
    shutil.which("qemu-img") is None or shutil.which("qemu-system-x86_64") is None,
    reason="QEMU tools not installed",
)


def test_create_list_info(isolated_env: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["create", "Test VM", "--preset", "generic", "--disk-size", "1"]) == 0
    out = capsys.readouterr().out
    assert "created Test VM" in out

    assert main(["list"]) == 0
    assert "Test VM" in capsys.readouterr().out

    assert main(["info", "Test VM"]) == 0
    info = capsys.readouterr().out
    assert "schema_version = 1" in info
    assert "[audio]" in info

    assert main(["delete", "Test VM"]) == 0
    capsys.readouterr()
    assert main(["list"]) == 0
    assert "Test VM" not in capsys.readouterr().out


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_start_stop_headless(isolated_env: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["create", "Boot", "--preset", "generic", "--disk-size", "1"]) == 0
    capsys.readouterr()
    # Avoid clashing with whatever else runs on the default forward port.
    from runciter.core.store import Store

    store = Store()
    vm = next(v for v in store.list_vms() if v.name == "Boot")
    vm.power.shutdown_timeout_s = 1
    vm.nics[0].hostfwd[0].host_port = free_port()
    store.save(vm)
    # TCG keeps the test independent of whether the host's KVM actually works.
    assert main(["start", "Boot", "--headless", "--tcg", "--timeout", "3"]) == 0
    out = capsys.readouterr().out
    assert "[running]" in out
    assert "[stopped]" in out


def test_snapshots_roundtrip(isolated_env: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["create", "Snap", "--preset", "generic", "--disk-size", "1"]) == 0
    assert main(["snapshot", "create", "Snap", "first"]) == 0
    assert main(["snapshot", "list", "Snap"]) == 0
    assert "first" in capsys.readouterr().out
    assert main(["snapshot", "restore", "Snap", "first"]) == 0
    assert main(["snapshot", "delete", "Snap", "first"]) == 0


def test_unknown_vm(isolated_env: Path) -> None:
    with pytest.raises(SystemExit):
        main(["info", "does-not-exist"])


def test_failed_create_leaves_no_vm(isolated_env: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from runciter.core.store import Store

    # qemu-img rejects a negative size after the VM config was already written;
    # the half-created VM must be rolled back.
    assert main(["create", "Broken", "--preset", "generic", "--disk-size", "-1"]) == 1
    assert "error" in capsys.readouterr().err
    assert Store().list_vms() == []


def test_resolve_vm_does_not_report_false_ambiguity(isolated_env: Path) -> None:
    from runciter.cli import _resolve_vm
    from runciter.core import presets
    from runciter.core.store import Store

    store = Store()
    store.ensure_dirs()
    vm = presets.build_vm("placeholder")
    # The same VM matches both the id prefix and a name substring.
    vm.name = f"VM {vm.id[:8]}"
    store.create(vm)
    assert _resolve_vm(store, vm.id[:8]).id == vm.id

    # A second VM matching only the name substring does not confuse the
    # id-prefix match of the first.
    store.create(presets.build_vm(f"Other {vm.id[:8]}"))
    assert _resolve_vm(store, vm.id[:8]).id == vm.id

    # Two name-only matches are a real ambiguity.
    store.create(presets.build_vm("Docs box"))
    store.create(presets.build_vm("Docs box 2"))
    with pytest.raises(SystemExit):
        _resolve_vm(store, "docs")


def test_create_custom_disk_dir_and_attach_existing(
    isolated_env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    custom = isolated_env / "custom-disks"
    assert (
        main(
            [
                "create",
                "CustomDir",
                "--preset",
                "generic",
                "--disk-size",
                "1",
                "--disk-dir",
                str(custom),
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert str(custom) in out
    disks = list(custom.glob("*/disk0.qcow2"))
    assert len(disks) == 1
    disk_file = disks[0]

    # Deleting without --delete-external-disks keeps the external image intact.
    assert main(["delete", "CustomDir"]) == 0
    del_out = capsys.readouterr().out
    assert "kept external disk" in del_out
    assert disk_file.is_file()

    # Attach that existing disk image to a new VM.
    assert main(["create", "Attached", "--preset", "generic", "--disk", str(disk_file)]) == 0
    att_out = capsys.readouterr().out
    assert "existing qcow2" in att_out

    assert main(["delete", "Attached", "--delete-external-disks"]) == 0
    assert not disk_file.exists()


def test_create_unattended_windows_and_remove(
    isolated_env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from runciter.core import unattend
    from runciter.core.store import Store

    assert (
        main(
            [
                "create",
                "WinUnattend",
                "--preset",
                "windows11",
                "--disk-size",
                "1",
                "--unattended",
                "--win-user",
                "alice",
                "--win-password",
                "topsecret-pw",
                "--win-locale",
                "en-US",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "unattend" in out

    store = Store()
    vm = next(v for v in store.list_vms() if v.name == "WinUnattend")
    assert unattend.has_unattend_iso(vm)
    iso_path = unattend.unattend_iso_path(store.vm_dir(vm.id))
    assert iso_path.is_file()
    # Password must never be persisted in vm.toml
    toml_text = store.config_path(vm.id).read_text(encoding="utf-8")
    assert "topsecret-pw" not in toml_text

    assert main(["unattend", "remove", "WinUnattend"]) == 0
    vm_after = store.load(vm.id)
    assert not unattend.has_unattend_iso(vm_after)
    assert not iso_path.exists()


def test_cli_share_commands(isolated_env, tmp_path, capsys) -> None:
    share_a = tmp_path / "Projects"
    share_b = tmp_path / "Docs"
    share_a.mkdir()
    share_b.mkdir()

    assert (
        main(
            [
                "create",
                "ShareBox",
                "--preset",
                "generic",
                "--disk-size",
                "1",
                "--share",
                f"{share_a}:proj:ro",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "proj" in out

    assert main(["share", "list", "ShareBox"]) == 0
    out = capsys.readouterr().out
    assert "proj" in out
    assert "mount -t virtiofs proj /mnt/proj" in out

    assert main(["share", "add", "ShareBox", str(share_b), "--tag", "docs"]) == 0
    capsys.readouterr()
    assert main(["share", "disable", "ShareBox", "docs"]) == 0
    assert main(["share", "enable", "ShareBox", "docs"]) == 0
    assert main(["share", "remove", "ShareBox", "proj"]) == 0
    capsys.readouterr()

    from runciter.core.store import Store

    store = Store()
    vm = store.list_vms()[0]
    assert [s.tag for s in vm.shares] == ["docs"]
    assert vm.shares[0].enabled is True


def test_hibernate_status(isolated_env: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["create", "Hib", "--preset", "generic", "--disk-size", "1"]) == 0
    capsys.readouterr()

    assert main(["hibernate", "status", "Hib"]) == 0
    assert "no saved hibernation state" in capsys.readouterr().out

    assert main(["status", "Hib"]) == 0
    assert "stopped" in capsys.readouterr().out
