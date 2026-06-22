"""End-to-end smoke test: send a UDP datagram and confirm the listener parses it."""

from __future__ import annotations

import asyncio
import socket

import pytest

from harbinger.listener import listen


@pytest.mark.asyncio
async def test_udp_listener_receives_and_parses_event():
    # Bind on an OS-assigned free port to avoid colliding with anything else.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    async def collect_one():
        async for event in listen(host="127.0.0.1", port=port, transport="udp"):
            return event
        return None

    task = asyncio.create_task(collect_one())

    # Give the listener a moment to bind.
    await asyncio.sleep(0.1)

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.sendto(
            b"<34>Oct 11 22:14:15 testhost sshd: failed password",
            ("127.0.0.1", port),
        )
    finally:
        sock.close()

    event = await asyncio.wait_for(task, timeout=2.0)
    assert event is not None
    assert event.rfc == "3164"
    assert event.facility == "auth"
    assert event.severity == "critical"
    assert event.hostname == "testhost"
    assert "sshd" in event.message


def _free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.asyncio
async def test_drop_programnames_filters_in_fast_path():
    """Events whose app_name is in drop_programnames must not be yielded.

    Defensive belt-and-braces for the Harbinger -> Ollama feedback loop when
    an operator bypasses the rsyslog-level filter.
    """
    port = _free_udp_port()
    received: list = []

    async def consumer():
        async for ev in listen(
            host="127.0.0.1",
            port=port,
            transport="udp",
            drop_programnames=["ollama", "harbinger"],
        ):
            received.append(ev)

    task = asyncio.create_task(consumer())
    await asyncio.sleep(0.1)

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        # Should be dropped.
        sock.sendto(
            b'<14>Oct 11 22:14:15 host01 ollama[1701]: [GIN] POST "/api/chat" 200',
            ("127.0.0.1", port),
        )
        sock.sendto(
            b"<14>Oct 11 22:14:15 host01 harbinger[42]: pipeline metrics ...",
            ("127.0.0.1", port),
        )
        # Should pass through.
        sock.sendto(
            b"<34>Oct 11 22:14:15 host01 sshd[99]: Failed password for root",
            ("127.0.0.1", port),
        )
    finally:
        sock.close()

    # Give the listener time to process all three datagrams.
    await asyncio.sleep(0.3)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass

    assert len(received) == 1, f"expected only sshd through, got {[e.app_name for e in received]!r}"
    assert received[0].app_name == "sshd"


@pytest.mark.asyncio
async def test_drop_programnames_empty_default_is_passthrough():
    """The default empty drop_programnames list must not filter anything."""
    port = _free_udp_port()
    received: list = []

    async def consumer():
        async for ev in listen(host="127.0.0.1", port=port, transport="udp"):
            received.append(ev)

    task = asyncio.create_task(consumer())
    await asyncio.sleep(0.1)

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.sendto(
            b"<14>Oct 11 22:14:15 host01 ollama[1701]: should not be filtered",
            ("127.0.0.1", port),
        )
    finally:
        sock.close()

    await asyncio.sleep(0.2)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass

    assert len(received) == 1
    assert received[0].app_name == "ollama"


@pytest.mark.asyncio
async def test_drop_programnames_filters_in_multiline_path():
    """The filter also applies in multiline-join mode."""
    port = _free_udp_port()
    received: list = []

    async def consumer():
        async for ev in listen(
            host="127.0.0.1",
            port=port,
            transport="udp",
            multiline_join_window_seconds=0.2,
            drop_programnames=["ollama"],
        ):
            received.append(ev)

    task = asyncio.create_task(consumer())
    await asyncio.sleep(0.1)

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.sendto(
            b"<14>Oct 11 22:14:15 host01 ollama[1701]: filtered first line",
            ("127.0.0.1", port),
        )
        sock.sendto(
            b"<34>Oct 11 22:14:15 host01 sshd[99]: first sshd line",
            ("127.0.0.1", port),
        )
    finally:
        sock.close()

    # Wait past the join window so pending events get flushed.
    await asyncio.sleep(0.5)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass

    app_names = [e.app_name for e in received]
    assert "ollama" not in app_names, f"ollama leaked through multiline path: {app_names!r}"
    assert "sshd" in app_names
