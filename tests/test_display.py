"""Tests for the private D-Bus session bus used by the QEMU display."""

from pathlib import Path

import pytest

from runciter.core.display import DisplayBusError, PrivateBus


def _script(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "fake-dbus-daemon"
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(0o755)
    return path


@pytest.mark.asyncio
async def test_private_bus_start_and_stop(tmp_path: Path) -> None:
    daemon = _script(tmp_path, "echo 'unix:path=/tmp/fake-bus'\nexec sleep 30\n")
    bus = await PrivateBus.start(str(daemon))
    try:
        assert bus.address == "unix:path=/tmp/fake-bus"
        assert bus.process.returncode is None
    finally:
        await bus.stop()
    assert bus.process.returncode is not None


@pytest.mark.asyncio
async def test_private_bus_start_without_address_cleans_up(tmp_path: Path) -> None:
    # The daemon exits without printing an address: start() must fail cleanly
    # instead of leaving a process behind.
    daemon = _script(tmp_path, "exit 3\n")
    with pytest.raises(DisplayBusError, match="did not print an address"):
        await PrivateBus.start(str(daemon))
