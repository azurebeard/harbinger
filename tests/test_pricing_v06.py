"""v0.6 — multi-region + multi-currency tests."""

from __future__ import annotations

import json
import time
from pathlib import Path

import httpx

from harbinger import pricing


def _api_response_with_rates(
    analytics: float = 4.30,
    basic: float = 0.65,
    auxiliary: float = 0.13,
    region: str = "uksouth",
) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "BillingCurrency": "USD",
            "Items": [
                {
                    "armRegionName": region,
                    "productName": "Sentinel",
                    "meterName": "Pay-as-you-go Data Ingestion",
                    "skuName": "Standard",
                    "retailPrice": analytics,
                    "priceType": "Consumption",
                    "unitOfMeasure": "1 GB",
                },
                {
                    "armRegionName": region,
                    "productName": "Sentinel",
                    "meterName": "Basic Logs Data Ingestion",
                    "skuName": "Basic",
                    "retailPrice": basic,
                    "priceType": "Consumption",
                    "unitOfMeasure": "1 GB",
                },
                {
                    "armRegionName": region,
                    "productName": "Sentinel",
                    "meterName": "Auxiliary Logs Data Ingestion",
                    "skuName": "Auxiliary",
                    "retailPrice": auxiliary,
                    "priceType": "Consumption",
                    "unitOfMeasure": "1 GB",
                },
            ],
        },
    )


def _client_returning(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), timeout=2.0)


# --- multi-region ----------------------------------------------------------


def test_resolve_cache_path_inserts_region():
    base = Path("/var/lib/harbinger/pricing-cache.json")
    assert pricing._resolve_cache_path(base, "uksouth") == Path(
        "/var/lib/harbinger/pricing-cache.uksouth.json"
    )
    assert pricing._resolve_cache_path(base, "eastus2") == Path(
        "/var/lib/harbinger/pricing-cache.eastus2.json"
    )


def test_different_regions_get_different_cache_files(tmp_path: Path):
    cache_base = tmp_path / "cache.json"
    pricing.configure(cache_path=cache_base, region="uksouth", offline=False)
    pricing.load_rates(
        client=_client_returning(lambda req: _api_response_with_rates(analytics=5.0)),
        force_refresh=True,
    )
    assert (tmp_path / "cache.uksouth.json").exists()
    assert not (tmp_path / "cache.eastus.json").exists()
    assert pricing.ANALYTICS_USD_PER_GB == 5.0

    # Switch region — should invalidate the current load and refetch.
    pricing.configure(region="eastus")
    pricing.load_rates(
        client=_client_returning(lambda req: _api_response_with_rates(analytics=4.0)),
        force_refresh=False,  # not forced; region change should still trigger refetch
    )
    assert (tmp_path / "cache.eastus.json").exists()
    assert pricing.ANALYTICS_USD_PER_GB == 4.0
    assert pricing.REGION == "eastus"


def test_region_change_invalidates_loaded_state():
    pricing.configure(region="uksouth")
    pricing.load_rates()  # uses bundled fallback (offline by conftest)
    assert pricing._loaded is True

    pricing.configure(region="eastus")
    # configure() should have flipped _loaded to False because region changed.
    assert pricing._loaded is False


def test_region_set_to_same_value_does_not_invalidate():
    pricing.configure(region="uksouth")
    pricing.load_rates()
    assert pricing._loaded is True

    pricing.configure(region="uksouth")  # no change
    assert pricing._loaded is True


def test_api_filter_includes_configured_region(tmp_path: Path):
    captured_urls: list[str] = []

    def capture_handler(request: httpx.Request) -> httpx.Response:
        captured_urls.append(str(request.url))
        return _api_response_with_rates(region="eastus")

    pricing.configure(
        cache_path=tmp_path / "cache.json",
        region="eastus",
        offline=False,
    )
    pricing.load_rates(client=_client_returning(capture_handler), force_refresh=True)
    assert captured_urls, "API was not called"
    # httpx percent-encodes the filter; check both the literal and encoded forms.
    assert (
        "armRegionName eq 'eastus'" in captured_urls[0]
        or "armRegionName%20eq%20%27eastus%27" in captured_urls[0]
        or "armRegionName%20eq%20'eastus'" in captured_urls[0]
    )


# --- multi-currency --------------------------------------------------------


def test_default_currency_is_usd_with_factor_1():
    pricing.load_rates()
    assert pricing.CURRENCY == "USD"
    assert pricing.conversion_factor() == 1.0


