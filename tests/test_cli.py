"""CLI integration tests: real qemu-img / QEMU when available."""

import shutil
import socket
import tempfile
from pathlib import Path

import pytest

from runciter.cli import main

pytestmark = pytest.mark.skipif(
    shutil.which("qemu-img") is None or shutil.which("qemu-system-x86_64") is None,
    reason="QEMU tools not installed",
)


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "share"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    # Short runtime dir: QMP socket paths are limited to 108 bytes.
    runtime = Path(tempfile.mkdtemp(prefix="rc-", dir="/tmp"))
    runtime.chmod(0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    return tmp_path


def test_create_list_info(isolated_env: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["create", "Test VM", "--preset", "generic", "--disk-size", "1"]) == 0
    out = capsys.readouterr().out
    assert "created Test VM" in out

    assert main(["list"]) == 0
    assert "Test VM" in capsys.readouterr().out

    assert main(["info", "Test VM"]) == 0
    info = capsys.readouterr().out
    assert "schema_version = 1" in info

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
    vm.nics[0].hostfwd[0].host_port = free_port()
    store.save(vm)
    assert main(["start", "Boot", "--headless", "--timeout", "3"]) == 0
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
