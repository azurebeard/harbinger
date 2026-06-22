"""v0.1.1 hardening tests — TCP cap, LimitOverrunError handling, rate limit, cache key."""

from __future__ import annotations

import asyncio
import socket

import httpx
import pytest

from harbinger.classifier import Classifier
from harbinger.listener import _ConnectionLimit, listen
from harbinger.parser import parse
from harbinger.ratelimit import TokenBucket


def _free_port(kind: str = "tcp") -> int:
    sock_type = socket.SOCK_STREAM if kind == "tcp" else socket.SOCK_DGRAM
    with socket.socket(socket.AF_INET, sock_type) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# --- _ConnectionLimit ------------------------------------------------------


def test_connection_limit_acquires_up_to_max():
    limit = _ConnectionLimit(maxconn=3)
    assert limit.try_acquire() is True
    assert limit.try_acquire() is True
    assert limit.try_acquire() is True
    assert limit.try_acquire() is False
    assert limit.active == 3


def test_connection_limit_release_reopens_slot():
    limit = _ConnectionLimit(maxconn=2)
    limit.try_acquire()
    limit.try_acquire()
    assert limit.try_acquire() is False
    limit.release()
    assert limit.try_acquire() is True


# --- TCP connection cap end-to-end ----------------------------------------


@pytest.mark.asyncio
async def test_tcp_listener_rejects_excess_connections():
    port = _free_port("tcp")
    cap = 2
    received: list[tuple[str, str]] = []

    async def consume():
        async for event in listen(
            host="127.0.0.1",
            port=port,
            transport="tcp",
            max_tcp_connections=cap,
        ):
            received.append((event.hostname or "", event.message or ""))

    consumer = asyncio.create_task(consume())
    await asyncio.sleep(0.2)

    # Open cap+2 connections concurrently; cap should accept, the rest get
    # closed almost immediately.
    sockets: list[socket.socket] = []
    try:
        for _ in range(cap + 2):
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.connect(("127.0.0.1", port))
            sockets.append(s)

        # Settle.
        await asyncio.sleep(0.2)

        accepted_count = 0
        rejected_count = 0
        for s in sockets:
            try:
                s.send(b"<34>Oct 11 22:14:15 host01 sshd: cap-test\n")
                # If the connection was rejected the kernel will report
                # broken pipe / closed peer on the next read.
                s.settimeout(0.2)
                try:
                    data = s.recv(64)
                    # Server doesn't write back, so b"" means the peer closed it.
                    if data == b"":
                        rejected_count += 1
                    else:
                        accepted_count += 1
                except socket.timeout:
                    accepted_count += 1
                except (ConnectionResetError, BrokenPipeError):
                    rejected_count += 1
            except (BrokenPipeError, ConnectionResetError, OSError):
                rejected_count += 1
        assert accepted_count <= cap
        assert rejected_count >= 1
    finally:
        for s in sockets:
            try:
                s.close()
            except Exception:
                pass
        consumer.cancel()
        try:
            await consumer
        except asyncio.CancelledError:
            pass


# --- LimitOverrunError handling -------------------------------------------


@pytest.mark.asyncio
async def test_tcp_listener_skips_oversize_line_and_continues():
    """An oversize line must not kill the connection — the next valid line still arrives."""
    port = _free_port("tcp")
    received: list[str] = []

    async def consume():
        async for event in listen(host="127.0.0.1", port=port, transport="tcp"):
            received.append(event.message or "")

    consumer = asyncio.create_task(consume())
    await asyncio.sleep(0.2)

    sender = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sender.connect(("127.0.0.1", port))
    try:
        # asyncio default StreamReader limit is 64 KB. Send a 100 KB line
        # with no newline, then a normal one to prove the connection
        # survived.
        oversize = b"<34>Oct 11 22:14:15 host01 app: " + b"X" * 100_000 + b"\n"
        sender.sendall(oversize)
        normal = b"<34>Oct 11 22:14:15 host01 app: short message\n"
        sender.sendall(normal)
        # Allow the listener to drain.
        for _ in range(40):
            if any("short message" in m for m in received):
                break
            await asyncio.sleep(0.05)
    finally:
        sender.close()
        consumer.cancel()
        try:
            await consumer
        except asyncio.CancelledError:
            pass

    # The oversize line is skipped, but the normal one must come through.
    assert any("short message" in m for m in received), \
        f"normal line lost after oversize line: received={received}"


