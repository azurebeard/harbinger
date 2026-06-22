"""v0.5 — live Azure Retail Prices API loading flow.

Tests the cache → API → fallback chain. The session-wide conftest
fixture starts every test in offline mode against an empty per-test
cache directory. Individual tests opt in to the network path by
constructing a custom ``httpx.MockTransport`` client and calling
``load_rates(client=..., force_refresh=True)``.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import httpx
import pytest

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


def test_offline_falls_back_to_bundled_rates():
    # conftest.py sets offline=True by default, so load_rates won't try
    # the API. With no cache file it lands on bundled fallback values.
    pricing.load_rates()
    assert pricing.ANALYTICS_USD_PER_GB == pricing._FALLBACK_RATES["analytics"]
    assert pricing.BASIC_USD_PER_GB == pricing._FALLBACK_RATES["basic"]
    assert pricing.AUXILIARY_USD_PER_GB == pricing._FALLBACK_RATES["auxiliary"]
    assert pricing.AS_OF == pricing._FALLBACK_AS_OF


def test_live_api_success_writes_cache_and_uses_returned_rates(tmp_path: Path):
    pricing.configure(cache_path=tmp_path / "cache.json", offline=False)
    client = _client_returning(lambda req: _api_response_with_rates(
        analytics=4.55, basic=0.71, auxiliary=0.18,
    ))
    pricing.load_rates(client=client, force_refresh=True)
    assert pricing.ANALYTICS_USD_PER_GB == 4.55
    assert pricing.BASIC_USD_PER_GB == 0.71
    assert pricing.AUXILIARY_USD_PER_GB == 0.18

    # v0.6: cache file is suffixed with the region.
    cache_file = tmp_path / "cache.uksouth.json"
    assert cache_file.exists()
    cached = json.loads(cache_file.read_text())
    assert cached["rates"]["analytics"] == 4.55
    assert "as_of" in cached
    assert "fetched_at_unix" in cached


def test_cache_hit_skips_network(tmp_path: Path):
    # v0.6: pricing reads from <base>.{region}.<ext>; write the actual resolved path.
    cache_base = tmp_path / "cache.json"
    cache_file = tmp_path / "cache.uksouth.json"
    cache_file.write_text(json.dumps({
        "rates": {"analytics": 9.99, "basic": 1.11, "auxiliary": 0.22},
        "as_of": "2026-04-01",
        "fetched_at_unix": time.time() - 60,  # 1 minute ago, well under 7 day TTL
    }))
    pricing.configure(cache_path=cache_base, offline=False)

    network_call_count = 0

    def handler(_req):
        nonlocal network_call_count
        network_call_count += 1
        return _api_response_with_rates()

    pricing.load_rates(client=_client_returning(handler))
    assert pricing.ANALYTICS_USD_PER_GB == 9.99
    assert pricing.AS_OF == "2026-04-01"
    assert network_call_count == 0


def test_stale_cache_is_refetched_when_online(tmp_path: Path):
    cache_base = tmp_path / "cache.json"
    (tmp_path / "cache.uksouth.json").write_text(json.dumps({
        "rates": {"analytics": 9.99, "basic": 1.11, "auxiliary": 0.22},
        "as_of": "2025-01-01",
        # Cache is 30 days old; TTL default is 7 days.
        "fetched_at_unix": time.time() - 30 * 86400,
    }))
    pricing.configure(cache_path=cache_base, ttl_seconds=7 * 86400, offline=False)

    pricing.load_rates(client=_client_returning(lambda req: _api_response_with_rates(
        analytics=4.42, basic=0.66, auxiliary=0.14,
    )), force_refresh=False)
    assert pricing.ANALYTICS_USD_PER_GB == 4.42  # API value, not cached value


def test_api_failure_falls_back_to_bundled(tmp_path: Path):
    pricing.configure(cache_path=tmp_path / "cache.json", offline=False)

    def handler(_req):
        return httpx.Response(503, text="service down")

    pricing.load_rates(client=_client_returning(handler))
    assert pricing.ANALYTICS_USD_PER_GB == pricing._FALLBACK_RATES["analytics"]


def test_api_returning_no_sentinel_skus_falls_back(tmp_path: Path):
    pricing.configure(cache_path=tmp_path / "cache.json", offline=False)

    def handler(_req):
        return httpx.Response(200, json={
            "BillingCurrency": "USD",
            "Items": [
                # Wrong product — Sentinel SKUs absent.
                {"productName": "Azure Monitor", "retailPrice": 1.0,
                 "armRegionName": "uksouth", "meterName": "Pay-as-you-go", "skuName": "x"},
            ],
        })

    pricing.load_rates(client=_client_returning(handler))
    assert pricing.ANALYTICS_USD_PER_GB == pricing._FALLBACK_RATES["analytics"]


def test_corrupt_cache_file_ignored_and_fallback_used(tmp_path: Path):
    cache_base = tmp_path / "cache.json"
    (tmp_path / "cache.uksouth.json").write_text("this is not valid json {{{")
    pricing.configure(cache_path=cache_base, offline=True)

    pricing.load_rates()
    assert pricing.ANALYTICS_USD_PER_GB == pricing._FALLBACK_RATES["analytics"]


def test_cache_missing_required_field_ignored(tmp_path: Path):
    cache_base = tmp_path / "cache.json"
    (tmp_path / "cache.uksouth.json").write_text(json.dumps({
        "rates": {"analytics": 4.30},  # missing 'basic' and 'auxiliary'
        "as_of": "2026-05-06",
        "fetched_at_unix": time.time(),
    }))
    pricing.configure(cache_path=cache_base, offline=True)

    pricing.load_rates()
    assert pricing.ANALYTICS_USD_PER_GB == pricing._FALLBACK_RATES["analytics"]


def test_cache_with_non_positive_rate_ignored(tmp_path: Path):
    cache_base = tmp_path / "cache.json"
    (tmp_path / "cache.uksouth.json").write_text(json.dumps({
        "rates": {"analytics": 4.30, "basic": 0.65, "auxiliary": -1.0},
        "as_of": "2026-05-06",
        "fetched_at_unix": time.time(),
    }))
    pricing.configure(cache_path=cache_base, offline=True)

    pricing.load_rates()
    assert pricing.AUXILIARY_USD_PER_GB == pricing._FALLBACK_RATES["auxiliary"]


def test_load_rates_is_idempotent(tmp_path: Path):
    pricing.configure(cache_path=tmp_path / "cache.json", offline=False)
    call_count = 0

    def handler(_req):
        nonlocal call_count
        call_count += 1
        return _api_response_with_rates()

    pricing.load_rates(client=_client_returning(handler))
    pricing.load_rates(client=_client_returning(handler))  # second call no-op
    pricing.load_rates(client=_client_returning(handler))
    assert call_count == 1


def test_force_refresh_bypasses_cache(tmp_path: Path):
    cache_base = tmp_path / "cache.json"
    (tmp_path / "cache.uksouth.json").write_text(json.dumps({
        "rates": {"analytics": 9.99, "basic": 1.11, "auxiliary": 0.22},
        "as_of": "2026-04-01",
        "fetched_at_unix": time.time() - 60,
    }))
    pricing.configure(cache_path=cache_base, offline=False)

    pricing.load_rates(client=_client_returning(lambda req: _api_response_with_rates(
        analytics=4.42,
    )), force_refresh=True)
    assert pricing.ANALYTICS_USD_PER_GB == 4.42  # API value, not cached 9.99


def test_offline_with_existing_cache_uses_cache(tmp_path: Path):
    cache_base = tmp_path / "cache.json"
    (tmp_path / "cache.uksouth.json").write_text(json.dumps({
        "rates": {"analytics": 5.55, "basic": 0.77, "auxiliary": 0.15},
        "as_of": "2026-04-15",
        "fetched_at_unix": time.time() - 60,
    }))
    pricing.configure(cache_path=cache_base, offline=True)

    pricing.load_rates()
    # Cache is fresh, offline doesn't matter — still uses cached.
    assert pricing.ANALYTICS_USD_PER_GB == 5.55
    assert pricing.AS_OF == "2026-04-15"


def test_monthly_cost_uses_loaded_rates(tmp_path: Path):
    cache_base = tmp_path / "cache.json"
    (tmp_path / "cache.uksouth.json").write_text(json.dumps({
        "rates": {"analytics": 10.0, "basic": 1.0, "auxiliary": 0.10},
        "as_of": "2026-05-01",
        "fetched_at_unix": time.time() - 60,
    }))
    pricing.configure(cache_path=cache_base, offline=True)

    # 1 GB/day → 30 GB/month → $300/month at $10/GB
    cost = pricing.monthly_cost_usd(1_000_000_000, 86400, "analytics")
    assert cost == 300.0
