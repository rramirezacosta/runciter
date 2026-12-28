"""Async QMP client built on the `qemu.qmp` package."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from pathlib import Path

from qemu.qmp import EventListener, QMPClient, QMPError

EventCallback = Callable[[str, dict[str, object]], None]

log = logging.getLogger(__name__)


class QmpError(RuntimeError):
    pass


class QmpTimeout(QmpError):
    pass


class QmpClient:
    """One QMP connection to a running QEMU, with event fan-out."""

    def __init__(self, socket_path: Path) -> None:
        self.socket_path = Path(socket_path)
        self._client = QMPClient("runciter")
        self._listener = EventListener()
        self._callbacks: list[EventCallback] = []
        self._event_task: asyncio.Task[None] | None = None
        self.connected = False

    async def connect(self, timeout: float = 15.0) -> None:
        """Connect, retrying until the socket appears or `timeout` expires."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        last_error: Exception | None = None
        connected = False
        delay = 0.015
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            if not self.socket_path.exists():
                last_error = FileNotFoundError(f"socket not created yet: {self.socket_path}")
                await asyncio.sleep(min(delay, remaining))
                delay = min(0.05, delay * 1.5)
                continue
            try:
                await asyncio.wait_for(
                    self._client.connect(str(self.socket_path)),
                    timeout=remaining,
                )
                connected = True
                break
            except (OSError, QMPError, TimeoutError, EOFError) as exc:
                last_error = exc
                with contextlib.suppress(QMPError, OSError, EOFError):
                    await self._client.disconnect()
                self._client = QMPClient("runciter")
                remaining = deadline - loop.time()
                if remaining <= 0:
                    break
                await asyncio.sleep(min(delay, remaining))
                delay = min(0.05, delay * 1.5)
            except asyncio.CancelledError:
                with contextlib.suppress(QMPError, OSError, EOFError):
                    await self._client.disconnect()
                raise
        if not connected:
            raise QmpError(f"could not connect to QMP socket {self.socket_path}: {last_error}")
        self._client.register_listener(self._listener)
        # qemu.qmp negotiates capabilities itself during connect().
        self.connected = True
        self._event_task = asyncio.create_task(self._event_loop(), name="qmp-events")

    async def execute(
        self, command: str, arguments: dict[str, object] | None = None, *, timeout: float = 30.0
    ) -> dict[str, object]:
        try:
            reply = await asyncio.wait_for(
                self._client.execute(command, arguments), timeout=timeout
            )
        except TimeoutError as exc:
            raise QmpTimeout(f"QMP command {command!r} timed out after {timeout}s") from exc
        except (OSError, EOFError) as exc:
            self.connected = False
            raise QmpError(f"QMP command {command!r} failed: {exc}") from exc
        except QMPError as exc:
            raise QmpError(f"QMP command {command!r} failed: {exc}") from exc
        # qemu.qmp returns the command's "return" value, not the envelope.
        if reply is None:
            return {}
        return reply if isinstance(reply, dict) else {"value": reply}

    def on_event(self, callback: EventCallback) -> Callable[[], None]:
        self._callbacks.append(callback)

        def unsubscribe() -> None:
            if callback in self._callbacks:
                self._callbacks.remove(callback)

        return unsubscribe

    async def _event_loop(self) -> None:
        while True:
            try:
                message = await self._listener.get()
            except (QMPError, OSError, EOFError):
                self.connected = False
                return
            name = str(message.get("event", ""))
            data = message.get("data") or {}
            if not isinstance(data, dict):
                data = {"value": data}
            for callback in list(self._callbacks):
                try:
                    callback(name, data)
                except Exception:
                    log.exception("QMP event callback failed")

    async def disconnect(self) -> None:
        self.connected = False
        if self._event_task is not None:
            self._event_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._event_task
            self._event_task = None
        with contextlib.suppress(QMPError, OSError, EOFError):
            await self._client.disconnect()
