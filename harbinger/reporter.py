"""Profile report renderer.

Reads ``Accumulator`` state over a period and renders:

  - JSON (machine-readable)  ← public, stable across v0.1.x
  - Markdown (human-readable) ← internal layout; subject to change

The JSON shape is the public output contract — see ``docs/schema.md`` and
``harbinger/schema/profile.schema.json``. Tools should consume the JSON;
the Markdown is for human readers and its section structure is not
stable.

v0.1 emits Azure *meterage* — GB/day projected per ``(source, log_type)`` —
which is the raw billable unit for Microsoft Sentinel ingestion. Monetary
cost projection (£/$/€) is intentionally deferred to v0.3 where pricing
will be hardcoded with a "valid as of" docstring (later switching to the
Azure Retail Prices API in v0.5+).
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from . import pricing
from .accumulator import Accumulator, WindowRow

# Lower rank = preferred when breaking ties between equally-frequent labels.
_GRADE_RANK = {"high": 0, "medium": 1, "low": 2, "noise": 3, "unknown": 4}
_TIER_RANK = {"analytics": 0, "basic": 1, "auxiliary": 2, "unknown": 3}
_NOISE_GRADES = frozenset({"low", "noise"})

# Azure-billing GB = 10^9 bytes (decimal), not GiB. Sentinel and most Azure
# meters bill per decimal GB; using GiB here would underreport projected
# spend by ~7 %.
_BYTES_PER_GB = 1_000_000_000

# v0.4 schema cap: keep the top N event_ids per row. NXLog/Winlogbeat
# from a typical Windows estate generates hundreds of distinct EventIDs;
# the long tail is uninteresting for tier classification. 20 keeps the
# common Security/Sysmon/Defender IDs visible without inflating
# profile.json byte size on every Windows-heavy source.
_WINDOWS_TOP_EVENT_IDS = 20


@dataclass
class CostBreakdown:
    by_tier: dict[str, float]
    for_recommended_tier: float


@dataclass
class WindowsBreakdown:
    """v0.4 schema: Windows event semantics aggregated per (source, log_type).

    Present when at least one event in the (source, log_type) row carried
    a Windows event JSON payload (NXLog or Winlogbeat). Omitted entirely
    on rows where every event was non-Windows traffic — so a pure-Linux
    deployment renders identical-looking reports to v0.3-era output.
    """

    top_event_ids: dict[str, int]
    channels: dict[str, int]
    providers: dict[str, int]


@dataclass
class SourceReport:
    source: str
    log_type: str
    event_count: int
    byte_count: int
    gb_per_day_projection: float
    severity_distribution: dict[str, int]
    signal_grade: str
    tier_recommendation: str
    average_confidence: float
    sample_message: str | None
    estimated_monthly_cost: CostBreakdown
    flags: dict[str, int]
    # v0.4 schema: optional sub-struct. None on (source, log_type)
    # rows that observed zero Windows events — keeps the JSON tight
    # for the dominant non-Windows case.
    windows: WindowsBreakdown | None = None


@dataclass
class PricingMetadata:
    currency: str
    as_of: str
    region: str


@dataclass
class ProfileReport:
    generated_at: str
    window_start: str
    window_end: str
    duration_seconds: int
    total_events: int
    total_bytes: int
    total_sources: int
    pricing: PricingMetadata
    tier_savings_usd_per_month: float
    anomalies: dict[str, int]
    sources: list[SourceReport]
    noise_sources: list[SourceReport]


def render(
    accumulator: Accumulator,
    period_start: datetime,
    period_end: datetime,
) -> ProfileReport:
    """Aggregate accumulator windows that fall in ``[period_start, period_end]``."""
    if period_end < period_start:
        raise ValueError("period_end must not be earlier than period_start")

    start_ts = int(period_start.timestamp())
    end_ts = int(period_end.timestamp())
    duration_s = max(1, end_ts - start_ts)

    grouped: dict[tuple[str, str], list[WindowRow]] = {}
    for row in accumulator.query_period(start_ts, end_ts):
        grouped.setdefault((row.source, row.log_type), []).append(row)

    sources: list[SourceReport] = []
    total_anomalies: Counter[str] = Counter()
    for (source, log_type), rows in grouped.items():
        event_count = sum(r.event_count for r in rows)
        byte_count = sum(r.byte_count for r in rows)
        sev_dist: Counter[str] = Counter()
        sig_dist: Counter[str] = Counter()
        tier_dist: Counter[str] = Counter()
        flags_dist: Counter[str] = Counter()
        # v0.4: Windows histograms aggregated across windows in this row.
        # Stay empty for non-Windows traffic — the resulting WindowsBreakdown
        # is set to None on the SourceReport (kept out of the JSON) below.
        event_id_dist: Counter[str] = Counter()
        channel_dist: Counter[str] = Counter()
        provider_dist: Counter[str] = Counter()
        confidence_sum = 0.0
        sample: str | None = None
        for r in rows:
            sev_dist.update(r.severity_histogram)
            sig_dist.update(r.signal_grade_histogram)
            tier_dist.update(r.tier_histogram)
            flags_dist.update(r.flags_histogram)
            event_id_dist.update(r.event_id_histogram)
            channel_dist.update(r.channel_histogram)
            provider_dist.update(r.provider_histogram)
            confidence_sum += r.confidence_sum
            if sample is None and r.sample_message:
                sample = r.sample_message

        gb_per_day = (
            byte_count / duration_s * 86400 / _BYTES_PER_GB if event_count else 0.0
        )
        avg_conf = confidence_sum / event_count if event_count else 0.0

        dom_signal = _dominant(sig_dist, _GRADE_RANK)
        dom_tier = _dominant(tier_dist, _TIER_RANK)

        cost_by_tier = pricing.monthly_cost_by_tier(byte_count, duration_s)
        # Unknown classifier output is conservatively priced at the
        # Analytics tier — that's the worst-case Sentinel rate, so the
        # operator's surprise is bounded if the model failed.
        if dom_tier in cost_by_tier:
            cost_recommended = cost_by_tier[dom_tier]
        else:
            cost_recommended = cost_by_tier["analytics"]

        total_anomalies.update(flags_dist)
        # v0.4: build the Windows breakdown only when this row actually
        # saw Windows events. Empty histograms across event_id, channel,
        # AND provider → this is a non-Windows row → keep `windows=None`
        # so the JSON skips the field entirely.
        windows_breakdown: WindowsBreakdown | None = None
        if event_id_dist or channel_dist or provider_dist:
            top_ids = dict(event_id_dist.most_common(_WINDOWS_TOP_EVENT_IDS))
            windows_breakdown = WindowsBreakdown(
                top_event_ids=top_ids,
                channels=dict(channel_dist),
                providers=dict(provider_dist),
            )
        sources.append(
            SourceReport(
                source=source,
                log_type=log_type,
                event_count=event_count,
                byte_count=byte_count,
                gb_per_day_projection=round(gb_per_day, 6),
                severity_distribution=dict(sev_dist),
                signal_grade=dom_signal,
                tier_recommendation=dom_tier,
                average_confidence=round(avg_conf, 3),
                sample_message=sample,
                estimated_monthly_cost=CostBreakdown(
                    by_tier=cost_by_tier,
                    for_recommended_tier=cost_recommended,
                ),
                flags=dict(flags_dist),
                windows=windows_breakdown,
            )
        )

    sources.sort(key=lambda s: s.event_count, reverse=True)
    noise_sources = [s for s in sources if s.signal_grade in _NOISE_GRADES][:10]

    # tier_savings: what the operator would save by adopting our
    # recommendations vs an Analytics-everywhere baseline.
    tier_savings = round(
        sum(
            max(
                0.0,
                s.estimated_monthly_cost.by_tier.get("analytics", 0.0)
                - s.estimated_monthly_cost.for_recommended_tier,
            )
            for s in sources
        ),
        2,
    )

    return ProfileReport(
        generated_at=datetime.now(timezone.utc).isoformat(),
        window_start=_to_utc_iso(period_start),
        window_end=_to_utc_iso(period_end),
        duration_seconds=duration_s,
        total_events=sum(s.event_count for s in sources),
        total_bytes=sum(s.byte_count for s in sources),
        total_sources=len(sources),
        pricing=PricingMetadata(
            currency=pricing.CURRENCY,
            as_of=pricing.AS_OF,
            region=pricing.REGION,
        ),
        tier_savings_usd_per_month=tier_savings,
        anomalies=dict(total_anomalies),
        sources=sources,
        noise_sources=noise_sources,
    )


def to_json(report: ProfileReport, indent: int = 2) -> str:
    return json.dumps(asdict(report), indent=indent, default=str)


def to_markdown(report: ProfileReport) -> str:
    template = _jinja_env().get_template("report.md.j2")
    return template.render(report=asdict(report))


def write_report(report: ProfileReport, output_dir: Path) -> dict[str, Path]:
    """Write profile.json + profile.md into ``output_dir``."""
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "profile.json"
    md_path = output_dir / "profile.md"
    json_path.write_text(to_json(report), encoding="utf-8")
    md_path.write_text(to_markdown(report), encoding="utf-8")
    return {"json": json_path, "markdown": md_path}


_DURATION_RE = re.compile(r"^\s*(\d+)\s*([smhdw])\s*$")
_DURATION_UNITS = {
    "s": "seconds",
    "m": "minutes",
    "h": "hours",
    "d": "days",
    "w": "weeks",
}


def parse_duration(value: str) -> timedelta:
    """Parse compact durations like ``30m``, ``2h``, ``1d``, ``1w``."""
    match = _DURATION_RE.match(value.lower())
    if not match:
        raise ValueError(
            f"invalid duration {value!r}; expected formats like 30m, 2h, 1d, 1w"
        )
    return timedelta(**{_DURATION_UNITS[match.group(2)]: int(match.group(1))})


# -- internals ---------------------------------------------------------------


def _dominant(distribution: Counter[str], rank: dict[str, int]) -> str:
    if not distribution:
        return "unknown"
    # Sort by (count desc, rank asc). Highest-frequency label wins; ties
    # broken by the canonical ordering (high beats medium beats low, etc.)
    # so "high|medium" 50/50 doesn't produce a non-deterministic answer.
    return max(
        distribution.items(),
        key=lambda kv: (kv[1], -rank.get(kv[0], 99)),
    )[0]


def _to_utc_iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _jinja_env() -> Environment:
    # Templates ship under <repo>/templates relative to the harbinger package.
    template_dir = Path(__file__).resolve().parent.parent / "templates"
    return Environment(
        loader=FileSystemLoader(template_dir),
        autoescape=select_autoescape(["html", "htm", "xml"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )
