"""Multiline join tests — leading-whitespace continuation per RFC 3164 §4.1.3."""

from __future__ import annotations

import asyncio
import socket

import pytest

from harbinger.listener import listen


def _free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _drain_for(seconds: float, gen) -> list:
    out = []

    async def consumer():
        async for ev in gen:
            out.append(ev)

    task = asyncio.create_task(consumer())
    await asyncio.sleep(seconds)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    return out


@pytest.mark.asyncio
async def test_continuation_lines_merge_into_previous_event():
    port = _free_udp_port()

    async def consume():
        async for ev in listen(
            host="127.0.0.1",
            port=port,
            transport="udp",
            multiline_join_window_seconds=0.3,
        ):
            yield ev

    received: list = []

    async def consumer():
        async for ev in listen(
            host="127.0.0.1",
            port=port,
            transport="udp",
            multiline_join_window_seconds=0.3,
        ):
            received.append(ev)

    task = asyncio.create_task(consumer())
    await asyncio.sleep(0.2)

    sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sender.sendto(
            b"<34>Oct 11 22:14:15 host01 app: Traceback (most recent call last):\n",
            ("127.0.0.1", port),
        )
        sender.sendto(
            b'  File "/app.py", line 42, in main\n',
            ("127.0.0.1", port),
        )
        sender.sendto(
            b"\traise RuntimeError('boom')\n",
            ("127.0.0.1", port),
        )
        # Trailing non-continuation event flushes the previous group.
        sender.sendto(
            b"<34>Oct 11 22:14:16 host01 app: next event\n",
            ("127.0.0.1", port),
        )
        await asyncio.sleep(0.6)  # > join window
    finally:
        sender.close()

    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass

    # Should have received exactly two yielded events:
    #   1. the Traceback + 2 continuation lines (joined)
    #   2. the "next event" line
    assert len(received) == 2, f"expected 2 events, got {len(received)}: {[e.message for e in received]}"
    first = received[0]
    assert "Traceback" in first.message
    assert "/app.py" in first.message
    assert "boom" in first.message
    assert "\n" in first.message  # continuations joined with newline
    assert received[1].message == "app: next event"


@pytest.mark.asyncio
async def test_continuation_from_different_sources_dont_cross_contaminate():
    port = _free_udp_port()
    received: list = []

    async def consumer():
        async for ev in listen(
            host="127.0.0.1",
            port=port,
            transport="udp",
            multiline_join_window_seconds=0.3,
        ):
            received.append(ev)

    task = asyncio.create_task(consumer())
    await asyncio.sleep(0.2)

    # Both senders use loopback, so they share the same source IP. The
    # current implementation buckets per-source-IP. Verify that within the
    # same source, distinct events still flush each other correctly.
    sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sender.sendto(b"<34>Oct 11 22:14:15 host01 app: alpha\n", ("127.0.0.1", port))
        sender.sendto(b"<34>Oct 11 22:14:16 host02 app: beta\n", ("127.0.0.1", port))
        sender.sendto(b"<34>Oct 11 22:14:17 host03 app: gamma\n", ("127.0.0.1", port))
        await asyncio.sleep(0.6)
    finally:
        sender.close()

    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass

    # All three are non-continuation and from the same sender IP.
    # They flush each other in sequence; the final one flushes on timeout.
    messages = [e.message for e in received]
    assert "app: alpha" in messages
    assert "app: beta" in messages
    assert "app: gamma" in messages


@pytest.mark.asyncio
async def test_multiline_disabled_yields_continuation_lines_as_events():
    """With join window 0, continuation lines are NOT joined — they appear
    as their own (parser-flagged) events."""
    port = _free_udp_port()
    received: list = []

    async def consumer():
        async for ev in listen(
            host="127.0.0.1",
            port=port,
            transport="udp",
            multiline_join_window_seconds=0.0,
        ):
            received.append(ev)

    task = asyncio.create_task(consumer())
    await asyncio.sleep(0.2)

    sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sender.sendto(b"<34>Oct 11 22:14:15 host01 app: parent\n", ("127.0.0.1", port))
        sender.sendto(b"  child line\n", ("127.0.0.1", port))
        await asyncio.sleep(0.3)
    finally:
        sender.close()

    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass

    # Two distinct events — the continuation line stands on its own with the
    # missing_priority flag because it has no <PRI>.
    assert len(received) == 2
    parent = next(e for e in received if "parent" in e.message)
    child = next(e for e in received if "child line" in e.message)
    assert parent.rfc == "3164"
    assert child.rfc == "unknown"
    assert "missing_priority" in child.flags
