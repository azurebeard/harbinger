"""YAML configuration loader.

Schema is intentionally narrow for v0.1 — only the listener block is wired up.
Classifier / accumulator / reporter sections are reserved and will be added
as those modules land.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass
class ListenerConfig:
    # Bind to loopback by default — the dominant deployment is a sidecar
    # alongside rsyslog/syslog-ng on the same host. Set to "0.0.0.0" only
    # when intentionally collecting from remote hosts.
    bind: str = "127.0.0.1"
    port: int = 1514
    transport: str = "udp"  # "udp" | "tcp" | "both"

    # Maximum simultaneous TCP connections. Connections beyond this are
    # accepted at the kernel level then closed immediately. Resolves
    # SEC-L-01 (v0.1.1).
    max_tcp_connections: int = 256

    # Per-source-IP rate cap. 0 disables rate limiting. Defaults are
    # generous: 1000 events/sec sustained, 2000 burst. The point is
    # fairness — preventing a single sender from starving others — not
    # throttling typical traffic. Resolves SEC-L-04 (v0.1.1).
    rate_limit_per_source: float = 1000.0
    rate_limit_burst: float = 2000.0

    # Multiline event joining (v0.3). When > 0, continuation lines (lines
    # starting with whitespace per RFC 3164 §4.1.3) are joined into the
    # previous event from the same source. The value is the maximum time
    # an event waits for follow-on lines before being yielded — that's
    # the latency the join introduces. 0 disables (default).
    multiline_join_window_seconds: float = 0.0

    # Maximum distinct sources held in the multiline-join pending buffer.
    # When exceeded, the oldest entry is evicted (LRU) and yielded with
    # a logged warning. Resolves SEC-OBS-2 (v0.4).
    max_pending_multiline_sources: int = 1000

    # v0.6.4: defensive in-process drop list. Events whose ``app_name``
    # (the syslog TAG / RFC 5424 APP-NAME, equivalent to rsyslog's
    # ``$programname`` property) appears in this list are silently
    # dropped at the listener before they reach the parser queue. Empty
    # by default — the primary defense against the Harbinger -> Ollama
    # feedback loop is the rsyslog-level filter set up by
    # ``setup-syslog-server.sh``; this is the belt-and-braces fallback
    # for operators who run the listener without that script (e.g. by
    # pointing another collector directly at Harbinger). Useful values
    # for a co-resident Harbinger+Ollama deployment:
    # ``["ollama", "harbinger"]``.
    #
    # Limitation: in multiline-join mode, a continuation line that
    # arrives after the joined event's first line has been filtered may
    # be mis-attributed to whatever other pending event shares the same
    # source IP. This is inherent to RFC 3164 multiline semantics —
    # continuation lines carry no programname — and matches existing
    # behaviour for unfiltered events from interleaved senders.
    drop_programnames: list[str] = field(default_factory=list)


@dataclass
class ClassifierConfig:
    # Ollama HTTP endpoint. Localhost-only by default — never widen this
    # without considering the egress and trust implications.
    endpoint: str = "http://localhost:11434"
    model: str = "phi4-mini"
    # v0.6.1: raised from 10 → 30s. Cold-start on small CPU VMs can take
    # 8-25s on the first event before the model warms. After warmup most
    # calls finish in 1-5s; the long timeout only matters during warmup.
    timeout_seconds: float = 30.0
    cache_size: int = 4096

    # v0.7.0: results from the model with confidence below this floor are
    # downgraded to the "unknown" tier/grade. Motivated by a 70-min live
    # test where the model returned 0.881 confidence for `kernel-network`
    # on an Ollama internal log line — confidently wrong on patterns it
    # had no few-shot example for. The floor lets the operator decide how
    # much hallucinated classification is acceptable. 0.0 disables the
    # downgrade (preserves v0.6.x behaviour). Recommended 0.5–0.7.
    confidence_floor: float = 0.6

    # v0.7.0: event bodies longer than this are truncated before being
    # sent to the model. Real syslog rarely needs > 1024 chars for
    # accurate classification, and small CPU models pay a roughly linear
    # cost in input length. The truncation applies only to the prompt
    # input; ``event.raw`` is preserved unchanged in the accumulator
    # and bytes accounting is unaffected. 0 disables truncation.
    max_body_chars: int = 1024

    # v0.7.0: when True, ``harbinger run`` performs one synthetic
    # classification before opening the listener so the first real event
    # sees warm-model latency (~3-5s) instead of cold-start latency
    # (8-25s on small CPU VMs). Preflight failure is logged but not
    # fatal — the pipeline proceeds and absorbs the warm-up cost on
    # the first real event instead, matching v0.6.x behaviour.
    preflight: bool = True


@dataclass
class AccumulatorConfig:
    # SQLite path. Use ":memory:" for ephemeral runs (no retention applies).
    database: str = "data/harbinger.sqlite"
    # Window bucket size in seconds. Default 300 (5 minutes).
    window_seconds: int = 300
    # Retention cap: percentage of total disk size, clamped to [floor, ceiling].
    max_disk_percent: float = 2.0
    min_size_bytes: int = 100 * 1024 * 1024  # 100 MB
    max_size_bytes: int = 5 * 1024 * 1024 * 1024  # 5 GB
    # How often to check the retention threshold (every N inserts).
    retention_check_interval: int = 1000


@dataclass
class PricingConfig:
    # v0.5: live Azure Retail Prices API with local cache + bundled fallback.
    # The first `harbinger report` call writes the cache; subsequent calls
    # within `ttl_seconds` reuse it. `harbinger refresh-pricing` forces a
    # refetch on demand. v0.6: cache_path is augmented at runtime with the
    # configured region — e.g. "data/pricing-cache.json" becomes
    # "data/pricing-cache.uksouth.json" so multiple regions don't fight
    # over the same cache.
    cache_path: str = "data/pricing-cache.json"
    ttl_seconds: int = 7 * 86400  # 7 days
    # Skip the network entirely when True. Useful for air-gapped systems
    # and CI; equivalent to setting HARBINGER_PRICING_OFFLINE=1 in env.
    offline: bool = False

    # v0.6: multi-region. ARM region name passed to the Retail Prices API
    # filter. Default "uksouth" for backwards compatibility with v0.5.
    region: str = "uksouth"

    # v0.6: multi-currency. The Retail Prices API returns USD; the operator
    # supplies a conversion factor to render the report in their preferred
    # currency. ``currency`` selects the entry from ``currency_conversions``.
    # Default behaviour is unchanged from v0.5: USD with conversion 1.0.
    currency: str = "USD"
    currency_conversions: dict[str, float] = field(
        default_factory=lambda: {"USD": 1.0}
    )

    # v0.8.0: optional FX cache populated by `harbinger refresh-fx` from
    # the Frankfurter API (free, no key, ECB-sourced). Acts as a fallback
    # for currencies NOT in `currency_conversions` — that map always wins.
    # Operators who want fixed FX for audit / compliance reasons keep
    # editing `currency_conversions` and never touch these knobs.
    # Operators who want hands-off behaviour run `harbinger refresh-fx`
    # on a schedule and leave the conversion map empty.
    fx_cache_path: str = "data/fx-cache.json"
    # 1 day default — FX moves daily; ECB updates on TARGET working days.
    fx_ttl_seconds: int = 86400
    # Mirror the pricing.offline knob — skips the network on report.
    # Explicit `harbinger refresh-fx` bypasses this regardless.
    fx_offline: bool = False
    # Base currency the cache holds rates for. The Retail Prices API
    # already returns USD; matching the FX base to USD keeps the
    # conversion math single-step.
    fx_base: str = "USD"
    # Configurable so air-gapped operators can mirror Frankfurter
    # internally or swap in a different ECB-compatible provider.
    fx_api_url: str = "https://api.frankfurter.app/latest"


@dataclass
class Config:
    listener: ListenerConfig = field(default_factory=ListenerConfig)
    classifier: ClassifierConfig = field(default_factory=ClassifierConfig)
    accumulator: AccumulatorConfig = field(default_factory=AccumulatorConfig)
    pricing: PricingConfig = field(default_factory=PricingConfig)


def load_config(path: Path | str | None) -> Config:
    """Load configuration from a YAML file. Missing path returns defaults."""
    if path is None:
        return Config()
    p = Path(path)
    if not p.exists():
        return Config()
    with p.open("r", encoding="utf-8") as fh:
        raw: dict[str, Any] = yaml.safe_load(fh) or {}
    listener = ListenerConfig(**(raw.get("listener") or {}))
    classifier = ClassifierConfig(**(raw.get("classifier") or {}))
    accumulator = AccumulatorConfig(**(raw.get("accumulator") or {}))
    pricing = PricingConfig(**(raw.get("pricing") or {}))
    return Config(
        listener=listener,
        classifier=classifier,
        accumulator=accumulator,
        pricing=pricing,
    )
