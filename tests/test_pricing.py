"""Pricing math and reporter cost-integration tests (v0.2)."""

from __future__ import annotations

from datetime import datetime, timezone

from harbinger import pricing
from harbinger.accumulator import Accumulator
from harbinger.classifier import Classification
from harbinger.parser import parse
from harbinger.reporter import render


# --- pricing.py math --------------------------------------------------------


def test_rate_for_known_tiers():
    assert pricing.rate_for_tier("analytics") == pricing.ANALYTICS_USD_PER_GB
    assert pricing.rate_for_tier("basic") == pricing.BASIC_USD_PER_GB
    assert pricing.rate_for_tier("auxiliary") == pricing.AUXILIARY_USD_PER_GB


def test_rate_for_unknown_tier_returns_none():
    assert pricing.rate_for_tier("unknown") is None
    assert pricing.rate_for_tier("premium") is None
    assert pricing.rate_for_tier("") is None


def test_monthly_cost_basic_math():
    # 1 GB observed in 1 day → 30 GB/month → 30 * rate_per_gb USD/month.
    bytes_in_a_day = 1_000_000_000
    seconds_in_a_day = 86400
    cost = pricing.monthly_cost_usd(bytes_in_a_day, seconds_in_a_day, "analytics")
    expected = 30.0 * pricing.ANALYTICS_USD_PER_GB
    assert cost == round(expected, 2)


def test_monthly_cost_zero_for_zero_bytes():
    assert pricing.monthly_cost_usd(0, 60, "analytics") == 0.0


def test_monthly_cost_returns_none_for_unknown_tier():
    assert pricing.monthly_cost_usd(1_000_000, 60, "unknown") is None


def test_monthly_cost_returns_none_for_zero_period():
    assert pricing.monthly_cost_usd(1_000_000, 0, "analytics") is None
    assert pricing.monthly_cost_usd(1_000_000, -1, "analytics") is None


def test_monthly_cost_by_tier_returns_all_known_tiers():
    out = pricing.monthly_cost_by_tier(1_000_000_000, 86400)
    assert set(out) == {"analytics", "basic", "auxiliary"}
    assert out["analytics"] > out["basic"] > out["auxiliary"]


def test_monthly_cost_by_tier_with_zero_bytes_is_all_zeros():
    out = pricing.monthly_cost_by_tier(0, 86400)
    assert out == {"analytics": 0.0, "basic": 0.0, "auxiliary": 0.0}


# --- reporter integration ---------------------------------------------------


def _classify(log_type="ssh-auth", grade="high", tier="analytics", conf=0.9) -> Classification:
    return Classification(log_type, grade, tier, conf)


def test_source_report_includes_cost_breakdown():
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        for _ in range(100):
            acc.record(
                parse("<34>Oct 11 22:14:15 host01 sshd: failed password"),
                _classify(),
            )
        report = render(
            acc,
            datetime.fromtimestamp(1700000000 - 60, tz=timezone.utc),
            datetime.fromtimestamp(1700000000 + 60, tz=timezone.utc),
        )
        s = report.sources[0]
        assert set(s.estimated_monthly_cost.by_tier) == {"analytics", "basic", "auxiliary"}
        assert s.estimated_monthly_cost.by_tier["analytics"] >= s.estimated_monthly_cost.by_tier["basic"]
        # Recommended tier was 'analytics' so for_recommended_tier == cost on analytics
        assert s.estimated_monthly_cost.for_recommended_tier == s.estimated_monthly_cost.by_tier["analytics"]
    finally:
        acc.close()


def test_unknown_tier_falls_back_to_analytics_for_recommended_cost():
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        for _ in range(50):
            acc.record(
                parse("<34>Oct 11 22:14:15 host01 sshd: failed password"),
                Classification.unknown(),
            )
        report = render(
            acc,
            datetime.fromtimestamp(1700000000 - 60, tz=timezone.utc),
            datetime.fromtimestamp(1700000000 + 60, tz=timezone.utc),
        )
        s = report.sources[0]
        # tier_recommendation is "unknown" → cost falls back to analytics rate
        assert s.tier_recommendation == "unknown"
        assert s.estimated_monthly_cost.for_recommended_tier == s.estimated_monthly_cost.by_tier["analytics"]
    finally:
        acc.close()


def test_tier_savings_zero_when_everything_is_analytics():
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        for _ in range(100):
            acc.record(
                parse("<34>Oct 11 22:14:15 host01 sshd: failed password"),
                _classify(grade="high", tier="analytics"),
            )
        report = render(
            acc,
            datetime.fromtimestamp(1700000000 - 60, tz=timezone.utc),
            datetime.fromtimestamp(1700000000 + 60, tz=timezone.utc),
        )
        # Analytics-everywhere → no savings vs Analytics-baseline.
        assert report.tier_savings_usd_per_month == 0.0
    finally:
        acc.close()


def test_tier_savings_positive_when_noise_recommended_to_auxiliary():
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        for _ in range(1000):
            acc.record(
                parse("<14>Oct 11 22:14:15 host01 apt: Reading package lists"),
                _classify(log_type="package-mgmt", grade="noise", tier="auxiliary"),
            )
        report = render(
            acc,
            datetime.fromtimestamp(1700000000 - 60, tz=timezone.utc),
            datetime.fromtimestamp(1700000000 + 60, tz=timezone.utc),
        )
        # Auxiliary << Analytics → savings must be positive.
        assert report.tier_savings_usd_per_month > 0
        s = report.sources[0]
        expected_savings = (
            s.estimated_monthly_cost.by_tier["analytics"]
            - s.estimated_monthly_cost.for_recommended_tier
        )
        assert report.tier_savings_usd_per_month == round(expected_savings, 2)
    finally:
        acc.close()


def test_pricing_metadata_matches_module_constants():
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        report = render(
            acc,
            datetime.fromtimestamp(1700000000 - 60, tz=timezone.utc),
            datetime.fromtimestamp(1700000000 + 60, tz=timezone.utc),
        )
        assert report.pricing.currency == pricing.CURRENCY
        assert report.pricing.region == pricing.REGION
        assert report.pricing.as_of == pricing.AS_OF
    finally:
        acc.close()
