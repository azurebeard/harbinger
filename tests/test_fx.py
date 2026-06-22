"""Foreign-exchange cache tests — Frankfurter-compatible API path + integration with pricing.

Uses ``httpx.MockTransport`` so no real network call leaves the test runner.
The conftest fixture forces ``fx`` into offline mode by default; tests
that exercise the network path explicitly construct a client.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import httpx
import pytest

from harbinger import fx, pricing


# --- Helpers --------------------------------------------------------------


def _frankfurter_response(rates: dict[str, float], date_str: str = "2026-06-19") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "amount": 1.0,
            "base": "USD",
            "date": date_str,
            "rates": rates,
        },
    )


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), timeout=2.0)


def _populate_cache(path: Path, rates: dict[str, float], base: str = "USD", as_of: str = "2026-06-19", age_seconds: float = 0.0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "base": base,
        "rates": rates,
        "as_of": as_of,
        "fetched_at_unix": time.time() - age_seconds,
        "source": "frankfurter",
    }), encoding="utf-8")


# --- rate_for() basic semantics --------------------------------------------


def test_rate_for_base_currency_always_returns_one():
    """Asking for the base currency itself is a free no-op return of 1.0."""
    assert fx.rate_for("USD") == 1.0


def test_rate_for_unmapped_currency_returns_none():
    """Currencies absent from the cache return None (not a default factor)."""
    assert fx.rate_for("ZZZ") is None


# --- Cache read/write ------------------------------------------------------


def test_fetch_writes_cache(tmp_path):
    """Online refresh persists rates + metadata to the cache file."""
    cache = tmp_path / "fx-cache.json"
    fx.configure(cache_path=cache, offline=False)

    def handler(_):
        return _frankfurter_response({"GBP": 0.7891, "EUR": 0.9234})

    rates = fx.update_cache(client=_client(handler))
    assert rates == {"GBP": pytest.approx(0.7891), "EUR": pytest.approx(0.9234)}
    assert cache.exists()
    cached = json.loads(cache.read_text())
    assert cached["base"] == "USD"
    assert cached["as_of"] == "2026-06-19"
    assert cached["rates"]["GBP"] == pytest.approx(0.7891)
    assert "fetched_at_unix" in cached
    assert cached["source"] == "frankfurter"


def test_load_uses_cache_when_fresh(tmp_path):
    """Lazy-load reads from a fresh cache without touching the network."""
    cache = tmp_path / "fx-cache.json"
    _populate_cache(cache, {"GBP": 0.79, "EUR": 0.92})
    fx.configure(cache_path=cache, offline=True, ttl_seconds=86400)

    # No client provided — must not attempt a network call.
    assert fx.rate_for("GBP") == pytest.approx(0.79)
    assert fx.rate_for("EUR") == pytest.approx(0.92)
    assert fx.AS_OF == "2026-06-19"


def test_load_skips_stale_cache(tmp_path):
    """A cache older than ttl_seconds is ignored; offline → empty result."""
    cache = tmp_path / "fx-cache.json"
    _populate_cache(cache, {"GBP": 0.79}, age_seconds=2 * 86400)
    fx.configure(cache_path=cache, offline=True, ttl_seconds=86400)
    assert fx.rate_for("GBP") is None


def test_load_skips_cache_with_wrong_base(tmp_path):
    """Cache built for one base must not satisfy a query against a different base."""
    cache = tmp_path / "fx-cache.json"
    _populate_cache(cache, {"USD": 1.08}, base="EUR")
    fx.configure(cache_path=cache, offline=True, base="USD")
    # Base mismatch → cache ignored → no fetch (offline) → empty rates.
    assert fx.rate_for("USD") == 1.0  # base-self always 1.0
    assert fx.rate_for("EUR") is None


def test_load_skips_corrupt_cache(tmp_path):
    """An unparseable cache file is ignored, not propagated as an exception."""
    cache = tmp_path / "fx-cache.json"
    cache.write_text("{not valid json")
    fx.configure(cache_path=cache, offline=True)
    assert fx.rate_for("GBP") is None  # silent fallback


def test_load_skips_cache_with_invalid_rates(tmp_path):
    """Cache with non-numeric or non-positive values is rejected."""
    cache = tmp_path / "fx-cache.json"
    _populate_cache(cache, {"GBP": -0.1})
    fx.configure(cache_path=cache, offline=True)
    assert fx.rate_for("GBP") is None


# --- Offline behaviour -----------------------------------------------------


def test_offline_mode_does_not_fetch(tmp_path):
    """offline=True must skip the network even when no cache exists."""
    cache = tmp_path / "missing-cache.json"
    fx.configure(cache_path=cache, offline=True)

    called = {"n": 0}

    def handler(_):
        called["n"] += 1
        return _frankfurter_response({"GBP": 0.79})

    # Network would succeed, but offline skips it.
    fx.load_rates(client=_client(handler))
    assert called["n"] == 0
    assert fx.rate_for("GBP") is None


def test_explicit_refresh_bypasses_offline_via_cli(tmp_path):
    """update_cache() with force_refresh always tries the network.

    This matches the `harbinger refresh-fx` CLI semantics — operator
    asked for it explicitly, so honour the network call even if the
    runtime offline knob is on for `harbinger report`.
    """
    # Conftest sets offline=True. To force a fetch via the test harness
    # we provide the client AND force_refresh — the offline check only
    # gates the network when force_refresh is False.
    cache = tmp_path / "fx-cache.json"
    fx.configure(cache_path=cache, offline=True)

    def handler(_):
        return _frankfurter_response({"GBP": 0.79})

    rates = fx.update_cache(client=_client(handler))
    assert rates == {"GBP": pytest.approx(0.79)}


# --- API response handling -------------------------------------------------


def test_invalid_response_yields_no_rates(tmp_path):
    """Garbage from the API returns empty (logged, never crashes)."""
    cache = tmp_path / "fx-cache.json"
    fx.configure(cache_path=cache, offline=False)

    def handler(_):
        return httpx.Response(200, json={"rates": "this is not a dict"})

    rates = fx.update_cache(client=_client(handler))
    assert rates == {}


def test_http_error_yields_no_rates(tmp_path):
    """5xx from the provider returns empty without raising."""
    cache = tmp_path / "fx-cache.json"
    fx.configure(cache_path=cache, offline=False)

    def handler(_):
        return httpx.Response(503, text="provider down")

    rates = fx.update_cache(client=_client(handler))
    assert rates == {}


def test_response_filters_non_numeric_values(tmp_path):
    """Non-numeric or non-positive values are dropped at fetch time."""
    cache = tmp_path / "fx-cache.json"
    fx.configure(cache_path=cache, offline=False)

    def handler(_):
        return httpx.Response(200, json={
            "base": "USD",
            "date": "2026-06-19",
            "rates": {
                "GBP": 0.79,
                "EUR": 0.92,
                "BAD_STRING": "not a number",
                "ZERO": 0,
                "NEGATIVE": -1.5,
                "BOOL": True,   # bool is int but must be rejected
            },
        })

    rates = fx.update_cache(client=_client(handler))
    assert rates == {"GBP": pytest.approx(0.79), "EUR": pytest.approx(0.92)}


def test_response_with_no_valid_rates_yields_empty(tmp_path):
    """If filtering leaves zero valid rates we surface that as a failure."""
    cache = tmp_path / "fx-cache.json"
    fx.configure(cache_path=cache, offline=False)

    def handler(_):
        return httpx.Response(200, json={
            "base": "USD",
            "rates": {"BAD": "nope"},
        })

    assert fx.update_cache(client=_client(handler)) == {}


# --- Integration with pricing.conversion_factor() -------------------------


def test_pricing_falls_through_to_fx_when_operator_map_empty(tmp_path):
    """conversion_factor() uses fx cache when currency missing from operator map."""
    cache = tmp_path / "fx-cache.json"
    _populate_cache(cache, {"GBP": 0.79, "EUR": 0.92})
    fx.configure(cache_path=cache, offline=True, ttl_seconds=86400)
    pricing.configure(currency="GBP", currency_conversions={})  # no GBP entry

    assert pricing.conversion_factor() == pytest.approx(0.79)


def test_pricing_operator_override_wins_over_fx(tmp_path):
    """Operator's pinned rate always takes precedence over the fx cache."""
    cache = tmp_path / "fx-cache.json"
    _populate_cache(cache, {"GBP": 0.79})
    fx.configure(cache_path=cache, offline=True)
    pricing.configure(currency="GBP", currency_conversions={"GBP": 0.85})  # operator pin

    assert pricing.conversion_factor() == pytest.approx(0.85)


def test_pricing_falls_back_to_one_when_both_empty(tmp_path, caplog):
    """No operator entry AND no fx cache → 1.0 with a WARNING."""
    cache = tmp_path / "missing.json"
    fx.configure(cache_path=cache, offline=True)
    pricing.configure(currency="GBP", currency_conversions={})

    import logging
    with caplog.at_level(logging.WARNING, logger="harbinger.pricing"):
        factor = pricing.conversion_factor()

    assert factor == 1.0
    assert any("no conversion entry" in rec.message for rec in caplog.records)
