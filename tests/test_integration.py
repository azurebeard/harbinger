"""End-to-end integration test using the sample syslog fixture.

Sends every line in ``tests/fixtures/sample_syslog.txt`` through the full
pipeline against a deterministic stub classifier, then renders a profile
report and asserts the report has the expected structure, log_types, and
noise sources.

The classifier here is stubbed (no Ollama dependency) — for a real-model
exercise of the same path see ``tests/integration/test_real_ollama.py``.
"""

from __future__ import annotations

import asyncio
import json
import socket
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import jsonschema
import pytest

from harbinger.accumulator import Accumulator
from harbinger.classifier import Classifier
from harbinger.config import (
    AccumulatorConfig,
    ClassifierConfig,
    Config,
    ListenerConfig,
)
from harbinger.pipeline import run_pipeline
from harbinger.reporter import render, to_json, write_report
from harbinger.schema import PROFILE_SCHEMA_PATH


FIXTURE = Path(__file__).resolve().parent / "fixtures" / "sample_syslog.txt"


def _classify_by_content(message: str) -> dict:
    """Map a parsed message to a deterministic classifier output."""
    m = message.lower()
    if "ssh" in m or "publickey" in m or "ssh2" in m:
        return {"log_type": "ssh-auth", "signal_grade": "high",
                "tier_recommendation": "analytics", "confidence": 0.92}
    if "su:" in m or "su " in m and "failed" in m:
        return {"log_type": "auth", "signal_grade": "high",
                "tier_recommendation": "analytics", "confidence": 0.9}
    if "cron" in m:
        return {"log_type": "cron", "signal_grade": "low",
                "tier_recommendation": "basic", "confidence": 0.9}
    if "sudo" in m:
        return {"log_type": "sudo", "signal_grade": "high",
                "tier_recommendation": "analytics", "confidence": 0.9}
    if "kernel" in m or "syn flooding" in m:
        return {"log_type": "kernel-network", "signal_grade": "high",
                "tier_recommendation": "analytics", "confidence": 0.85}
    if "iptables" in m or "src=" in m:
        return {"log_type": "firewall-deny", "signal_grade": "high",
                "tier_recommendation": "analytics", "confidence": 0.88}
    if "apt" in m or "package" in m or "evntslog" in m:
        return {"log_type": "package-mgmt", "signal_grade": "noise",
                "tier_recommendation": "auxiliary", "confidence": 0.95}
    return {"log_type": "other", "signal_grade": "low",
            "tier_recommendation": "basic", "confidence": 0.5}


def _ollama_response_for(request: httpx.Request) -> httpx.Response:
    """Inspect the chat request body and return a classification matching the last message."""
    body = json.loads(request.content)
    last_user = body["messages"][-1]["content"]
    classification = _classify_by_content(last_user)
    return httpx.Response(
        200,
        json={
            "model": body.get("model", "stub"),
            "message": {"role": "assistant", "content": json.dumps(classification)},
            "done": True,
        },
    )


def _free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _stubbed_classifier() -> Classifier:
    transport = httpx.MockTransport(_ollama_response_for)
    client = httpx.AsyncClient(transport=transport, timeout=5.0)
    return Classifier(client=client)


@pytest.mark.asyncio
async def test_full_pipeline_against_fixture(tmp_path: Path):
    fixture_lines = [
        line for line in FIXTURE.read_text().splitlines() if line.strip()
    ]
    assert len(fixture_lines) >= 5, "fixture file looks empty"

    port = _free_udp_port()
    cfg = Config(
        listener=ListenerConfig(bind="127.0.0.1", port=port, transport="udp"),
        classifier=ClassifierConfig(),
        accumulator=AccumulatorConfig(database=":memory:", window_seconds=300),
    )
    classifier = _stubbed_classifier()
    accumulator = Accumulator(database=":memory:")
    stop = asyncio.Event()

    pipeline = asyncio.create_task(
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

    # Send every fixture line.
    sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        for line in fixture_lines:
            sender.sendto(line.encode(), ("127.0.0.1", port))
    finally:
        sender.close()

    # Wait for the pipeline to drain.
    expected = len(fixture_lines)
    for _ in range(80):
        if accumulator.total_events() >= expected:
            break
        await asyncio.sleep(0.05)

    stop.set()
    metrics = await asyncio.wait_for(pipeline, timeout=10.0)

    assert metrics.events_received >= expected
    assert metrics.events_recorded >= expected

    # Render a profile report covering the run window.
    now = datetime.now(timezone.utc)
    report = render(accumulator, now - timedelta(minutes=10), now + timedelta(seconds=1))
    assert report.total_events >= expected
    assert report.total_sources > 0

    log_types = {s.log_type for s in report.sources}
    assert "ssh-auth" in log_types, f"ssh-auth missing from {log_types}"
    assert "cron" in log_types, f"cron missing from {log_types}"
    assert "sudo" in log_types, f"sudo missing from {log_types}"

    noise_types = {n.log_type for n in report.noise_sources}
    # The fixture contains apt-style 'package-mgmt' noise lines.
    assert "package-mgmt" in noise_types or "cron" in noise_types

    # Validate the JSON output against the public schema.
    schema = json.loads(PROFILE_SCHEMA_PATH.read_text())
    payload = json.loads(to_json(report))
    jsonschema.validate(instance=payload, schema=schema)

    # Smoke-test the file writer end-to-end.
    paths = write_report(report, tmp_path / "out")
    assert paths["json"].exists()
    assert paths["markdown"].exists()
    written_payload = json.loads(paths["json"].read_text())
    jsonschema.validate(instance=written_payload, schema=schema)

    await classifier.aclose()
    accumulator.close()
