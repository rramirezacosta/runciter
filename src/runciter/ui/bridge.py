"""Engine thread and event marshalling for the GTK UI.

The engine's asyncio loop runs on a daemon thread. UI code submits coroutines
with `EngineBridge.submit()`; engine events are re-dispatched on the GTK main
loop with `GLib.idle_add`.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from collections.abc import Callable, Coroutine
from concurrent.futures import Future
from typing import Any

from gi.repository import GLib

from runciter.core.events import Event, StatsTick
from runciter.core.manager import VmManager
from runciter.core.store import Store

log = logging.getLogger(__name__)


class EngineBridge:
    """Owns the engine loop thread and the VmManager living on it."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self.loop = asyncio.new_event_loop()
        self.manager: VmManager | None = None
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, name="runciter-engine", daemon=True)
        self._callbacks: list[Callable[[Event], None]] = []
        self._pending_stats: dict[str, StatsTick] = {}
        self._stats_lock = threading.Lock()
        self._stats_scheduled = False
        self._closed = False

    # -- thread bootstrap -------------------------------------------------

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        manager = VmManager(self.store)
        manager.events.subscribe(self._on_event)
        self.manager = manager
        self.loop.call_soon(self._ready.set)
        try:
            self.loop.run_forever()
        finally:
            with contextlib.suppress(Exception):
                pending = asyncio.all_tasks(self.loop)
                for task in pending:
                    task.cancel()
                if pending:
                    self.loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            self.loop.close()

    def start(self) -> None:
        self._thread.start()
        self._ready.wait(timeout=5)

    # -- UI-facing API ------------------------------------------------------

    def subscribe(self, callback: Callable[[Event], None]) -> None:
        self._callbacks.append(callback)

    def unsubscribe(self, callback: Callable[[Event], None]) -> None:
        with contextlib.suppress(ValueError):
            self._callbacks.remove(callback)

    def _on_event(self, event: Event) -> None:
        if isinstance(event, StatsTick):
            # Keep only the newest sample per VM and flush them together, so
            # many running VMs don't each post an idle callback every second.
            with self._stats_lock:
                self._pending_stats[event.vm_id] = event
                if self._stats_scheduled:
                    return
                self._stats_scheduled = True
            GLib.idle_add(self._flush_stats)
            return
        GLib.idle_add(self._deliver, event)

    def _flush_stats(self) -> bool:
        with self._stats_lock:
            pending = self._pending_stats
            self._pending_stats = {}
            self._stats_scheduled = False
        for event in pending.values():
            self._deliver(event)
        return bool(GLib.SOURCE_REMOVE)

    def _deliver(self, event: Event) -> bool:
        for callback in list(self._callbacks):
            try:
                callback(event)
            except Exception:
                log.exception("UI event callback failed")
        return bool(GLib.SOURCE_REMOVE)

    def submit(
        self,
        coro: Coroutine[Any, Any, Any],
        *,
        on_done: Callable[[Any], None] | None = None,
        on_error: Callable[[BaseException], None] | None = None,
    ) -> Future[Any]:
        """Run a coroutine on the engine loop; callbacks run on the GTK loop."""
        if self._closed or self.loop.is_closed():
            coro.close()
            cancelled: Future[Any] = Future()
            cancelled.cancel()
            return cancelled
        try:
            future = asyncio.run_coroutine_threadsafe(coro, self.loop)
        except RuntimeError:
            coro.close()
            cancelled = Future()
            cancelled.cancel()
            return cancelled

        def _done(fut: Future[Any]) -> None:
            try:
                result = fut.result()
            except BaseException as exc:  # noqa: BLE001 - forwarded to the UI
                log.error(
                    "Engine task failed: %s",
                    exc,
                    exc_info=(type(exc), exc, exc.__traceback__),
                )
                if on_error is not None:
                    GLib.idle_add(_invoke, on_error, exc)
            else:
                if on_done is not None:
                    GLib.idle_add(_invoke, on_done, result)

        future.add_done_callback(_done)
        return future

    def shutdown(self, *, stop_vms: bool = True) -> None:
        """Stop running VMs (optional) and end the engine loop."""
        if self._closed:
            return
        if stop_vms and self.manager is not None:
            with contextlib.suppress(Exception):
                self.submit(self.manager.shutdown_all()).result(timeout=30)
        self._closed = True
        if not self.loop.is_closed():
            with contextlib.suppress(RuntimeError):
                self.loop.call_soon_threadsafe(self.loop.stop)
        if self._thread.is_alive():
            self._thread.join(timeout=5)


def _invoke(callback: Callable[[Any], None], value: Any) -> bool:
    try:
        callback(value)
    except Exception:
        log.exception("UI callback failed")
    return bool(GLib.SOURCE_REMOVE)
