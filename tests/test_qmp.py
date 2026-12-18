"""QMP client tests against a real QEMU (TCG, no KVM needed).

The qemu.qmp protocol implementation is hard to drive against a hand-written
fake server, so we test our wrapper against the real thing when QEMU is
installed.
"""

import asyncio
import shutil
from pathlib import Path

import pytest

from runciter.core.qmp import QmpClient

QEMU = shutil.which("qemu-system-x86_64")

pytestmark = pytest.mark.skipif(QEMU is None, reason="QEMU not installed")


@pytest.fixture
async def qmp(tmp_path: Path):
    socket_path = tmp_path / "qmp.sock"
    process = await asyncio.create_subprocess_exec(
        QEMU,
        "-machine",
        "q35,accel=tcg",
        "-m",
        "128",
        "-display",
        "none",
        "-nodefaults",
        "-qmp",
        f"unix:{socket_path},server=on,wait=off",
    )
    client = QmpClient(socket_path)
    try:
        await client.connect(timeout=15)
        yield client
    finally:
        await client.disconnect()
        if process.returncode is None:
            process.kill()
        await process.wait()


@pytest.mark.asyncio
async def test_query_status(qmp: QmpClient) -> None:
    reply = await qmp.execute("query-status")
    assert reply["status"] in ("running", "prelaunch")


@pytest.mark.asyncio
async def test_stop_and_cont_events(qmp: QmpClient) -> None:
    events: list[str] = []
    seen = asyncio.Event()

    def on_event(name: str, _data: dict) -> None:
        events.append(name)
        seen.set()

    qmp.on_event(on_event)
    await qmp.execute("stop")
    await asyncio.wait_for(seen.wait(), timeout=5)
    assert "STOP" in events
    reply = await qmp.execute("query-status")
    assert reply["status"] == "paused"

    seen.clear()
    await qmp.execute("cont")
    await asyncio.wait_for(seen.wait(), timeout=5)
    assert "RESUME" in events


@pytest.mark.asyncio
async def test_unknown_command_raises(qmp: QmpClient) -> None:
    from runciter.core.qmp import QmpError

    with pytest.raises(QmpError):
        await qmp.execute("definitely-not-a-qmp-command")


@pytest.mark.asyncio
async def test_connect_waits_for_socket_without_error_log(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    from runciter.core.qmp import QmpError

    client = QmpClient(tmp_path / "missing.sock")
    with (
        caplog.at_level(logging.ERROR, logger="qemu.qmp"),
        pytest.raises(QmpError, match="socket not created yet"),
    ):
        await client.connect(timeout=0.15)
    assert caplog.records == []
