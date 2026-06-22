"""Microsoft Sentinel ingestion pricing — live Azure Retail Prices API.

Pricing flow on first call to ``load_rates()``:

  1. Cached file  → use if present and not older than ``ttl_seconds``.
                    Cache path includes the region (per-region caches).
  2. Live API     → fetch from Azure Retail Prices, write cache, use.
  3. Fallback     → bundled illustrative rates with a stale ``as_of`` date.

v0.6: multi-region + multi-currency.

  - ``REGION`` is configurable. The API call filter uses it; the cache
    file is suffixed with the region so multiple regions get parallel
    caches (e.g. ``data/pricing-cache.uksouth.json``).
  - ``CURRENCY`` is configurable. Conversion factors are operator-supplied
    via ``currency_conversions``; rates from the API are USD, multiplied
    by the configured factor before being returned.

Reports never fail on pricing — the worst case is that an offline /
API-down profiler renders against the bundled fallback rates with a
clearly-stale ``as_of`` date.

Set ``HARBINGER_PRICING_OFFLINE=1`` (or pass ``offline=True``) to skip
the network entirely and go cache-or-fallback. Tests and air-gapped
operators rely on this.
"""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import date
from pathlib import Path

import httpx

log = logging.getLogger(__name__)

# v0.6.1: the Azure Retail Prices API returns productName="Sentinel" for
# Microsoft Sentinel SKUs (not "Microsoft Sentinel" as I'd originally
# assumed). Match the actual API string.
PRODUCT_NAME = "Sentinel"
API_URL = "https://prices.azure.com/api/retail/prices"

# Module-level state mutable via configure(). Defaults match v0.5 (UK South / USD)
# so existing deployments keep working without touching the config file.
CURRENCY: str = "USD"
REGION: str = "uksouth"

# Bundled fallback rates. v0.6.1: verified against the live Azure Retail
# Prices API output for region "uksouth", productName="Sentinel". Used
# when both the cache and the live API are unavailable. Operators who
# need authoritative numbers should run `harbinger refresh-pricing` to
# pull the live values for their region.
_FALLBACK_RATES: dict[str, float] = {
    "analytics": 5.38,    # "Pay-as-you-go Analysis" — UK South PAYG
    "basic": 1.13,        # "Basic Logs Analysis"
    "auxiliary": 0.0625,  # "Classic Auxiliary Logs Analysis"
}
_FALLBACK_AS_OF = "2026-06-19"

# Defaults the CLI / Config will override.
_DEFAULT_CACHE_PATH = Path("data/pricing-cache.json")
_DEFAULT_TTL_SECONDS = 7 * 86400  # 7 days
_FETCH_TIMEOUT_SECONDS = 30.0

# Match by substring against meterName/skuName when picking SKUs out of
# the API response. Same heuristic as scripts/refresh-pricing.py.
_TIER_HINTS: list[tuple[str, list[str]]] = [
    ("analytics", ["pay-as-you-go", "pay as you go", "data ingestion"]),
    ("basic", ["basic logs"]),
    ("auxiliary", ["auxiliary logs"]),
]


# Module-level state mutated by load_rates(). Keep the public attribute
# names that v0.2-v0.4 consumers (notably the reporter) rely on so the
# upgrade is purely internal.
_loaded: bool = False
AS_OF: str = _FALLBACK_AS_OF
ANALYTICS_USD_PER_GB: float = _FALLBACK_RATES["analytics"]
BASIC_USD_PER_GB: float = _FALLBACK_RATES["basic"]
AUXILIARY_USD_PER_GB: float = _FALLBACK_RATES["auxiliary"]
_TIER_RATES: dict[str, float] = dict(_FALLBACK_RATES)

DAYS_PER_MONTH = 30
_BYTES_PER_GB = 1_000_000_000


# Configurable knobs (CLI / config can override before load_rates() is called).
_cache_path: Path = _DEFAULT_CACHE_PATH
_ttl_seconds: int = _DEFAULT_TTL_SECONDS
_offline_default: bool = False
_currency_conversions: dict[str, float] = {"USD": 1.0}


def configure(
    cache_path: str | Path | None = None,
    ttl_seconds: int | None = None,
    offline: bool | None = None,
    region: str | None = None,
    currency: str | None = None,
    currency_conversions: dict[str, float] | None = None,
) -> None:
    """Override the lazy-load defaults. Call before ``load_rates()``.

    Changes to ``region`` or ``currency_conversions`` invalidate any
    cached result so the next ``load_rates()`` re-resolves with the new
    region; currency-only changes do not invalidate (the same USD rate
    table is converted at render time).
    """
    global _cache_path, _ttl_seconds, _offline_default, _currency_conversions
    global REGION, CURRENCY, _loaded
    if cache_path is not None:
        _cache_path = Path(cache_path)
    if ttl_seconds is not None:
        _ttl_seconds = int(ttl_seconds)
    if offline is not None:
        _offline_default = bool(offline)
    if region is not None and region != REGION:
        REGION = region
        _loaded = False  # different region needs different rate fetch
    if currency is not None:
        CURRENCY = currency
    if currency_conversions is not None:
        _currency_conversions = dict(currency_conversions)


