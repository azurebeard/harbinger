"""Asyncio-based syslog listener.

Binds UDP and/or TCP on a configurable host:port, accepts events from
upstream syslog forwarders (rsyslog / syslog-ng), parses each line, and
yields ``SyslogEvent`` objects.

v0.1.1 hardening (resolves SEC-L-01, SEC-L-04 from security review):

  - TCP listener rejects connections when ``max_tcp_connections`` are
    already active (no unbounded connection accumulation).
  - ``asyncio.LimitOverrunError`` from oversize lines is caught and the
    handler skips past the offending line rather than killing the
    connection (one bad sender doesn't break the rest).
  - Optional ``TokenBucket`` rate limit per source IP — when a single
    sender exceeds its budget, its events are dropped via the
    ``rate_limit_dropped`` counter; other senders are unaffected.

Observe mode: this listener never forwards, mutates, or back-pressures
the upstream pipeline. The real flow to Sentinel is unaffected.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable
from dataclasses import replace

from .parser import SyslogEvent, parse
from .ratelimit import TokenBucket

log = logging.getLogger(__name__)

# Bound the in-memory backlog so a flood from a misbehaving sender cannot
# exhaust memory. Events past the high-water mark are dropped (best-effort
# observation, not a delivery channel).
_QUEUE_MAX = 10_000


class _ConnectionLimit:
    """Counter-based TCP connection cap. Asyncio is single-threaded, so a
    plain int is atomic enough — no lock required.
    """

    def __init__(self, maxconn: int) -> None:
        self.maxconn = maxconn
        self._active = 0

    def try_acquire(self) -> bool:
        if self._active >= self.maxconn:
            return False
        self._active += 1
        return True

    def release(self) -> None:
        if self._active > 0:
            self._active -= 1

    @property
    def active(self) -> int:
        return self._active


class _UDPProtocol(asyncio.DatagramProtocol):
    def __init__(
        self,
        queue: asyncio.Queue[tuple[str, str]],
        rate_limit: TokenBucket | None,
        on_rate_limit_drop: Callable[[str], None],
    ) -> None:
        self.queue = queue
        self.rate_limit = rate_limit
        self.on_rate_limit_drop = on_rate_limit_drop

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        try:
            text = data.decode("utf-8", errors="replace")
        except Exception:
            log.debug("undecodable UDP datagram from %s", addr[0])
            return
        src = addr[0]
        for line in text.splitlines():
            if not line:
                continue
            if self.rate_limit is not None and not self.rate_limit.consume(src):
                self.on_rate_limit_drop(src)
                continue
            try:
                self.queue.put_nowait((line, src))
            except asyncio.QueueFull:
                log.warning("listener queue full — dropping event from %s", src)
                return


async def _tcp_handler(
    queue: asyncio.Queue[tuple[str, str]],
    conn_limit: _ConnectionLimit,
    rate_limit: TokenBucket | None,
    on_rate_limit_drop: Callable[[str], None],
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
) -> None:
    peer = writer.get_extra_info("peername")
    src = peer[0] if peer else "unknown"

    if not conn_limit.try_acquire():
        log.warning(
            "TCP connection from %s rejected — at capacity (%d active)",
            src,
            conn_limit.active,
        )
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        return

    try:
        while True:
            try:
                line = await reader.readline()
            except ValueError:
                # asyncio.StreamReader.readline() raises ValueError when a
                # line exceeds its 64 KB buffer limit (it re-raises the
                # underlying LimitOverrunError as ValueError after draining
                # the buffer past the offending bytes). Log and continue —
                # the connection is fine, we just skip the oversize line.
                log.warning(
                    "syslog line from %s exceeded the 64 KB buffer limit; "
                    "line skipped, connection kept open",
                    src,
                )
                continue
            except ConnectionResetError:
                break

            if not line:
                break
            decoded = line.decode("utf-8", errors="replace").rstrip("\r\n")
            if not decoded:
                continue
            if rate_limit is not None and not rate_limit.consume(src):
                on_rate_limit_drop(src)
                continue
            try:
                queue.put_nowait((decoded, src))
            except asyncio.QueueFull:
                log.warning("listener queue full — dropping event from %s", src)
    except asyncio.IncompleteReadError:
        pass
    finally:
        conn_limit.release()
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass


async def listen(
    host: str = "127.0.0.1",
    port: int = 1514,
    transport: str = "udp",
    *,
    max_tcp_connections: int = 256,
    rate_limit: TokenBucket | None = None,
    on_rate_limit_drop: Callable[[str], None] | None = None,
    multiline_join_window_seconds: float = 0.0,
    max_pending_multiline_sources: int = 1000,
    drop_programnames: list[str] | None = None,
) -> AsyncIterator[SyslogEvent]:
    """Yield parsed ``SyslogEvent`` objects from a syslog listener.

    Args:
        host: Bind address. Defaults to loopback. Use ``0.0.0.0`` only when
            intentionally accepting events from remote hosts.
        port: Bind port. Defaults to 1514 (unprivileged); use 514 only as root.
        transport: ``"udp"``, ``"tcp"``, or ``"both"``.
        max_tcp_connections: Maximum simultaneous TCP connections; further
            attempts are accepted at the kernel level then closed immediately.
        rate_limit: Optional per-source rate limiter. Events from a source
            whose budget is exhausted are dropped via ``on_rate_limit_drop``
            and never reach the queue.
        on_rate_limit_drop: Callback invoked with the source IP each time
            an event is dropped by the rate limiter.
        multiline_join_window_seconds: When > 0, lines starting with
            whitespace are joined to the most recent non-continuation event
            from the same source. Each event is held for at most this many
            seconds before being yielded — that's the latency the join
            introduces. Default 0 (disabled).
        drop_programnames: Events whose parsed ``app_name`` (the syslog
            TAG / RFC 5424 APP-NAME) matches any entry are silently
            dropped before yielding. Defensive fallback against the
            Harbinger -> Ollama -> rsyslog -> Harbinger feedback loop
            when an operator bypasses the rsyslog-level filter. None or
            empty disables the check.
    """
    if transport not in ("udp", "tcp", "both"):
        raise ValueError(f"transport must be udp/tcp/both, got {transport!r}")
    if max_tcp_connections <= 0:
        raise ValueError(f"max_tcp_connections must be > 0, got {max_tcp_connections}")
    if multiline_join_window_seconds < 0:
        raise ValueError(
            f"multiline_join_window_seconds must be >= 0, got {multiline_join_window_seconds}"
        )

    queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue(maxsize=_QUEUE_MAX)
    loop = asyncio.get_running_loop()
    closers: list = []
    on_drop = on_rate_limit_drop or (lambda _src: None)
    conn_limit = _ConnectionLimit(max_tcp_connections)
    drop_set: frozenset[str] = frozenset(drop_programnames or ())

    if transport in ("udp", "both"):
        udp_transport, _ = await loop.create_datagram_endpoint(
            lambda: _UDPProtocol(queue, rate_limit, on_drop),
            local_addr=(host, port),
        )
        closers.append(udp_transport.close)
        log.info("UDP syslog listener bound to %s:%d", host, port)

    if transport in ("tcp", "both"):
        server = await asyncio.start_server(
            lambda r, w: _tcp_handler(queue, conn_limit, rate_limit, on_drop, r, w),
            host=host,
            port=port,
        )
        closers.append(server.close)
        log.info(
            "TCP syslog listener bound to %s:%d (max_connections=%d)",
            host,
            port,
            max_tcp_connections,
        )

    if multiline_join_window_seconds <= 0:
        # Fast path: no buffering, no per-source state, no extra latency.
        try:
            while True:
                line, src_ip = await queue.get()
                event = parse(line)
                if event.hostname is None:
                    event = replace(event, hostname=src_ip)
                if drop_set and event.app_name in drop_set:
                    continue
                yield event
        finally:
            for close in closers:
                close()
        return

    # Multiline-join path: keep a per-source pending event. A new line that
    # starts with whitespace is joined into the pending event's message; any
    # other line flushes the pending event and starts a new one. A periodic
    # timeout flushes events that have sat idle too long.
    #
    # OrderedDict gives us O(1) LRU eviction: each access moves the entry
    # to the end, and the *front* of the dict is always the least-recently
    # touched source — what we evict when we exceed the cap.
    if max_pending_multiline_sources <= 0:
        raise ValueError(
            f"max_pending_multiline_sources must be > 0, got {max_pending_multiline_sources}"
        )
    pending: OrderedDict[str, SyslogEvent] = OrderedDict()
    pending_at: dict[str, float] = {}
    poll_timeout = max(0.05, min(multiline_join_window_seconds / 2, 1.0))

    try:
        while True:
            try:
                line, src_ip = await asyncio.wait_for(queue.get(), timeout=poll_timeout)
                got_line = True
            except asyncio.TimeoutError:
                got_line = False
                line = ""
                src_ip = ""

            if got_line:
                is_continuation = bool(line) and line[0] in (" ", "\t")
                if is_continuation and src_ip in pending:
                    prev = pending[src_ip]
                    new_msg = (prev.message or "") + "\n" + line.strip()
                    # Keep raw in sync so the accumulator's byte-count
                    # reflects the full joined event, not just the first line.
                    new_raw = (prev.raw or "") + "\n" + line
                    pending[src_ip] = replace(prev, message=new_msg, raw=new_raw)
                    pending.move_to_end(src_ip)
                    pending_at[src_ip] = time.monotonic()
                else:
                    # Flush previous pending for THIS source.
                    if src_ip in pending:
                        flushed = pending.pop(src_ip)
                        pending_at.pop(src_ip, None)
                        yield flushed
                    # Enforce the LRU cap: evict the oldest entry first.
                    while len(pending) >= max_pending_multiline_sources:
                        evicted_src, evicted_ev = pending.popitem(last=False)
                        pending_at.pop(evicted_src, None)
                        log.warning(
                            "multiline pending cap (%d) reached — evicting %s",
                            max_pending_multiline_sources,
                            evicted_src,
                        )
                        yield evicted_ev
                    event = parse(line)
                    if event.hostname is None:
                        event = replace(event, hostname=src_ip)
                    if drop_set and event.app_name in drop_set:
                        # Drop at the listener; do not enter the multiline state
                        # machine. See docstring for the continuation-line caveat.
                        continue
                    pending[src_ip] = event
                    pending_at[src_ip] = time.monotonic()

            # Flush stale pending regardless of whether we got a line —
            # keeps the last event in a session from sitting forever.
            now = time.monotonic()
            stale_srcs = [
                s for s, t in pending_at.items()
                if now - t >= multiline_join_window_seconds
            ]
            for s in stale_srcs:
                yield pending.pop(s)
                pending_at.pop(s, None)
    finally:
        # Flush whatever is left so observers see every event we held.
        for s in list(pending.keys()):
            try:
                yield pending.pop(s)
            except Exception:
                pass
        for close in closers:
            close()
