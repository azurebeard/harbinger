"""Observe-mode pipeline: listener → classifier workers → accumulator.

Three stages connected by bounded asyncio queues. Each queue drops on
overflow rather than blocking — observation must never back-pressure
the upstream syslog forwarder. Drop counters surface in the heartbeat.

Shutdown is two-phase: SIGINT/SIGTERM sets a stop event, the listener
exits, and downstream workers drain their queues with a bounded
timeout before being cancelled. The accumulator is always closed last
so no in-flight events are lost.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import signal
import statistics
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from .accumulator import Accumulator
from .classifier import Classifier
from .config import Config
from .listener import listen
from .parser import SyslogEvent
from .ratelimit import TokenBucket

log = logging.getLogger(__name__)

_QUEUE_CAPACITY = 10_000
_LATENCY_WINDOW = 1024
_DRAIN_TIMEOUT_SECONDS = 5.0


@dataclass
class PipelineMetrics:
    events_received: int = 0
    events_classified: int = 0
    events_recorded: int = 0
    drops_classifier_queue: int = 0
    drops_accumulator_queue: int = 0
    drops_rate_limit: int = 0
    _latencies_ms: deque[float] = field(default_factory=lambda: deque(maxlen=_LATENCY_WINDOW))

    def observe_latency(self, latency_ms: float) -> None:
        self._latencies_ms.append(latency_ms)

    def on_rate_limit_drop(self, _src: str) -> None:
        self.drops_rate_limit += 1

    def snapshot(self, parsed_q_depth: int, classified_q_depth: int) -> dict:
        if self._latencies_ms:
            sorted_lat = sorted(self._latencies_ms)
            p50 = statistics.median(sorted_lat)
            p95_idx = max(0, int(len(sorted_lat) * 0.95) - 1)
            p95 = sorted_lat[p95_idx]
        else:
            p50 = p95 = 0.0
        return {
            "events_received": self.events_received,
            "events_classified": self.events_classified,
            "events_recorded": self.events_recorded,
            "drops_classifier_q": self.drops_classifier_queue,
            "drops_accumulator_q": self.drops_accumulator_queue,
            "drops_rate_limit": self.drops_rate_limit,
            "classifier_p50_ms": round(p50, 1),
            "classifier_p95_ms": round(p95, 1),
            "parsed_q_depth": parsed_q_depth,
            "classified_q_depth": classified_q_depth,
        }


async def run_pipeline(
    cfg: Config,
    classifier: Classifier,
    accumulator: Accumulator,
    *,
    echo_events: bool = False,
    heartbeat_seconds: float = 30.0,
    worker_count: int = 2,
    stop_event: asyncio.Event | None = None,
    install_signal_handlers: bool = True,
) -> PipelineMetrics:
    """Run the observe-mode pipeline until ``stop_event`` is set or a signal arrives.

    Returns the final metrics snapshot.
    """
    parsed_q: asyncio.Queue[SyslogEvent] = asyncio.Queue(maxsize=_QUEUE_CAPACITY)
    classified_q: asyncio.Queue[tuple[SyslogEvent, object]] = asyncio.Queue(
        maxsize=_QUEUE_CAPACITY
    )
    metrics = PipelineMetrics()
    stop = stop_event or asyncio.Event()

    if install_signal_handlers:
        _install_signal_handlers(stop)

    rate_limit: TokenBucket | None = None
    if cfg.listener.rate_limit_per_source > 0:
        rate_limit = TokenBucket(
            rate=cfg.listener.rate_limit_per_source,
            burst=cfg.listener.rate_limit_burst,
        )

    async def listener_task() -> None:
        try:
            async for event in listen(
                host=cfg.listener.bind,
                port=cfg.listener.port,
                transport=cfg.listener.transport,
                max_tcp_connections=cfg.listener.max_tcp_connections,
                rate_limit=rate_limit,
                on_rate_limit_drop=metrics.on_rate_limit_drop,
                multiline_join_window_seconds=cfg.listener.multiline_join_window_seconds,
                max_pending_multiline_sources=cfg.listener.max_pending_multiline_sources,
                drop_programnames=cfg.listener.drop_programnames,
            ):
                if stop.is_set():
                    break
                metrics.events_received += 1
                if echo_events:
                    sys.stdout.write(_event_json(event) + "\n")
                    sys.stdout.flush()
                try:
                    parsed_q.put_nowait(event)
                except asyncio.QueueFull:
                    metrics.drops_classifier_queue += 1
        except asyncio.CancelledError:
            pass

    async def classifier_worker(worker_id: int) -> None:
        try:
            while not stop.is_set() or not parsed_q.empty():
                try:
                    event = await asyncio.wait_for(parsed_q.get(), timeout=0.5)
                except asyncio.TimeoutError:
                    continue
                t0 = time.monotonic()
                classification = await classifier.classify(event)
                metrics.observe_latency((time.monotonic() - t0) * 1000)
                metrics.events_classified += 1
                try:
                    classified_q.put_nowait((event, classification))
                except asyncio.QueueFull:
                    metrics.drops_accumulator_queue += 1
        except asyncio.CancelledError:
            pass

    async def accumulator_task() -> None:
        try:
            while not stop.is_set() or not classified_q.empty():
                try:
                    event, classification = await asyncio.wait_for(
                        classified_q.get(), timeout=0.5
                    )
                except asyncio.TimeoutError:
                    continue
                accumulator.record(event, classification)
                metrics.events_recorded += 1
        except asyncio.CancelledError:
            pass

    async def heartbeat_task() -> None:
        try:
            while not stop.is_set():
                await asyncio.sleep(heartbeat_seconds)
                snap = metrics.snapshot(parsed_q.qsize(), classified_q.qsize())
                log.info("pipeline %s", snap)
        except asyncio.CancelledError:
            pass

    listener_t = asyncio.create_task(listener_task(), name="harbinger-listener")
    classifier_ts = [
        asyncio.create_task(classifier_worker(i), name=f"harbinger-classifier-{i}")
        for i in range(worker_count)
    ]
    accumulator_t = asyncio.create_task(accumulator_task(), name="harbinger-accumulator")
    heartbeat_t = asyncio.create_task(heartbeat_task(), name="harbinger-heartbeat")

    try:
        await stop.wait()
    finally:
        # Phase 1: stop listener, give downstream a window to drain.
        listener_t.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await listener_t

        # Phase 2: wait for classifier and accumulator to drain remaining
        # queue contents, bounded by _DRAIN_TIMEOUT_SECONDS so a stalled
        # downstream cannot wedge shutdown.
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(
                asyncio.gather(*classifier_ts, return_exceptions=True),
                timeout=_DRAIN_TIMEOUT_SECONDS,
            )
        for t in classifier_ts:
            if not t.done():
                t.cancel()

        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(accumulator_t, timeout=_DRAIN_TIMEOUT_SECONDS)
        if not accumulator_t.done():
            accumulator_t.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await accumulator_t

        heartbeat_t.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await heartbeat_t

    return metrics


def _install_signal_handlers(stop: asyncio.Event) -> None:
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            # Windows event loops do not support add_signal_handler.
            pass


def _event_json(event: SyslogEvent) -> str:
    record = {
        "rfc": event.rfc,
        "facility": event.facility,
        "severity": event.severity,
        "timestamp": event.timestamp.isoformat() if event.timestamp else None,
        "hostname": event.hostname,
        "app_name": event.app_name,
        "message": event.message,
    }
    return json.dumps(record, default=str)


def ensure_database_dir(database_path: str) -> None:
    """Create the parent directory for an on-disk SQLite database if it doesn't exist."""
    if database_path == ":memory:":
        return
    parent = Path(database_path).parent
    if parent and not parent.exists():
        parent.mkdir(parents=True, exist_ok=True)