def reset() -> None:
    """Reset module state. For tests; not part of the public API."""
    global _loaded, AS_OF, ANALYTICS_USD_PER_GB, BASIC_USD_PER_GB
    global AUXILIARY_USD_PER_GB, _TIER_RATES, _cache_path, _ttl_seconds, _offline_default
    global REGION, CURRENCY, _currency_conversions
    _loaded = False
    AS_OF = _FALLBACK_AS_OF
    ANALYTICS_USD_PER_GB = _FALLBACK_RATES["analytics"]
    BASIC_USD_PER_GB = _FALLBACK_RATES["basic"]
    AUXILIARY_USD_PER_GB = _FALLBACK_RATES["auxiliary"]
    _TIER_RATES = dict(_FALLBACK_RATES)
    _cache_path = _DEFAULT_CACHE_PATH
    _ttl_seconds = _DEFAULT_TTL_SECONDS
    _offline_default = False
    REGION = "uksouth"
    CURRENCY = "USD"
    _currency_conversions = {"USD": 1.0}


def load_rates(*, force_refresh: bool = False, client: httpx.Client | None = None) -> None:
    """Lazy-load rates: cache → API → fallback. Idempotent within a process.

    Args:
        force_refresh: If True, bypass the cache and always re-fetch.
        client: Optional httpx.Client for testing — lets MockTransport stub
            the API call. If omitted a real client is constructed.
    """
    global _loaded, AS_OF, ANALYTICS_USD_PER_GB, BASIC_USD_PER_GB
    global AUXILIARY_USD_PER_GB, _TIER_RATES
    if _loaded and not force_refresh:
        return

    rates: dict[str, float] | None = None
    as_of: str | None = None
    source: str = "fallback"
    cache_path = _resolve_cache_path(_cache_path, REGION)

    if not force_refresh:
        rates, as_of = _try_cache(cache_path, _ttl_seconds)
        if rates is not None:
            source = "cache"

    if rates is None:
        offline = _offline_default or os.environ.get("HARBINGER_PRICING_OFFLINE") == "1"
        if not offline:
            rates, as_of = _try_fetch(client, cache_path)
            if rates is not None:
                source = "api"

    if rates is None:
        rates = dict(_FALLBACK_RATES)
        as_of = _FALLBACK_AS_OF
        log.warning(
            "pricing: using bundled fallback rates (cache miss; live fetch unavailable). "
            "Run `harbinger refresh-pricing` once online to get current numbers."
        )

    AS_OF = as_of or _FALLBACK_AS_OF
    ANALYTICS_USD_PER_GB = rates.get("analytics", _FALLBACK_RATES["analytics"])
    BASIC_USD_PER_GB = rates.get("basic", _FALLBACK_RATES["basic"])
    AUXILIARY_USD_PER_GB = rates.get("auxiliary", _FALLBACK_RATES["auxiliary"])
    _TIER_RATES = {
        "analytics": ANALYTICS_USD_PER_GB,
        "basic": BASIC_USD_PER_GB,
        "auxiliary": AUXILIARY_USD_PER_GB,
    }
    _loaded = True
    log.debug("pricing: loaded rates from %s (as_of=%s)", source, AS_OF)


def rate_for_tier(tier: str) -> float | None:
    """USD rate per decimal-GB for a tier (no currency conversion applied)."""
    load_rates()
    return _TIER_RATES.get(tier)


def conversion_factor() -> float:
    """Multiplier from USD to the configured ``CURRENCY``.

    Resolution order (v0.8.0):

      1. Operator's ``currency_conversions[CURRENCY]`` — always wins.
         Lets operators pin a rate for audit / compliance / quarter-end.
      2. FX cache via ``fx.rate_for(CURRENCY)`` — populated by
         ``harbinger refresh-fx`` (Frankfurter / ECB by default).
      3. ``1.0`` with a logged WARNING — last-resort fallback so reports
         never crash. Numbers render in USD-equivalent.
    """
    factor = _currency_conversions.get(CURRENCY)
    if factor is not None:
        return float(factor)

    # v0.8.0: late import to avoid a hard module-load dependency on fx.
    # If fx.load_rates() has never been called and we're offline, it
    # silently no-ops and rate_for() returns None — same final fallback
    # behaviour as v0.7.x.
    from . import fx
    fx_factor = fx.rate_for(CURRENCY)
    if fx_factor is not None:
        return fx_factor

    log.warning(
        "pricing: no conversion entry for currency %r (operator map empty AND fx cache "
        "has no rate); treating as 1.0 (USD-equivalent). Add an entry to "
        "currency_conversions, or run `harbinger refresh-fx` to populate the cache.",
        CURRENCY,
    )
    return 1.0


