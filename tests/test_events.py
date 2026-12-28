"""Unit tests for the synchronous, thread-safe EventBus."""

from __future__ import annotations

import threading

from runciter.core.events import ErrorEvent, Event, EventBus, LogLine, StateChanged, VmState


def test_subscribe_publish_and_unsubscribe() -> None:
    bus = EventBus()
    seen: list[Event] = []
    unsub = bus.subscribe(seen.append)

    ev1 = StateChanged("vm-1", VmState.RUNNING)
    ev2 = LogLine("vm-1", "booted")
    bus.publish(ev1)
    unsub()
    # Unsubscribing twice must be a safe no-op.
    unsub()
    bus.publish(ev2)

    assert seen == [ev1]


def test_publish_isolates_failing_subscriber() -> None:
    bus = EventBus()
    seen: list[Event] = []

    def broken(_event: Event) -> None:
        raise RuntimeError("subscriber crashed")

    bus.subscribe(broken)
    bus.subscribe(seen.append)

    ev = ErrorEvent("vm-1", "oops", fatal=False)
    bus.publish(ev)
    assert seen == [ev]


def test_subscriber_may_unsubscribe_during_publish() -> None:
    bus = EventBus()
    seen: list[Event] = []
    unsub_holder: list[object] = []

    def one_shot(event: Event) -> None:
        seen.append(event)
        fn = unsub_holder[0]
        assert callable(fn)
        fn()

    unsub_holder.append(bus.subscribe(one_shot))
    bus.publish(LogLine("vm-1", "first"))
    bus.publish(LogLine("vm-1", "second"))
    assert len(seen) == 1


def test_event_bus_concurrent_subscribe_and_publish() -> None:
    bus = EventBus()
    errors: list[BaseException] = []
    count = 0
    lock = threading.Lock()

    def counter(_event: Event) -> None:
        nonlocal count
        with lock:
            count += 1

    bus.subscribe(counter)

    def publisher() -> None:
        try:
            for i in range(100):
                bus.publish(LogLine("vm-1", f"line {i}"))
        except BaseException as exc:
            errors.append(exc)

    def churner() -> None:
        try:
            for _ in range(100):
                unsub = bus.subscribe(lambda _e: None)
                unsub()
        except BaseException as exc:
            errors.append(exc)

    threads = [
        threading.Thread(target=publisher),
        threading.Thread(target=churner),
        threading.Thread(target=churner),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    assert errors == []
    assert count == 100
