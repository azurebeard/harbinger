"""Test session setup.

Forces ``harbinger.pricing`` and ``harbinger.fx`` into offline mode and
resets their module state at the start of each test so we never rely on
a cache file or hit a live API. Tests that want to exercise the network
path explicitly construct a custom ``httpx.Client`` and call
``pricing.load_rates(client=..., force_refresh=True)`` or
``fx.update_cache(client=...)``.
"""

from __future__ import annotations

import pytest

from harbinger import fx, pricing


@pytest.fixture(autouse=True)
def _isolated_pricing(tmp_path):
    """Reset pricing + fx state and disable network for every test."""
    pricing.reset()
    pricing.configure(
        cache_path=tmp_path / "pricing-cache.json",
        ttl_seconds=7 * 86400,
        offline=True,
    )
    fx.reset()
    fx.configure(
        cache_path=tmp_path / "fx-cache.json",
        ttl_seconds=86400,
        offline=True,
    )
    yield
    pricing.reset()
    fx.reset()
