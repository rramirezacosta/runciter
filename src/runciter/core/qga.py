"""Async QEMU Guest Agent (QGA) client over QEMU's virtio-serial Unix socket.

Unlike QMP (`qmp.sock`), QGA speaks a separate JSON-lines protocol on
`qga.sock` without a greeting banner and uses `guest-sync-delimited` with a
`0xFF` sentinel byte to flush stale buffered responses across guest reboots.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import secrets
from pathlib import Path
from typing import Any

_SYNC_SENTINEL = b"\xff"
_MAX_LINE_BYTES = 1024 * 1024  # 1 MiB safety limit for a single QGA reply


class QgaError(RuntimeError):
    """QEMU Guest Agent communication or command error."""


class QgaClient:
    """Serialized async client for a single VM's `qga.sock`."""

    def __init__(self, socket_path: Path) -> None:
        self.socket_path = Path(socket_path)
        self._lock = asyncio.Lock()

    async def execute(
        self,
        command: str,
        arguments: dict[str, object] | None = None,
        *,
        timeout: float = 3.0,
    ) -> Any:
        """Send one QGA command and return its unwrapped ``return`` payload."""
        if not self.socket_path.exists():
            raise QgaError(f"QGA socket not found: {self.socket_path}")
        async with self._lock:
            return await asyncio.wait_for(
                self._roundtrip(command, arguments),
                timeout=timeout,
            )

    async def _roundtrip(self, command: str, arguments: dict[str, object] | None) -> Any:
        try:
            reader, writer = await asyncio.open_unix_connection(str(self.socket_path))
        except OSError as exc:
            raise QgaError(f"could not connect to QGA socket {self.socket_path}: {exc}") from exc
        try:
            await self._sync(reader, writer)
            request: dict[str, object] = {"execute": command}
            if arguments is not None:
                request["arguments"] = arguments
            payload = (json.dumps(request, separators=(",", ":")) + "\n").encode("utf-8")
            writer.write(payload)
            await writer.drain()
            # guest-shutdown may terminate the guest before any reply arrives;
            # reading EOF for other commands is an error.
            reply = await self._read_json_line(reader, allow_eof=command == "guest-shutdown")
            if reply is None:
                return {}
            if "error" in reply:
                err = reply["error"]
                if isinstance(err, dict):
                    desc = err.get("desc") or err.get("class") or str(err)
                else:
                    desc = str(err)
                raise QgaError(f"QGA command {command!r} failed: {desc}")
            return reply.get("return", {})
        except (OSError, EOFError, UnicodeDecodeError, ValueError) as exc:
            raise QgaError(f"QGA command {command!r} failed: {exc}") from exc
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()

    async def _sync(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        token = secrets.randbelow(2_000_000_000) + 1
        req = json.dumps(
            {"execute": "guest-sync-delimited", "arguments": {"id": token}},
            separators=(",", ":"),
        ).encode("utf-8")
        writer.write(_SYNC_SENTINEL + req + b"\n")
        await writer.drain()
        # Discard any stale bytes up to and including the 0xFF sync sentinel.
        try:
            await reader.readuntil(_SYNC_SENTINEL)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError) as exc:
            raise QgaError("QGA guest-sync-delimited failed") from exc
        for _ in range(16):
            reply = await self._read_json_line(reader)
            if reply is not None and reply.get("return") == token:
                return
        raise QgaError("QGA guest-sync-delimited did not return matching token")

    async def _read_json_line(
        self, reader: asyncio.StreamReader, *, allow_eof: bool = False
    ) -> dict[str, Any] | None:
        buf = bytearray()
        while True:
            chunk = await reader.readline()
            if not chunk:
                if allow_eof and not buf:
                    return None
                raise EOFError("QGA closed connection")
            buf.extend(chunk)
            if len(buf) > _MAX_LINE_BYTES:
                raise QgaError("QGA reply exceeded size limit")
            if chunk.endswith(b"\n"):
                break
        line = bytes(buf).lstrip(_SYNC_SENTINEL).strip()
        if not line:
            if allow_eof:
                return None
            raise QgaError("empty QGA response")
        parsed = json.loads(line.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise QgaError("unexpected non-object QGA reply")
        return parsed
