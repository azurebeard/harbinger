"""Ollama-backed event classifier.

Wraps the local Ollama HTTP API (``/api/chat`` with ``format: "json"``) and
labels each parsed syslog event on four dimensions:

  - ``log_type``           free-form kebab-case category
  - ``signal_grade``       high | medium | low | noise (or ``unknown`` on failure)
  - ``tier_recommendation``  analytics | basic | auxiliary (or ``unknown``)
  - ``confidence``         float in [0.0, 1.0]

Failure is non-fatal by design: timeouts, HTTP errors, malformed JSON, and
schema mismatches all return ``Classification.unknown()``. Observe-mode
must not crash on a single bad classification.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

import httpx

from .parser import SyslogEvent, parse
from .prompts import build_messages

log = logging.getLogger(__name__)

VALID_SIGNAL_GRADES = frozenset({"high", "medium", "low", "noise"})
VALID_TIERS = frozenset({"analytics", "basic", "auxiliary"})

UNKNOWN_LOG_TYPE = "unknown"
UNKNOWN_GRADE = "unknown"
UNKNOWN_TIER = "unknown"


@dataclass(frozen=True)
class Classification:
    log_type: str
    signal_grade: str  # high | medium | low | noise | unknown
    tier_recommendation: str  # analytics | basic | auxiliary | unknown
    confidence: float

    @classmethod
    def unknown(cls) -> Classification:
        return cls(UNKNOWN_LOG_TYPE, UNKNOWN_GRADE, UNKNOWN_TIER, 0.0)


class Classifier:
    """Async classifier backed by Ollama.

    Caches classifications in-memory keyed by ``(facility, app_name, message_prefix)``
    so repeated near-identical events skip the HTTP round-trip.
    """

    def __init__(
        self,
        endpoint: str = "http://localhost:11434",
        model: str = "phi4-mini",
        timeout_seconds: float = 10.0,
        cache_size: int = 4096,
        confidence_floor: float = 0.0,
        max_body_chars: int = 0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._endpoint = endpoint.rstrip("/")
        self._model = model
        self._timeout = timeout_seconds
        # If the caller injects a client (tests, custom transport) we don't own it.
        self._owned_client = client is None
        self._client = client or httpx.AsyncClient(timeout=timeout_seconds)
        self._cache: OrderedDict[tuple[str, str, str], Classification] = OrderedDict()
        self._cache_size = max(1, cache_size)
        # v0.7.0: confidence floor (results below get downgraded to unknown)
        # and per-event body truncation (cap on the prompt input length).
        # Defaults are 0/0 so direct construction (e.g. in tests) preserves
        # v0.6.x behaviour; the CLI wires the operator-visible defaults
        # from ClassifierConfig (0.6 and 1024 respectively).
        if not 0.0 <= confidence_floor <= 1.0:
            raise ValueError(
                f"confidence_floor must be in [0.0, 1.0], got {confidence_floor}"
            )
        if max_body_chars < 0:
            raise ValueError(f"max_body_chars must be >= 0, got {max_body_chars}")
        self._confidence_floor = float(confidence_floor)
        self._max_body_chars = int(max_body_chars)
        _warn_if_plaintext_remote(self._endpoint)

    async def classify(self, event: SyslogEvent) -> Classification:
        key = self._cache_key(event)
        cached = self._cache.get(key)
        if cached is not None:
            self._cache.move_to_end(key)
            return cached

        result = await self._call_ollama(event)
        self._cache[key] = result
        self._cache.move_to_end(key)
        if len(self._cache) > self._cache_size:
            self._cache.popitem(last=False)
        return result

    async def aclose(self) -> None:
        if self._owned_client:
            await self._client.aclose()

    async def __aenter__(self) -> Classifier:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def preflight(self) -> float | None:
        """Warm the model with one synthetic classification.

        v0.7.0. Cold-start latency on a small CPU VM is 8-25s while
        Ollama loads the model weights into memory. Doing that work
        synchronously before the listener starts means the first real
        event sees normal (~3-5s) latency instead of a multi-second
        blocking call mid-traffic. Returns the elapsed wall-clock
        seconds on success, or ``None`` on failure (logged but not
        re-raised — preflight is best-effort and must not block startup).

        The synthetic event is crafted to be unique enough that no real
        syslog message would coincide with its cache key — so the
        cache entry it creates is harmless dead weight.
        """
        synthetic = parse(
            "<14>Oct 11 22:14:15 preflight harbinger-preflight: warmup"
        )
        t0 = time.monotonic()
        try:
            await self.classify(synthetic)
        except Exception as exc:  # noqa: BLE001 — log and continue is the contract.
            log.warning("classifier preflight failed (not fatal): %s", exc)
            return None
        elapsed = time.monotonic() - t0
        log.info("classifier preflight complete in %.1fs", elapsed)
        return elapsed

    @staticmethod
    def _cache_key(event: SyslogEvent) -> tuple[str, str, str]:
        # Hash the FULL message body so distinct events stay distinct.
        # blake2b-128 over UTF-8 bytes — fast (stdlib) and the digest size
        # bounds memory growth even on cardinality-heavy traffic. Pre-v0.1.1
        # the key used message[:80] which collapsed events sharing a common
        # prefix (e.g. SSH failures from different IPs); see SEC-L-03.
        msg_bytes = (event.message or "").encode("utf-8")
        msg_hash = hashlib.blake2b(msg_bytes, digest_size=16).hexdigest()
        return (event.facility or "", event.app_name or "", msg_hash)

    async def _call_ollama(self, event: SyslogEvent) -> Classification:
        try:
            response = await self._client.post(
                f"{self._endpoint}/api/chat",
                json={
                    "model": self._model,
                    "messages": build_messages(event, max_body_chars=self._max_body_chars),
                    "format": "json",
                    "stream": False,
                    # v0.6.1: bound context and output to cut per-call latency.
                    # num_ctx=1024 is well above what we send (~600 tokens
                    # after v0.6.1 prompt trim). num_predict=200 caps output
                    # at well above the ~80 tokens of a valid 4-key JSON.
                    # num_thread=-1 lets Ollama auto-select threads.
                    "options": {
                        "temperature": 0.0,
                        "num_ctx": 1024,
                        "num_predict": 200,
                        "num_thread": -1,
                    },
                },
            )
            response.raise_for_status()
            payload = response.json()
        except httpx.TimeoutException:
            log.warning("classifier timeout (%.1fs)", self._timeout)
            return Classification.unknown()
        except httpx.HTTPError as exc:
            log.warning("classifier HTTP error: %s", exc)
            return Classification.unknown()
        except ValueError as exc:
            # response.json() raises ValueError on non-JSON bodies.
            log.warning("classifier response not JSON: %s", exc)
            return Classification.unknown()

        try:
            content = payload["message"]["content"]
        except (KeyError, TypeError):
            log.warning("classifier response shape unexpected: %r", payload)
            return Classification.unknown()

        try:
            parsed = json.loads(content)
        except (json.JSONDecodeError, TypeError):
            log.warning("classifier emitted invalid JSON: %r", str(content)[:200])
            return Classification.unknown()

        result = _validate(parsed)
        # v0.7.0: confidence-floor downgrade. The original confidence is
        # preserved on the returned Classification so downstream metrics
        # (average_confidence in the report) reflect what the model said,
        # even when the operator-configured floor pushed the result into
        # the unknown bucket. Operators tuning the floor can see the gap.
        if (
            self._confidence_floor > 0.0
            and result.signal_grade != UNKNOWN_GRADE
            and result.confidence < self._confidence_floor
        ):
            log.debug(
                "downgrading low-confidence classification (log_type=%s, "
                "confidence=%.2f < floor=%.2f) to unknown",
                result.log_type,
                result.confidence,
                self._confidence_floor,
            )
            return Classification(
                log_type=UNKNOWN_LOG_TYPE,
                signal_grade=UNKNOWN_GRADE,
                tier_recommendation=UNKNOWN_TIER,
                confidence=result.confidence,
            )
        return result


def _warn_if_plaintext_remote(endpoint: str) -> None:
    """Log a warning if classifier traffic will leave the host in plaintext.

    Default `http://localhost:...` is fine — loopback never hits the wire.
    Pointing the classifier at a remote HTTP endpoint silently sends every
    classified line (including the raw syslog content) over plaintext.
    """
    if not endpoint.startswith("http://"):
        return
    from urllib.parse import urlparse

    host = (urlparse(endpoint).hostname or "").lower()
    loopback = {"localhost", "127.0.0.1", "::1"}
    if host in loopback:
        return
    log.warning(
        "classifier endpoint %s is plaintext HTTP and non-loopback — "
        "syslog content will leave this host unencrypted. Use an HTTPS "
        "endpoint or a localhost SSH tunnel.",
        endpoint,
    )


def _validate(parsed: Any) -> Classification:
    """Strict schema validation. Anything off → unknown."""
    if not isinstance(parsed, dict):
        return Classification.unknown()

    log_type = parsed.get("log_type")
    grade = parsed.get("signal_grade")
    tier = parsed.get("tier_recommendation")
    confidence = parsed.get("confidence")

    if not isinstance(log_type, str) or not log_type.strip():
        return Classification.unknown()
    if grade not in VALID_SIGNAL_GRADES:
        return Classification.unknown()
    if tier not in VALID_TIERS:
        return Classification.unknown()
    if not isinstance(confidence, (int, float)) or isinstance(confidence, bool):
        return Classification.unknown()
    if not 0.0 <= float(confidence) <= 1.0:
        return Classification.unknown()

    return Classification(
        log_type=log_type.strip()[:64],
        signal_grade=grade,
        tier_recommendation=tier,
        confidence=float(confidence),
    )