# --- per-source rate limit -------------------------------------------------


@pytest.mark.asyncio
async def test_udp_listener_rate_limits_a_single_source():
    port = _free_port("udp")
    drops: list[str] = []
    # Tiny budget — 5 events burst, no refill within the test window.
    rate_limit = TokenBucket(rate=0.001, burst=5.0)
    received: list[str] = []

    async def consume():
        async for event in listen(
            host="127.0.0.1",
            port=port,
            transport="udp",
            rate_limit=rate_limit,
            on_rate_limit_drop=lambda src: drops.append(src),
        ):
            received.append(event.message or "")

    consumer = asyncio.create_task(consume())
    await asyncio.sleep(0.2)

    sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        for i in range(20):
            sender.sendto(
                f"<34>Oct 11 22:14:15 host01 sshd: event {i}\n".encode(),
                ("127.0.0.1", port),
            )
        await asyncio.sleep(0.5)
    finally:
        sender.close()
        consumer.cancel()
        try:
            await consumer
        except asyncio.CancelledError:
            pass

    # 5 should pass (the burst), the rest should drop.
    assert len(received) <= 6  # tolerance for UDP loss
    assert len(drops) >= 10, f"expected ≥10 drops, got {len(drops)} (received={len(received)})"


# --- classifier cache key --------------------------------------------------


def _ollama_response(content_obj: dict) -> httpx.Response:
    import json as _json
    return httpx.Response(
        200,
        json={"model": "stub", "message": {"role": "assistant", "content": _json.dumps(content_obj)}, "done": True},
    )


@pytest.mark.asyncio
async def test_classifier_distinguishes_events_with_same_80char_prefix():
    """SEC-L-03: messages that share the first 80 chars must NOT collapse to one cache entry.

    Pre-v0.1.1 the cache key used ``message[:80]``, so two events whose
    *parsed message bodies* shared the first 80 chars (common for SSH
    failures from different IPs once the message body is long enough)
    collapsed into a single classification. v0.1.1 hashes the full body,
    so distinct events stay distinct.
    """
    call_count = 0

    def handler(_request):
        nonlocal call_count
        call_count += 1
        return _ollama_response({
            "log_type": "ssh-auth", "signal_grade": "high",
            "tier_recommendation": "analytics", "confidence": 0.9,
        })

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport, timeout=2.0)
    classifier = Classifier(client=client)
    try:
        # Build messages whose first 80 *parsed-body* chars are identical
        # but whose tails differ. The parser strips PRI/timestamp/host so
        # the body starts with "sshd: ".
        common_pad = "X" * 100  # ensures the first 80 body-chars coincide
        line_a = f"<34>Oct 11 22:14:15 host01 sshd: Failed {common_pad} from 198.51.100.1"
        line_b = f"<34>Oct 11 22:14:15 host01 sshd: Failed {common_pad} from 198.51.100.99"

        ev_a = parse(line_a)
        ev_b = parse(line_b)
        assert ev_a.message[:80] == ev_b.message[:80], "fixture sanity check"
        assert ev_a.message != ev_b.message

        await classifier.classify(ev_a)
        await classifier.classify(ev_b)
        # Both events must have hit the model (no cache merging).
        assert call_count == 2
    finally:
        await classifier.aclose()


@pytest.mark.asyncio
async def test_classifier_cache_still_dedupes_true_repeats():
    call_count = 0

    def handler(_request):
        nonlocal call_count
        call_count += 1
        return _ollama_response({
            "log_type": "ssh-auth", "signal_grade": "high",
            "tier_recommendation": "analytics", "confidence": 0.9,
        })

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport, timeout=2.0)
    classifier = Classifier(client=client)
    try:
        line = "<34>Oct 11 22:14:15 host01 sshd: Failed password for root"
        await classifier.classify(parse(line))
        await classifier.classify(parse(line))
        await classifier.classify(parse(line))
        assert call_count == 1  # exact-message repeats still cache-hit
    finally:
        await classifier.aclose()
