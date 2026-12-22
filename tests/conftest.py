"""Shared fixtures for the test suite."""

import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import pytest

_broadway_process: subprocess.Popen | None = None
_broadway_env = pytest.MonkeyPatch()


def pytest_sessionstart(session: pytest.Session) -> None:
    global _broadway_process
    if shutil.which("gtk4-broadwayd") is None:
        return
    _broadway_process = subprocess.Popen(
        ["gtk4-broadwayd", ":5"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    time.sleep(0.5)
    assert _broadway_process.poll() is None, "gtk4-broadwayd failed to start"
    _broadway_env.setenv("GDK_BACKEND", "broadway")
    _broadway_env.setenv("BROADWAY_DISPLAY", ":5")
    import gi

    gi.require_version("Gtk", "4.0")
    from gi.repository import Gtk

    assert Gtk.init_check(), "GTK could not connect to Broadway"


def pytest_unconfigure(config: pytest.Config) -> None:
    if _broadway_process is not None:
        _broadway_process.terminate()
        _broadway_process.wait(timeout=5)
    _broadway_env.undo()


@pytest.fixture(scope="session")
def broadway_display() -> str:
    return ":5"


@pytest.fixture(autouse=True)
def fixed_locale(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep UI strings deterministic regardless of the developer's locale."""
    monkeypatch.setenv("LANGUAGE", "en")
    monkeypatch.setenv("LC_ALL", "C.UTF-8")


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point every XDG directory at a scratch location."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "share"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    # Short runtime dir: QMP socket paths are limited to 108 bytes.
    runtime = Path(tempfile.mkdtemp(prefix="rc-", dir="/tmp"))
    runtime.chmod(0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    return tmp_path
