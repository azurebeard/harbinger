"""Reporter tests — aggregation, dominant rollup, GB/day projection, output formats."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from harbinger.accumulator import Accumulator
from harbinger.classifier import Classification
from harbinger.parser import parse
from harbinger.reporter import (
    parse_duration,
    render,
    to_json,
    to_markdown,
    write_report,
)


def _classify(log_type="ssh-auth", grade="high", tier="analytics", conf=0.9) -> Classification:
    return Classification(log_type, grade, tier, conf)


def _seed_accumulator(acc: Accumulator, events: list, classifications: list) -> None:
    for ev_line, classification in zip(events, classifications):
        acc.record(parse(ev_line), classification)


def test_render_aggregates_repeated_events_into_one_source_row():
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        for _ in range(5):
            acc.record(
                parse("<34>Oct 11 22:14:15 host01 sshd: failed"),
                _classify(),
            )
        report = render(
            acc,
            datetime.fromtimestamp(1700000000 - 60, tz=timezone.utc),
            datetime.fromtimestamp(1700000000 + 60, tz=timezone.utc),
        )
        assert report.total_events == 5
        assert report.total_sources == 1
        assert len(report.sources) == 1
        s = report.sources[0]
        assert s.source == "host01"
        assert s.log_type == "ssh-auth"
        assert s.event_count == 5
        assert s.signal_grade == "high"
        assert s.tier_recommendation == "analytics"
    finally:
        acc.close()


def test_dominant_rollup_picks_majority_label():
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        event = parse("<34>Oct 11 22:14:15 host01 sshd: failed")
        # 3 high, 1 medium, 1 low → dominant high
        for _ in range(3):
            acc.record(event, _classify(grade="high"))
        acc.record(event, _classify(grade="medium"))
        acc.record(event, _classify(grade="low"))
        report = render(
            acc,
            datetime.fromtimestamp(1700000000 - 60, tz=timezone.utc),
            datetime.fromtimestamp(1700000000 + 60, tz=timezone.utc),
        )
        assert report.sources[0].signal_grade == "high"
    finally:
        acc.close()


def test_tie_breaks_use_canonical_rank_order():
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        event = parse("<34>Oct 11 22:14:15 host01 sshd: failed")
        # 2 high, 2 medium → tie. Canonical rank prefers high.
        acc.record(event, _classify(grade="high"))
        acc.record(event, _classify(grade="high"))
        acc.record(event, _classify(grade="medium"))
        acc.record(event, _classify(grade="medium"))
        report = render(
            acc,
            datetime.fromtimestamp(1700000000 - 60, tz=timezone.utc),
            datetime.fromtimestamp(1700000000 + 60, tz=timezone.utc),
        )
        assert report.sources[0].signal_grade == "high"
    finally:
        acc.close()


def test_gb_per_day_projection_uses_decimal_gb():
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        line = "<34>Oct 11 22:14:15 host01 app: " + ("X" * 184)
        event = parse(line)
        bytes_per_event = len(event.raw.encode())
        n_events = 5000
        for _ in range(n_events):
            acc.record(event, _classify())
        period_seconds = 60
        report = render(
            acc,
            datetime.fromtimestamp(1700000000, tz=timezone.utc),
            datetime.fromtimestamp(1700000000 + period_seconds, tz=timezone.utc),
        )
        # decimal-GB Azure-style billing: bytes / period * 86400 / 1e9
        expected = bytes_per_event * n_events / period_seconds * 86400 / 1_000_000_000
        assert report.sources[0].gb_per_day_projection == pytest.approx(expected, rel=0.001)
    finally:
        acc.close()


def test_noise_sources_only_includes_low_and_noise_grades():
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        ssh = parse("<34>Oct 11 22:14:15 host01 sshd: failed")
        cron = parse("<13>Oct 11 22:14:15 host01 cron: tick")
        apt = parse("<14>Oct 11 22:14:15 host01 apt: list")
        # ssh = high, cron = low, apt = noise
        for _ in range(10):
            acc.record(ssh, _classify(log_type="ssh-auth", grade="high"))
        for _ in range(50):
            acc.record(cron, _classify(log_type="cron", grade="low"))
        for _ in range(100):
            acc.record(apt, _classify(log_type="package-mgmt", grade="noise"))
        report = render(
            acc,
            datetime.fromtimestamp(1700000000 - 60, tz=timezone.utc),
            datetime.fromtimestamp(1700000000 + 60, tz=timezone.utc),
        )
        # Top-volume noise sorts first.
        assert [n.log_type for n in report.noise_sources] == ["package-mgmt", "cron"]
        assert all(n.signal_grade in {"low", "noise"} for n in report.noise_sources)
    finally:
        acc.close()


def test_empty_period_returns_empty_report():
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        report = render(
            acc,
            datetime.fromtimestamp(1700000000 - 60, tz=timezone.utc),
            datetime.fromtimestamp(1700000000 + 60, tz=timezone.utc),
        )
        assert report.total_events == 0
        assert report.sources == []
        assert report.noise_sources == []
    finally:
        acc.close()


def test_to_json_is_serialisable():
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        acc.record(
            parse("<34>Oct 11 22:14:15 host01 sshd: failed"),
            _classify(),
        )
        report = render(
            acc,
            datetime.fromtimestamp(1700000000 - 60, tz=timezone.utc),
            datetime.fromtimestamp(1700000000 + 60, tz=timezone.utc),
        )
        text = to_json(report)
        parsed = json.loads(text)
        assert parsed["total_events"] == 1
        assert parsed["sources"][0]["log_type"] == "ssh-auth"
    finally:
        acc.close()


def test_to_markdown_renders_without_error():
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        acc.record(
            parse("<34>Oct 11 22:14:15 host01 sshd: failed"),
            _classify(),
        )
        acc.record(
            parse("<13>Oct 11 22:14:15 host01 cron: tick"),
            _classify(log_type="cron", grade="noise", tier="auxiliary"),
        )
        report = render(
            acc,
            datetime.fromtimestamp(1700000000 - 60, tz=timezone.utc),
            datetime.fromtimestamp(1700000000 + 60, tz=timezone.utc),
        )
        text = to_markdown(report)
        assert "Harbinger Profile Report" in text
        assert "ssh-auth" in text
        assert "cron" in text
        assert "Top noise sources" in text
    finally:
        acc.close()


def test_write_report_creates_files(tmp_path: Path):
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        acc.record(
            parse("<34>Oct 11 22:14:15 host01 sshd: failed"),
            _classify(),
        )
        report = render(
            acc,
            datetime.fromtimestamp(1700000000 - 60, tz=timezone.utc),
            datetime.fromtimestamp(1700000000 + 60, tz=timezone.utc),
        )
        paths = write_report(report, tmp_path / "out")
        assert paths["json"].exists()
        assert paths["markdown"].exists()
        assert "ssh-auth" in paths["json"].read_text()
        assert "Harbinger Profile Report" in paths["markdown"].read_text()
    finally:
        acc.close()


def test_period_end_before_start_raises():
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        with pytest.raises(ValueError):
            render(
                acc,
                datetime.fromtimestamp(1700000060, tz=timezone.utc),
                datetime.fromtimestamp(1700000000, tz=timezone.utc),
            )
    finally:
        acc.close()


def test_parse_duration_accepts_common_units():
    assert parse_duration("30s") == timedelta(seconds=30)
    assert parse_duration("15m") == timedelta(minutes=15)
    assert parse_duration("2h") == timedelta(hours=2)
    assert parse_duration("3d") == timedelta(days=3)
    assert parse_duration("1w") == timedelta(weeks=1)
    assert parse_duration(" 5h ") == timedelta(hours=5)
    assert parse_duration("4H") == timedelta(hours=4)


def test_parse_duration_rejects_garbage():
    with pytest.raises(ValueError):
        parse_duration("forever")
    with pytest.raises(ValueError):
        parse_duration("5y")
    with pytest.raises(ValueError):
        parse_duration("")
