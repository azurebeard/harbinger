"""TokenBucket unit tests — clock injection makes time-based behaviour deterministic."""

from __future__ import annotations

import pytest

from harbinger.ratelimit import TokenBucket


def test_bucket_starts_full_and_allows_burst():
    clock = lambda: 0.0  # noqa: E731
    bucket = TokenBucket(rate=10.0, burst=5.0, clock=clock)
    for _ in range(5):
        assert bucket.consume("alice") is True
    # 6th in the same instant exceeds burst
    assert bucket.consume("alice") is False


def test_bucket_refills_at_configured_rate():
    t = [0.0]
    bucket = TokenBucket(rate=10.0, burst=5.0, clock=lambda: t[0])
    # Drain
    for _ in range(5):
        assert bucket.consume("alice") is True
    assert bucket.consume("alice") is False

    # Half a second → 5 tokens regenerate, all allowed.
    t[0] = 0.5
    for _ in range(5):
        assert bucket.consume("alice") is True
    assert bucket.consume("alice") is False


def test_buckets_are_independent_per_key():
    bucket = TokenBucket(rate=10.0, burst=2.0, clock=lambda: 0.0)
    # alice drains
    assert bucket.consume("alice") is True
    assert bucket.consume("alice") is True
    assert bucket.consume("alice") is False
    # bob is untouched
    assert bucket.consume("bob") is True
    assert bucket.consume("bob") is True
    assert bucket.consume("bob") is False


def test_refill_caps_at_burst():
    t = [0.0]
    bucket = TokenBucket(rate=10.0, burst=5.0, clock=lambda: t[0])
    # Wait an hour — should NOT carry forward more than burst.
    t[0] = 3600.0
    bucket.consume("alice")  # forces refill
    # Burst was 5, just consumed 1 → 4 should remain.
    for _ in range(4):
        assert bucket.consume("alice") is True
    assert bucket.consume("alice") is False


def test_invalid_rate_raises():
    with pytest.raises(ValueError):
        TokenBucket(rate=0)
    with pytest.raises(ValueError):
        TokenBucket(rate=-1)


def test_invalid_burst_raises():
    with pytest.raises(ValueError):
        TokenBucket(rate=1.0, burst=0)


def test_prune_removes_idle_buckets():
    t = [0.0]
    bucket = TokenBucket(rate=10.0, burst=5.0, prune_after_seconds=60.0, clock=lambda: t[0])
    bucket.consume("alice")
    bucket.consume("bob")
    assert bucket.tracked_keys == 2

    # First call — within prune window, nothing happens
    t[0] = 30.0
    assert bucket.maybe_prune() == 0
    assert bucket.tracked_keys == 2

    # Past prune window — both stale
    t[0] = 200.0
    removed = bucket.maybe_prune()
    assert removed == 2
    assert bucket.tracked_keys == 0


def test_prune_keeps_recently_active_buckets():
    t = [0.0]
    bucket = TokenBucket(rate=10.0, burst=5.0, prune_after_seconds=60.0, clock=lambda: t[0])
    # __init__ records _last_prune at t=0, so the prune-interval guard
    # opens once t > 60.

    bucket.consume("alice")          # alice.last_refill = 0

    t[0] = 70.0
    bucket.consume("bob")            # bob.last_refill = 70 (recent at prune time)

    # cutoff = 70 - 60 = 10. alice(0) < 10 → stale; bob(70) > 10 → keep.
    assert bucket.maybe_prune() == 1
    assert bucket.tracked_keys == 1
