from pathlib import Path

import pytest

from runciter.core import virtiofs
from runciter.core.models import SharedDirConfig


def test_default_tag_sanitizes_and_deduplicates() -> None:
    assert virtiofs.default_tag("/home/user/My Projects!") == "my-projects"
    assert virtiofs.default_tag("/home/user/My Projects!", {"my-projects"}) == "my-projects-2"
    assert (
        virtiofs.default_tag("/home/user/My Projects!", {"my-projects", "my-projects-2"})
        == "my-projects-3"
    )
    assert virtiofs.default_tag("///") == "share"
    long_tag = virtiofs.default_tag("/tmp/" + "x" * 60)
    assert len(long_tag) == 36


def test_next_share_id() -> None:
    assert virtiofs.next_share_id([]) == "s0"
    shares = [
        SharedDirConfig(id="s0", path="/tmp/a", tag="a"),
        SharedDirConfig(id="s2", path="/tmp/b", tag="b"),
    ]
    assert virtiofs.next_share_id(shares) == "s1"


def test_parse_share_spec() -> None:
    s0 = virtiofs.parse_share_spec("/tmp/projects")
    assert s0.id == "s0"
    assert s0.path == "/tmp/projects"
    assert s0.tag == "projects"
    assert s0.read_only is False

    s1 = virtiofs.parse_share_spec("/tmp/docs:mydocs:ro", [s0])
    assert s1.id == "s1"
    assert s1.path == "/tmp/docs"
    assert s1.tag == "mydocs"
    assert s1.read_only is True

    s2 = virtiofs.parse_share_spec("/tmp/notes:ro", [s0, s1])
    assert s2.id == "s2"
    assert s2.path == "/tmp/notes"
    assert s2.tag == "notes"
    assert s2.read_only is True

    with pytest.raises(ValueError):
        virtiofs.parse_share_spec("   ")


def test_preferred_sandbox_flatpak_vs_host(monkeypatch) -> None:
    monkeypatch.delenv("FLATPAK_ID", raising=False)
    assert virtiofs.preferred_sandbox() == "namespace"
    monkeypatch.setenv("FLATPAK_ID", "io.github.rramirezacosta.runciter")
    assert virtiofs.preferred_sandbox() == "none"


def test_build_daemon_argv(tmp_path: Path) -> None:
    share = SharedDirConfig(id="s0", path=str(tmp_path), tag="work", read_only=True)
    sock = tmp_path / "vfs-s0.sock"
    argv = virtiofs.build_daemon_argv("/usr/libexec/virtiofsd", share, sock, sandbox="none")
    assert argv == [
        "/usr/libexec/virtiofsd",
        "--socket-path",
        str(sock),
        "--shared-dir",
        str(tmp_path),
        "--sandbox",
        "none",
        "--cache",
        "auto",
        "--thread-pool-size",
        "4",
        "--readonly",
    ]
    ns_argv = virtiofs.build_daemon_argv("/usr/libexec/virtiofsd", share, sock, sandbox="namespace")
    assert "--inode-file-handles=prefer" in ns_argv


def test_mount_helpers() -> None:
    assert "mount -t virtiofs work /mnt/work" in virtiofs.linux_mount_command("work")
    assert virtiofs.linux_fstab_line("work") == "work /mnt/work virtiofs defaults,nofail 0 0"
