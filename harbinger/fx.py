"""Foreign-exchange rate cache — Frankfurter (ECB-sourced) by default.

v0.8.0. Optional fallback that fills in the gaps for currencies the
operator hasn't explicitly mapped in ``pricing.currency_conversions``.

Resolution order in ``pricing.conversion_factor()`` is:

  1. operator's ``currency_conversions`` (authoritative — always wins)
  2. this module's cache (refreshed on demand via ``harbinger refresh-fx``)
  3. ``1.0`` with a logged WARNING (USD-equivalent — last-resort)

Operators who want fixed FX (audit, compliance, "report uses last
quarter's rate") keep editing ``currency_conversions`` and never need
this module. Operators who want hands-off behaviour run
``harbinger refresh-fx`` on a schedule and leave the conversion map
empty.

Provider: Frankfurter (https://www.frankfurter.app). Free, no API key,
ECB-sourced, updated on TARGET working days. The endpoint is
configurable via ``pricing.fx_api_url`` so air-gapped or
compliance-constrained operators can point at an internal mirror.

Failure is non-fatal by design — like ``pricing``, the worst case is
that an offline / API-down profiler renders the report in USD-equivalent
with a clearly-stated reason. Reports never crash on FX.

Set ``HARBINGER_FX_OFFLINE=1`` (or pass ``offline=True``) to skip the
network entirely and go cache-or-fallback.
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

# Frankfurter's /latest endpoint accepts ?from=<base> and returns rates
# expressed as multipliers FROM that base. So if base=USD, the cached
# rates are "USD * rate = target_currency" — directly usable as a
# conversion factor.
DEFAULT_API_URL = "https://api.frankfurter.app/latest"
DEFAULT_BASE = "USD"

_DEFAULT_CACHE_PATH = Path("data/fx-cache.json")
_DEFAULT_TTL_SECONDS = 86400  # 1 day — FX moves daily; ECB updates weekdays
_FETCH_TIMEOUT_SECONDS = 30.0

# Module-level state. Mirrors the pattern in ``pricing.py`` so the two
# modules feel symmetrical to anyone reading them side-by-side.
_loaded: bool = False
BASE: str = DEFAULT_BASE
AS_OF: str = ""
_RATES: dict[str, float] = {}

_cache_path: Path = _DEFAULT_CACHE_PATH
_ttl_seconds: int = _DEFAULT_TTL_SECONDS
_offline_default: bool = False
_api_url: str = DEFAULT_API_URL


def configure(
    cache_path: str | Path | None = None,
    ttl_seconds: int | None = None,
    offline: bool | None = None,
    base: str | None = None,
    api_url: str | None = None,
) -> None:
    """Override the lazy-load defaults. Call before ``load_rates()``."""
    global _cache_path, _ttl_seconds, _offline_default, _api_url, BASE, _loaded
    if cache_path is not None:
        _cache_path = Path(cache_path)
    if ttl_seconds is not None:
        _ttl_seconds = int(ttl_seconds)
    if offline is not None:
        _offline_default = bool(offline)
    if base is not None and base != BASE:
        BASE = base
        _loaded = False  # base changed; cache is invalid
    if api_url is not None:
        _api_url = api_url


def reset() -> None:
    """Reset module state. For tests; not part of the public API."""
    global _loaded, BASE, AS_OF, _RATES, _cache_path, _ttl_seconds
    global _offline_default, _api_url
    _loaded = False
    BASE = DEFAULT_BASE
    AS_OF = ""
    _RATES = {}
    _cache_path = _DEFAULT_CACHE_PATH
    _ttl_seconds = _DEFAULT_TTL_SECONDS
    _offline_default = False
    _api_url = DEFAULT_API_URL


def load_rates(*, force_refresh: bool = False, client: httpx.Client | None = None) -> None:
    """Lazy-load FX rates: cache → API → empty (silent no-op).

    Idempotent within a process. Failure is silent — the caller already
    has the operator's ``currency_conversions`` as the authoritative
    source. We just make sure we leave ``_RATES`` in a defined state so
    ``rate_for()`` can return ``None`` cleanly.
    """
    global _loaded, AS_OF, _RATES
    if _loaded and not force_refresh:
        return

    rates: dict[str, float] | None = None
    as_of: str | None = None

    if not force_refresh:
        rates, as_of = _try_cache(_cache_path, _ttl_seconds)

    if rates is None:
        offline = _offline_default or os.environ.get("HARBINGER_FX_OFFLINE") == "1"
        if not offline:
            rates, as_of = _try_fetch(client, _cache_path)

    if rates is None:
        # No cache, no fetch — leave _RATES empty so rate_for() returns
        # None and pricing.conversion_factor() falls through to 1.0.
        _loaded = True
        return

    AS_OF = as_of or ""
    _RATES = dict(rates)
    _loaded = True
    log.debug("fx: loaded %d rates (base=%s, as_of=%s)", len(_RATES), BASE, AS_OF)


def rate_for(currency: str) -> float | None:
    """Multiplier from ``BASE`` to ``currency``, or ``None`` if unmapped.

    Lazy-loads the cache on first call. Returns ``None`` silently — the
    caller (``pricing.conversion_factor``) decides whether to warn the
    operator. ``currency == BASE`` always returns ``1.0`` for free.
    """
    load_rates()
    if currency == BASE:
        return 1.0
    return _RATES.get(currency)


def update_cache(client: httpx.Client | None = None) -> dict[str, float]:
    """Force a fresh fetch and write the cache.

    Explicit operator action — bypasses the runtime ``offline`` knob
    (which only gates passive loads during ``harbinger report``). Used
    by ``harbinger refresh-fx``. Returns the loaded rate map (or an
    empty dict if the fetch failed — the CLI checks for empty and
    surfaces the failure to the operator with a non-zero exit code).
    """
    global _offline_default
    saved_offline = _offline_default
    _offline_default = False
    try:
        load_rates(force_refresh=True, client=client)
    finally:
        _offline_default = saved_offline
    return dict(_RATES)


# --- internals --------------------------------------------------------------


def _try_cache(
    cache_path: Path, ttl_seconds: int
) -> tuple[dict[str, float] | None, str | None]:
    if not cache_path.exists():
        return None, None
    try:
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        rates = cached["rates"]
        as_of = cached["as_of"]
        fetched_at_unix = float(cached["fetched_at_unix"])
        cache_base = cached.get("base", DEFAULT_BASE)
    except (KeyError, ValueError, OSError) as exc:
        log.warning("fx: cache file unreadable, ignoring: %s", exc)
        return None, None
    if cache_base != BASE:
        log.warning(
            "fx: cache base %r does not match configured base %r; ignoring cache. "
            "Run `harbinger refresh-fx` to repopulate against the new base.",
            cache_base, BASE,
        )
        return None, None
    if not _validate_rates(rates):
        log.warning("fx: cache file fails validation, ignoring")
        return None, None
    if time.time() - fetched_at_unix > ttl_seconds:
        log.info("fx: cache stale (>%ds); will refetch if online", ttl_seconds)
        return None, None
    return {k: float(v) for k, v in rates.items()}, str(as_of)


def _try_fetch(
    client: httpx.Client | None, cache_path: Path
) -> tuple[dict[str, float] | None, str | None]:
    own_client = client is None
    client = client or httpx.Client(timeout=_FETCH_TIMEOUT_SECONDS)
    try:
        rates, as_of = _fetch_from_api(client)
    except (httpx.HTTPError, OSError, RuntimeError, ValueError) as exc:
        log.warning("fx: live API fetch failed: %s", exc)
        return None, None
    finally:
        if own_client:
            client.close()

    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(
            json.dumps(
                {
                    "base": BASE,
                    "rates": rates,
                    "as_of": as_of,
                    "fetched_at_unix": time.time(),
                    "source": _provider_label(_api_url),
                },
                indent=2,
            ),
            encoding="utf-8",
        )
    except OSError as exc:
        log.warning("fx: could not write cache file %s: %s", cache_path, exc)

    return rates, as_of


def _fetch_from_api(client: httpx.Client) -> tuple[dict[str, float], str]:
    """Call the configured /latest endpoint. Frankfurter-compatible shape:

        GET /latest?from=USD
        → {"amount": 1.0, "base": "USD", "date": "2026-06-19",
           "rates": {"GBP": 0.79, "EUR": 0.92, ...}}

    Validates the shape, filters to numeric positive values, returns the
    cleaned rate map and the as-of date string.
    """
    response = client.get(_api_url, params={"from": BASE})
    response.raise_for_status()
    payload = response.json()
    rates = payload.get("rates")
    as_of = payload.get("date") or date.today().isoformat()
    if not isinstance(rates, dict) or not rates:
        raise RuntimeError(f"FX API returned no rates: {str(payload)[:200]!r}")
    clean: dict[str, float] = {}
    for k, v in rates.items():
        if not isinstance(k, str):
            continue
        if isinstance(v, bool):  # bool is int — explicit reject
            continue
        if isinstance(v, (int, float)) and v > 0:
            clean[k] = float(v)
    if not clean:
        raise RuntimeError("FX API returned no valid positive numeric rates after filtering")
    return clean, str(as_of)


def _validate_rates(rates: object) -> bool:
    if not isinstance(rates, dict) or not rates:
        return False
    for v in rates.values():
        if isinstance(v, bool):
            return False
        if not isinstance(v, (int, float)) or v <= 0:
            return False
    return True


def _provider_label(api_url: str) -> str:
    """Short tag stored in the cache so operators can see where rates came from."""
    if "frankfurter" in api_url:
        return "frankfurter"
    if api_url == DEFAULT_API_URL:
        return "frankfurter"
    return "custom"
