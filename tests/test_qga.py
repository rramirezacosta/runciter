"""Tests for the async QEMU Guest Agent (QGA) client over Unix sockets."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from runciter.core.qga import QgaClient, QgaError


async def _start_fake_qga(
    socket_path: Path, responses: dict[str, object]
) -> asyncio.AbstractServer:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                raw = await reader.readline()
                if not raw:
                    break
                had_sentinel = raw.startswith(b"\xff")
                req = json.loads(raw.lstrip(b"\xff").decode("utf-8"))
                cmd = req.get("execute")
                if cmd == "guest-sync-delimited":
                    token = req["arguments"]["id"]
                    prefix = b"\xff" if had_sentinel else b""
                    writer.write(prefix + json.dumps({"return": token}).encode("utf-8") + b"\n")
                    await writer.drain()
                elif cmd in responses:
                    reply = responses[cmd]
                    writer.write(json.dumps(reply).encode("utf-8") + b"\n")
                    await writer.drain()
                else:
                    writer.write(
                        json.dumps({"error": {"class": "CommandNotFound", "desc": cmd}}).encode(
                            "utf-8"
                        )
                        + b"\n"
                    )
                    await writer.drain()
        finally:
            writer.close()

    return await asyncio.start_unix_server(handle, path=str(socket_path))


@pytest.mark.asyncio
async def test_qga_sync_and_commands(tmp_path: Path) -> None:
    sock = tmp_path / "qga.sock"
    server = await _start_fake_qga(
        sock,
        {
            "guest-ping": {"return": {}},
            "guest-get-osinfo": {"return": {"id": "fedora", "version-id": "42"}},
            "guest-network-get-interfaces": {
                "return": [
                    {
                        "name": "eth0",
                        "ip-addresses": [{"ip-address-type": "ipv4", "ip-address": "10.0.2.15"}],
                    }
                ]
            },
        },
    )
    try:
        client = QgaClient(sock)
        assert await client.execute("guest-ping") == {}
        assert await client.execute("guest-get-osinfo") == {"id": "fedora", "version-id": "42"}
        ifaces = await client.execute("guest-network-get-interfaces")
        assert isinstance(ifaces, list)
        assert ifaces[0]["name"] == "eth0"
        with pytest.raises(QgaError, match="no-such-cmd"):
            await client.execute("no-such-cmd")
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_qga_missing_socket_raises(tmp_path: Path) -> None:
    client = QgaClient(tmp_path / "missing.sock")
    with pytest.raises(QgaError):
        await client.execute("guest-ping")
