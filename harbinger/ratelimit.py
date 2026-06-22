"""Per-source token-bucket rate limiter.

Bounds how many events a single source IP can submit per second before
the listener starts dropping them. The default ceiling is generous —
the goal is *fairness*, not throttling: prevent a single misbehaving
sender from starving the rest by saturating the pipeline queues.

The bucket map is pruned periodically so a long-running listener that
sees many short-lived sources doesn't accumulate stale buckets.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass


@dataclass
class _Bucket:
    tokens: float
    last_refill: float


class TokenBucket:
    """Per-key token bucket with lazy refill.

    Args:
        rate: refill rate in tokens per second (default 1000).
        burst: maximum tokens the bucket can hold (default 2x rate).
        prune_after_seconds: drop buckets idle for longer than this on
            the next prune sweep (default 300 s).
        clock: monotonic clock function. Injectable for tests.
    """

    def __init__(
        self,
        rate: float = 1000.0,
        burst: float | None = None,
        prune_after_seconds: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if rate <= 0:
            raise ValueError(f"rate must be > 0, got {rate}")
        self._rate = float(rate)
        self._burst = float(burst) if burst is not None else self._rate * 2.0
        if self._burst < 1:
            raise ValueError(f"burst must be >= 1, got {self._burst}")
        self._prune_after = prune_after_seconds
        self._clock = clock
        self._buckets: dict[str, _Bucket] = {}
        self._last_prune = self._clock()

    def consume(self, key: str, cost: float = 1.0) -> bool:
        """Charge ``cost`` tokens against ``key``'s bucket. Return True if allowed."""
        now = self._clock()
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = _Bucket(tokens=self._burst, last_refill=now)
            self._buckets[key] = bucket
        else:
            elapsed = now - bucket.last_refill
            if elapsed > 0:
                bucket.tokens = min(self._burst, bucket.tokens + elapsed * self._rate)
                bucket.last_refill = now

        if bucket.tokens >= cost:
            bucket.tokens -= cost
            return True
        return False

    def maybe_prune(self) -> int:
        """If enough time has passed, drop idle buckets. Return number removed."""
        now = self._clock()
        if now - self._last_prune < self._prune_after:
            return 0
        self._last_prune = now
        cutoff = now - self._prune_after
        stale = [k for k, b in self._buckets.items() if b.last_refill < cutoff]
        for key in stale:
            del self._buckets[key]
        return len(stale)

    @property
    def tracked_keys(self) -> int:
        return len(self._buckets)
