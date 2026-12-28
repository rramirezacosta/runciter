"""Per-VM private D-Bus bus for the QEMU D-Bus display.

Each VM gets its own session bus so multiple consoles can never collide; QEMU
registers `org.qemu` on it and the console view connects to the same address.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
from dataclasses import dataclass


class DisplayBusError(RuntimeError):
    pass


@dataclass
class PrivateBus:
    process: asyncio.subprocess.Process
    address: str

    @classmethod
    async def start(cls, dbus_daemon: str | None = None) -> PrivateBus:
        binary = dbus_daemon or os.environ.get("RUNCITER_DBUS_DAEMON", "dbus-daemon")
        try:
            process = await asyncio.create_subprocess_exec(
                binary,
                "--session",
                "--nofork",
                "--print-address=1",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except FileNotFoundError as exc:
            raise DisplayBusError(f"{binary} not found") from exc
        try:
            if process.stdout is None:
                raise DisplayBusError("dbus-daemon stdout is not available")
            try:
                line = await asyncio.wait_for(process.stdout.readline(), timeout=10)
            except TimeoutError as exc:
                raise DisplayBusError("dbus-daemon timed out before printing an address") from exc
        except BaseException:
            # Never leave the daemon behind when startup fails (timeout, cancel).
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()
            raise
        address = line.decode("utf-8", "replace").strip()
        if not address:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()
            raise DisplayBusError("dbus-daemon did not print an address")
        return cls(process=process, address=address)

    async def stop(self) -> None:
        if self.process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self.process.terminate()
            try:
                await asyncio.wait_for(self.process.wait(), timeout=5)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    self.process.kill()
                await self.process.wait()
