"""Shared fixtures for the test suite."""

import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import pytest


@pytest.fixture(scope="session", autouse=True)
def broadway_display():
    if shutil.which("gtk4-broadwayd") is None:
        yield None
        return
    process = subprocess.Popen(
        ["gtk4-broadwayd", ":5"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    with pytest.MonkeyPatch.context() as monkeypatch:
        try:
            time.sleep(0.5)
            assert process.poll() is None, "gtk4-broadwayd failed to start"
            monkeypatch.setenv("GDK_BACKEND", "broadway")
            monkeypatch.setenv("BROADWAY_DISPLAY", ":5")
            import gi

            gi.require_version("Gtk", "4.0")
            from gi.repository import Gtk

            assert Gtk.init_check(), "GTK could not connect to Broadway"
            yield ":5"
        finally:
            process.terminate()
            process.wait(timeout=5)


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
