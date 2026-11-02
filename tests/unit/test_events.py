import asyncio

import pytest

from mo_harness.core import events as ev


def test_event_bus_notifies_listeners_synchronously_in_subscription_order():
    bus = ev.EventBus()
    received: list[tuple[str, ev.Event]] = []

    bus.subscribe(lambda event: received.append(("first", event)))
    bus.subscribe(lambda event: received.append(("second", event)))

    event = ev.TextDelta("hello")
    bus.emit(event)

    assert [name for name, _ in received] == ["first", "second"]
    assert all(item is event for _, item in received)


def test_event_bus_propagates_listener_errors_and_stops_delivery():
    bus = ev.EventBus()
    received: list[str] = []

    def first(event: ev.Event) -> None:
        received.append("first")

    def broken(event: ev.Event) -> None:
        received.append("broken")
        raise RuntimeError("listener failed")

    def unreachable(event: ev.Event) -> None:
        received.append("unreachable")

    bus.subscribe(first)
    bus.subscribe(broken)
    bus.subscribe(unreachable)

    with pytest.raises(RuntimeError, match="listener failed"):
        bus.emit(ev.TurnStarted("hello"))

    assert received == ["first", "broken"]


def test_usage_fraction_uses_prompt_and_completion_tokens():
    usage = ev.UsageUpdated(
        prompt_tokens=80,
        completion_tokens=20,
        cached_tokens=50,
        context_window=200,
        soft_budget=160,
    )
    no_window = ev.UsageUpdated(
        prompt_tokens=80,
        completion_tokens=20,
        cached_tokens=50,
        context_window=0,
        soft_budget=160,
    )

    assert usage.context_fraction == 0.5
    assert no_window.context_fraction == 0.0


def test_deny_all_refuses_requests():
    approved = asyncio.run(
        ev.DenyAll().ask(
            "Write",
            {"file_path": "important.py"},
            "This operation modifies a file.",
        )
    )

    assert approved is False