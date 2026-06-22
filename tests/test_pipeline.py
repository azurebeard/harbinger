"""End-to-end pipeline test: listener → stub classifier → accumulator."""

from __future__ import annotations

import asyncio
import json
import socket

import httpx
import pytest

from harbinger.accumulator import Accumulator
from harbinger.classifier import Classifier
from harbinger.config import (
    AccumulatorConfig,
    ClassifierConfig,
    Config,
    ListenerConfig,
)
from harbinger.pipeline import PipelineMetrics, run_pipeline


def _free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _stub_classifier(grade: str = "high") -> Classifier:
    body = {
        "log_type": "ssh-auth",
        "signal_grade": grade,
        "tier_recommendation": "analytics",
        "confidence": 0.9,
    }
    response = httpx.Response(
        200,
        json={"model": "stub", "message": {"role": "assistant", "content": json.dumps(body)}, "done": True},
    )

    def handler(_request):
        return response

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport, timeout=2.0)
    return Classifier(client=client)


@pytest.mark.asyncio
async def test_pipeline_records_events_end_to_end():
    port = _free_udp_port()
    cfg = Config(
        listener=ListenerConfig(bind="127.0.0.1", port=port, transport="udp"),
        classifier=ClassifierConfig(),
        accumulator=AccumulatorConfig(database=":memory:"),
    )
    classifier = _stub_classifier()
    accumulator = Accumulator(database=":memory:", clock=lambda: 1700000000)
    stop = asyncio.Event()

    pipeline_task = asyncio.create_task(
        run_pipeline(
            cfg,
            classifier,
            accumulator,
            echo_events=False,
            heartbeat_seconds=999.0,  # disable heartbeat for the test
            worker_count=1,
            stop_event=stop,
            install_signal_handlers=False,
        )
    )

    # Let listener bind.
    await asyncio.sleep(0.2)

    # Send 5 syslog events.
    sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        for _ in range(5):
            sender.sendto(
                b"<34>Oct 11 22:14:15 testhost sshd: failed password",
                ("127.0.0.1", port),
            )
    finally:
        sender.close()

    # Give the pipeline time to drain.
    for _ in range(50):
        if accumulator.total_events() >= 5:
            break
        await asyncio.sleep(0.05)

    stop.set()
    metrics = await asyncio.wait_for(pipeline_task, timeout=10.0)

    assert metrics.events_received >= 5
    assert metrics.events_recorded >= 5
    assert accumulator.total_events() >= 5

    await classifier.aclose()
    accumulator.close()


@pytest.mark.asyncio
async def test_pipeline_signal_grade_propagates_to_accumulator():
    port = _free_udp_port()
    cfg = Config(
        listener=ListenerConfig(bind="127.0.0.1", port=port, transport="udp"),
        accumulator=AccumulatorConfig(database=":memory:"),
    )
    classifier = _stub_classifier(grade="noise")
    accumulator = Accumulator(database=":memory:", clock=lambda: 1700000000)
    stop = asyncio.Event()

    pipeline_task = asyncio.create_task(
        run_pipeline(
            cfg,
            classifier,
            accumulator,
            heartbeat_seconds=999.0,
            worker_count=1,
            stop_event=stop,
            install_signal_handlers=False,
        )
    )
    await asyncio.sleep(0.2)

    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.sendto(b"<14>Oct 11 22:14:15 host01 apt: routine update", ("127.0.0.1", port))
    finally:
        s.close()

    for _ in range(50):
        if accumulator.total_events() >= 1:
            break
        await asyncio.sleep(0.05)

    stop.set()
    await asyncio.wait_for(pipeline_task, timeout=10.0)

    rows = list(accumulator.query_period(0, 2_000_000_000))
    assert len(rows) == 1
    assert rows[0].signal_grade_histogram == {"noise": 1}

    await classifier.aclose()
    accumulator.close()


def test_metrics_snapshot_basic():
    m = PipelineMetrics()
    snap = m.snapshot(0, 0)
    assert snap["events_received"] == 0
    assert snap["classifier_p50_ms"] == 0.0

    m.events_received = 100
    m.events_classified = 95
    m.events_recorded = 95
    m.observe_latency(10.0)
    m.observe_latency(20.0)
    m.observe_latency(30.0)
    snap = m.snapshot(3, 1)
    assert snap["events_received"] == 100
    assert snap["classifier_p50_ms"] == 20.0
    assert snap["parsed_q_depth"] == 3
    assert snap["classified_q_depth"] == 1
