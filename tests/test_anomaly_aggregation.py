"""v0.4 — anomaly flag propagation from parser → accumulator → reporter."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import jsonschema

from harbinger.accumulator import Accumulator
from harbinger.classifier import Classification
from harbinger.parser import parse
from harbinger.reporter import render, to_json
from harbinger.schema import PROFILE_SCHEMA_PATH


def _classify() -> Classification:
    return Classification("ssh-auth", "high", "analytics", 0.9)


def test_oversized_message_flag_aggregates_into_report():
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        big = "x" * 9000  # > 8 KiB threshold → oversized_message
        for _ in range(3):
            acc.record(parse(f"<34>1 2026-05-06T10:00:00Z host01 app - - {big}"), _classify())
        report = render(
            acc,
            datetime.fromtimestamp(1700000000 - 60, tz=timezone.utc),
            datetime.fromtimestamp(1700000000 + 60, tz=timezone.utc),
        )
        assert report.anomalies == {"oversized_message": 3}
        assert len(report.sources) == 1
        assert report.sources[0].flags == {"oversized_message": 3}
    finally:
        acc.close()


def test_multiple_anomaly_flags_aggregate_independently():
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        # Each event gets its own flag.
        acc.record(parse("garbage with no priority"), _classify())  # missing_priority
        acc.record(parse("<13>random garbage"), _classify())  # unknown_format
        acc.record(parse("<34>1 2026-05-06T10:00:00Z host app - - " + "x" * 9000), _classify())  # oversized
        report = render(
            acc,
            datetime.fromtimestamp(1700000000 - 60, tz=timezone.utc),
            datetime.fromtimestamp(1700000000 + 60, tz=timezone.utc),
        )
        # Top-level aggregate covers all three.
        assert report.anomalies == {
            "missing_priority": 1,
            "unknown_format": 1,
            "oversized_message": 1,
        }
    finally:
        acc.close()


def test_clean_events_produce_empty_anomalies():
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        for _ in range(5):
            acc.record(
                parse("<34>Oct 11 22:14:15 host01 sshd: Failed password"),
                _classify(),
            )
        report = render(
            acc,
            datetime.fromtimestamp(1700000000 - 60, tz=timezone.utc),
            datetime.fromtimestamp(1700000000 + 60, tz=timezone.utc),
        )
        assert report.anomalies == {}
        assert report.sources[0].flags == {}
    finally:
        acc.close()


def test_anomaly_fields_validate_against_schema():
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        acc.record(parse("garbage no pri"), _classify())  # missing_priority
        acc.record(
            parse("<34>Oct 11 22:14:15 host01 app: clean"),
            _classify(),
        )
        report = render(
            acc,
            datetime.fromtimestamp(1700000000 - 60, tz=timezone.utc),
            datetime.fromtimestamp(1700000000 + 60, tz=timezone.utc),
        )
        schema = json.loads(PROFILE_SCHEMA_PATH.read_text())
        payload = json.loads(to_json(report))
        jsonschema.validate(instance=payload, schema=schema)
        # Sanity: schema id reflects the v0.4 bump (v0.9.0).
        assert "profile-v0.4.json" in schema["$id"]
    finally:
        acc.close()


def test_per_source_flags_independent_across_sources():
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        # host01 → oversized; host02 → none.
        acc.record(
            parse("<34>1 2026-05-06T10:00:00Z host01 app - - " + "x" * 9000),
            _classify(),
        )
        acc.record(
            parse("<34>Oct 11 22:14:15 host02 app: clean"),
            _classify(),
        )
        report = render(
            acc,
            datetime.fromtimestamp(1700000000 - 60, tz=timezone.utc),
            datetime.fromtimestamp(1700000000 + 60, tz=timezone.utc),
        )
        rows = {s.source: s for s in report.sources}
        assert rows["host01"].flags == {"oversized_message": 1}
        assert rows["host02"].flags == {}
        # Top-level aggregate only sums flagged rows.
        assert report.anomalies == {"oversized_message": 1}
    finally:
        acc.close()