def monthly_cost_usd(byte_count: int, period_seconds: int, tier: str) -> float | None:
    """Project monthly USD cost for a tier — no currency conversion applied."""
    load_rates()
    rate = _TIER_RATES.get(tier)
    if rate is None or period_seconds <= 0:
        return None
    bytes_per_day = byte_count / period_seconds * 86400
    gb_per_day = bytes_per_day / _BYTES_PER_GB
    return round(gb_per_day * rate * DAYS_PER_MONTH, 2)


def monthly_cost(byte_count: int, period_seconds: int, tier: str) -> float | None:
    """Project monthly cost in the configured ``CURRENCY``."""
    usd = monthly_cost_usd(byte_count, period_seconds, tier)
    if usd is None:
        return None
    return round(usd * conversion_factor(), 2)


def monthly_cost_by_tier(byte_count: int, period_seconds: int) -> dict[str, float]:
    """Per-tier monthly cost in the configured ``CURRENCY``."""
    load_rates()
    factor = conversion_factor()
    return {
        tier: round((monthly_cost_usd(byte_count, period_seconds, tier) or 0.0) * factor, 2)
        for tier in _TIER_RATES
    }


# --- internals --------------------------------------------------------------


def _try_cache(cache_path: Path, ttl_seconds: int) -> tuple[dict[str, float] | None, str | None]:
    if not cache_path.exists():
        return None, None
    try:
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        rates = cached["rates"]
        as_of = cached["as_of"]
        fetched_at_unix = float(cached["fetched_at_unix"])
    except (KeyError, ValueError, OSError) as exc:
        log.warning("pricing: cache file unreadable, ignoring: %s", exc)
        return None, None
    if not _validate_rates(rates):
        log.warning("pricing: cache file fails validation, ignoring")
        return None, None
    if time.time() - fetched_at_unix > ttl_seconds:
        return None, None
    return {tier: float(rates[tier]) for tier in _FALLBACK_RATES}, str(as_of)


def _try_fetch(
    client: httpx.Client | None, cache_path: Path
) -> tuple[dict[str, float] | None, str | None]:
    own_client = client is None
    client = client or httpx.Client(timeout=_FETCH_TIMEOUT_SECONDS)
    try:
        rates = _fetch_from_api(client)
    except (httpx.HTTPError, OSError, RuntimeError) as exc:
        log.warning("pricing: live API fetch failed: %s", exc)
        return None, None
    finally:
        if own_client:
            client.close()

    as_of = date.today().isoformat()
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(
            json.dumps(
                {"rates": rates, "as_of": as_of, "fetched_at_unix": time.time()},
                indent=2,
            ),
            encoding="utf-8",
        )
    except OSError as exc:
        log.warning("pricing: could not write cache file %s: %s", cache_path, exc)

    return rates, as_of


def _resolve_cache_path(base: Path, region: str) -> Path:
    """Insert region into the cache filename: ``foo.json`` → ``foo.{region}.json``.

    Per-region caches mean operators with multiple regions get parallel
    caches that don't overwrite each other.
    """
    suffix = base.suffix or ".json"
    stem = base.stem if base.suffix else base.name
    parent = base.parent
    return parent / f"{stem}.{region}{suffix}"


def _fetch_from_api(client: httpx.Client) -> dict[str, float]:
    """Walk the Retail Prices API for Sentinel SKUs in the configured region.

    Returns a dict with all three known tiers. Raises ``RuntimeError`` if any
    tier could not be resolved — caller treats that as a fetch failure.
    """
    rates: dict[str, float] = {}
    next_url: str | None = (
        f"{API_URL}?$filter=serviceName eq 'Sentinel' and armRegionName eq '{REGION}'"
    )
    seen = 0
    while next_url:
        response = client.get(next_url)
        response.raise_for_status()
        payload = response.json()
        for item in payload.get("Items", []):
            seen += 1
            if item.get("productName") != PRODUCT_NAME:
                continue
            if item.get("priceType") and item["priceType"] != "Consumption":
                continue
            meter = (item.get("meterName") or "").lower()
            sku = (item.get("skuName") or "").lower()
            rate = item.get("retailPrice")
            if not isinstance(rate, (int, float)) or rate <= 0:
                continue
            for tier, hints in _TIER_HINTS:
                if tier in rates:
                    continue
                if any(hint in meter or hint in sku for hint in hints):
                    rates[tier] = float(rate)
                    break
        next_url = payload.get("NextPageLink")
    if seen == 0:
        raise RuntimeError(f"Retail Prices API returned no SKUs for region {REGION!r}")
    missing = [tier for tier, _ in _TIER_HINTS if tier not in rates]
    if missing:
        raise RuntimeError(f"Retail Prices API missing tiers {missing} in region {REGION!r}")
    return rates


def _validate_rates(rates: object) -> bool:
    if not isinstance(rates, dict):
        return False
    for tier in _FALLBACK_RATES:
        if tier not in rates:
            return False
        v = rates[tier]
        if not isinstance(v, (int, float)) or v <= 0:
            return False
    return True