def test_currency_factor_applied_to_monthly_cost():
    pricing.configure(
        currency="GBP",
        currency_conversions={"USD": 1.0, "GBP": 0.79},
    )
    # 1 GB/day → 30 GB/month → $300/month at $10/GB → £237/month at 0.79 GBP/USD
    pricing._TIER_RATES["analytics"] = 10.0  # bypass the load to control the rate
    pricing._loaded = True

    usd = pricing.monthly_cost_usd(1_000_000_000, 86400, "analytics")
    gbp = pricing.monthly_cost(1_000_000_000, 86400, "analytics")
    assert usd == 300.0
    assert gbp == 237.0


def test_monthly_cost_by_tier_applies_conversion():
    pricing.configure(
        currency="GBP",
        currency_conversions={"USD": 1.0, "GBP": 0.50},  # easy round number
    )
    pricing._TIER_RATES["analytics"] = 10.0
    pricing._TIER_RATES["basic"] = 4.0
    pricing._TIER_RATES["auxiliary"] = 1.0
    pricing._loaded = True

    out = pricing.monthly_cost_by_tier(1_000_000_000, 86400)
    # 1 GB/day = 30 GB/month; *(rate)*(0.5)
    assert out["analytics"] == 30.0 * 10.0 * 0.5
    assert out["basic"] == 30.0 * 4.0 * 0.5
    assert out["auxiliary"] == 30.0 * 1.0 * 0.5


def test_unknown_currency_warns_and_uses_factor_1(caplog):
    import logging
    caplog.set_level(logging.WARNING, logger="harbinger.pricing")
    pricing.configure(
        currency="EUR",
        currency_conversions={"USD": 1.0},  # no EUR entry
    )
    factor = pricing.conversion_factor()
    assert factor == 1.0
    assert any("EUR" in r.message for r in caplog.records)


def test_currency_change_does_not_invalidate_loaded_state():
    """Switching currency only changes the multiplier — same USD rates apply."""
    pricing.configure(currency="USD")
    pricing.load_rates()
    assert pricing._loaded is True

    pricing.configure(
        currency="GBP",
        currency_conversions={"USD": 1.0, "GBP": 0.79},
    )
    # _loaded should remain True — no need to refetch USD rates.
    assert pricing._loaded is True


def test_reporter_metadata_reflects_configured_currency_and_region():
    """End-to-end: reporter renders with configured currency/region in pricing metadata."""
    from datetime import datetime, timezone
    from harbinger.accumulator import Accumulator
    from harbinger.classifier import Classification
    from harbinger.parser import parse
    from harbinger.reporter import render

    pricing.configure(
        region="eastus",
        currency="GBP",
        currency_conversions={"USD": 1.0, "GBP": 0.79},
    )
    pricing.load_rates()  # offline → bundled rates, but currency is GBP

    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        acc.record(
            parse("<34>Oct 11 22:14:15 host01 sshd: failed"),
            Classification("ssh-auth", "high", "analytics", 0.9),
        )
        report = render(
            acc,
            datetime.fromtimestamp(1700000000 - 60, tz=timezone.utc),
            datetime.fromtimestamp(1700000000 + 60, tz=timezone.utc),
        )
        assert report.pricing.currency == "GBP"
        assert report.pricing.region == "eastus"
        # Cost numbers should be ~0.79× the USD baseline. Use the report's
        # actual duration_seconds (period spans before+after the event so the
        # division is over more than a single second).
        usd_baseline_analytics = round(
            pricing._FALLBACK_RATES["analytics"]
            * 30
            * report.sources[0].byte_count
            / report.duration_seconds
            * 86400
            / 1_000_000_000,
            2,
        )
        gbp_actual = report.sources[0].estimated_monthly_cost.by_tier["analytics"]
        # GBP is 79% of USD; allow a small rounding band.
        if usd_baseline_analytics > 0:
            ratio = gbp_actual / usd_baseline_analytics
            assert 0.77 <= ratio <= 0.81, f"expected GBP≈USD*0.79, got ratio {ratio}"
        else:
            # Tiny byte counts can round both numbers to 0 — still verify
            # the conversion factor was applied via direct computation.
            direct = pricing.monthly_cost(
                report.sources[0].byte_count, report.duration_seconds, "analytics"
            )
            assert direct == gbp_actual
    finally:
        acc.close()
