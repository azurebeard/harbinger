"""Accumulator tests — windowing, rollup math, retention policy."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from harbinger.accumulator import Accumulator, WindowRow
from harbinger.classifier import Classification
from harbinger.parser import parse


def _classify(log_type="ssh-auth", grade="high", tier="analytics", conf=0.9) -> Classification:
    return Classification(log_type, grade, tier, conf)


def test_record_creates_window_row():
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        event = parse("<34>Oct 11 22:14:15 host01 sshd: failed password")
        acc.record(event, _classify())
        rows = list(acc.query_period(0, 2_000_000_000))
        assert len(rows) == 1
        r = rows[0]
        assert r.source == "host01"
        assert r.log_type == "ssh-auth"
        assert r.event_count == 1
        assert r.byte_count == len(event.raw.encode())
        assert r.severity_histogram == {"critical": 1}
        assert r.signal_grade_histogram == {"high": 1}
        assert r.tier_histogram == {"analytics": 1}
        assert r.confidence_sum == 0.9
        assert r.average_confidence == 0.9
        assert r.sample_message
    finally:
        acc.close()


def test_repeat_event_increments_count_and_histograms():
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        event = parse("<34>Oct 11 22:14:15 host01 sshd: failed password")
        acc.record(event, _classify(grade="high"))
        acc.record(event, _classify(grade="high"))
        acc.record(event, _classify(grade="medium"))
        rows = list(acc.query_period(0, 2_000_000_000))
        assert len(rows) == 1
        r = rows[0]
        assert r.event_count == 3
        assert r.severity_histogram == {"critical": 3}
        assert r.signal_grade_histogram == {"high": 2, "medium": 1}
        assert r.tier_histogram == {"analytics": 3}
        assert r.confidence_sum == 0.9 + 0.9 + 0.9
        assert r.average_confidence == 0.9
    finally:
        acc.close()


def test_distinct_log_types_are_separate_rows():
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        event = parse("<34>Oct 11 22:14:15 host01 sshd: failed password")
        acc.record(event, _classify(log_type="ssh-auth"))
        acc.record(event, _classify(log_type="cron"))
        rows = list(acc.query_period(0, 2_000_000_000))
        assert len(rows) == 2
        types = {r.log_type for r in rows}
        assert types == {"ssh-auth", "cron"}
    finally:
        acc.close()


def test_distinct_sources_are_separate_rows():
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        e1 = parse("<34>Oct 11 22:14:15 host01 sshd: failed")
        e2 = parse("<34>Oct 11 22:14:15 host02 sshd: failed")
        acc.record(e1, _classify())
        acc.record(e2, _classify())
        rows = list(acc.query_period(0, 2_000_000_000))
        assert {r.source for r in rows} == {"host01", "host02"}
    finally:
        acc.close()


def test_window_boundary_creates_separate_rows():
    # Two events 400s apart with a 300s window must end up in different
    # windows. The exact gap depends on alignment (could be 300 or 600 s)
    # so we only assert that they're at least one window apart.
    times = iter([1700000000, 1700000400])
    acc = Accumulator(database=":memory:", window_seconds=300, clock=lambda: next(times))
    try:
        event = parse("<34>Oct 11 22:14:15 host01 sshd: failed")
        acc.record(event, _classify())
        acc.record(event, _classify())
        rows = list(acc.query_period(0, 2_000_000_000))
        assert len(rows) == 2
        starts = sorted(r.window_start for r in rows)
        assert starts[1] - starts[0] >= 300
    finally:
        acc.close()


def test_query_period_filters_by_window_start():
    times = iter([1700000000, 1700000400, 1700000800])
    acc = Accumulator(database=":memory:", window_seconds=300, clock=lambda: next(times))
    try:
        event = parse("<34>Oct 11 22:14:15 host01 sshd: failed")
        acc.record(event, _classify())
        acc.record(event, _classify())
        acc.record(event, _classify())
        # Only middle window
        rows = list(acc.query_period(1700000300, 1700000500))
        assert len(rows) == 1
        assert rows[0].window_start == 1700000400
    finally:
        acc.close()


def test_total_events_aggregates_across_rows():
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        event = parse("<34>Oct 11 22:14:15 host01 sshd: failed")
        for _ in range(5):
            acc.record(event, _classify())
        assert acc.total_events() == 5
    finally:
        acc.close()


def test_unknown_hostname_falls_back_to_literal():
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        # Event with no PRI → no hostname; listener fallback would set it,
        # but here we test the accumulator's own fallback.
        event = parse("garbage with no priority")
        # event.hostname is None for unknown framing
        acc.record(event, _classify())
        rows = list(acc.query_period(0, 2_000_000_000))
        assert rows[0].source == "unknown"
    finally:
        acc.close()


def test_retention_evicts_oldest_when_cap_exceeded(tmp_path: Path):
    db = tmp_path / "test.sqlite"

    # Force a tiny cap so the first retention check evicts. 100 MB floor
    # means we have to clamp the floor down for the test.
    acc = Accumulator(
        database=str(db),
        window_seconds=300,
        max_disk_percent=0.0,         # cap = floor (100 MB) but...
        min_size_bytes=1,             # ...override floor to 1 byte
        max_size_bytes=1,             # ...and ceiling to 1 byte
        retention_check_interval=10,
        clock=lambda: 1700000000,
    )
    try:
        # Seed several windows by faking the clock per call.
        clocks = iter(range(1700000000, 1700000000 + 10000, 300))
        acc._clock = lambda: next(clocks)
        event = parse("<34>Oct 11 22:14:15 host01 sshd: failed")
        for _ in range(15):
            acc.record(event, _classify())
        # After retention triggers, we must have fewer rows than 15.
        rows = list(acc.query_period(0, 2_000_000_000))
        assert len(rows) < 15
        assert len(rows) >= 1
    finally:
        acc.close()


def test_retention_skipped_for_in_memory_db():
    # In-memory DB has no path → retention path must short-circuit.
    acc = Accumulator(
        database=":memory:",
        max_disk_percent=0.0,
        min_size_bytes=1,
        max_size_bytes=1,
        retention_check_interval=1,
        clock=lambda: 1700000000,
    )
    try:
        event = parse("<34>Oct 11 22:14:15 host01 sshd: failed")
        for _ in range(5):
            acc.record(event, _classify())
        # No crash, all rows kept.
        rows = list(acc.query_period(0, 2_000_000_000))
        assert sum(r.event_count for r in rows) == 5
    finally:
        acc.close()


def test_context_manager_closes_connection():
    with Accumulator(database=":memory:", clock=lambda: 1700000000) as acc:
        event = parse("<34>Oct 11 22:14:15 host01 sshd: failed")
        acc.record(event, _classify())
    # After exit, _conn is closed — operating on it should raise.
    import sqlite3
    try:
        acc._conn.execute("SELECT 1")
        raised = False
    except sqlite3.ProgrammingError:
        raised = True
    assert raised
