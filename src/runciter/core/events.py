"""Typed engine events and a tiny synchronous event bus.

The engine (asyncio thread) publishes; subscribers are plain callables. The UI
bridges its own subscriber into a queue drained on the GTK main loop, so the
bus itself stays thread-agnostic.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum


class VmState(StrEnum):
    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    PAUSED = "paused"
    STOPPING = "stopping"
    HIBERNATED = "hibernated"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class Event:
    vm_id: str


@dataclass(frozen=True, slots=True)
class StateChanged(Event):
    state: VmState
    detail: str = ""


@dataclass(frozen=True, slots=True)
class StatsTick(Event):
    cpu_percent: float
    rss_mb: float


@dataclass(frozen=True, slots=True)
class LogLine(Event):
    line: str


@dataclass(frozen=True, slots=True)
class OsDetected(Event):
    """The guest agent identified a more specific OS for this VM."""

    os_hint: str
    version: str = ""


@dataclass(frozen=True, slots=True)
class ErrorEvent(Event):
    message: str
    # True when the VM process itself died (a crash worth a dialog), rather
    # than a recoverable guest error (shown as a toast).
    fatal: bool = False


Subscriber = Callable[[Event], None]


@dataclass
class EventBus:
    """Synchronous fan-out; subscribers must be cheap and non-blocking."""

    _subscribers: list[Subscriber] = field(default_factory=list)

    def subscribe(self, callback: Subscriber) -> Callable[[], None]:
        self._subscribers.append(callback)

        def unsubscribe() -> None:
            if callback in self._subscribers:
                self._subscribers.remove(callback)

        return unsubscribe

    def publish(self, event: Event) -> None:
        for callback in list(self._subscribers):
            try:
                callback(event)
            except Exception:  # a bad subscriber must not break the engine
                import logging

                logging.getLogger(__name__).exception("event subscriber failed")
