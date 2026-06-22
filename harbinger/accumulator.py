"""Time-windowed profile accumulator (SQLite-backed).

**Internal module.** The SQLite schema, column names, and JSON encoding
of the histogram fields are implementation details — they may change
without notice in any release. Consume ``profile.json`` from
``harbinger report`` to read accumulator state; do not query the
database directly.

Persists per-``(source, log_type, window_start)`` rollups so the reporter
can render volume / signal / tier views over an observation period.

Bucketing uses *record-time* (``time.time()`` when ``record()`` is called),
not the parsed event timestamp. RFC 3164 timestamps lack year information
and arrive from untrusted senders — relying on them for bucketing would
let a misconfigured or malicious source skew the windowing.

Retention is bounded as a percentage of total disk size, with a floor and
ceiling so neither tiny VMs nor large servers misbehave (per Phase 1
planning decision D5). When the database exceeds the cap we evict the
oldest 10 % of windows and ``VACUUM`` to reclaim space.
"""

from __future__ import annotations

import json
import logging
import shutil
import sqlite3
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from .classifier import Classification
from .parser import SyslogEvent

log = logging.getLogger(__name__)


# Defaults for D5 retention policy.
DEFAULT_WINDOW_SECONDS = 300
DEFAULT_MAX_DISK_PERCENT = 2.0
DEFAULT_MIN_SIZE_BYTES = 100 * 1024 * 1024  # 100 MB floor
DEFAULT_MAX_SIZE_BYTES = 5 * 1024 * 1024 * 1024  # 5 GB ceiling
DEFAULT_RETENTION_CHECK_INTERVAL = 1000


_SCHEMA = """
CREATE TABLE IF NOT EXISTS events_window (
    source                  TEXT    NOT NULL,
    log_type                TEXT    NOT NULL,
    window_start            INTEGER NOT NULL,
    event_count             INTEGER NOT NULL DEFAULT 0,
    byte_count              INTEGER NOT NULL DEFAULT 0,
    severity_histogram      TEXT    NOT NULL DEFAULT '{}',
    signal_grade_histogram  TEXT    NOT NULL DEFAULT '{}',
    tier_histogram          TEXT    NOT NULL DEFAULT '{}',
    flags_histogram         TEXT    NOT NULL DEFAULT '{}',
    confidence_sum          REAL    NOT NULL DEFAULT 0.0,
    first_seen              INTEGER NOT NULL,
    last_seen               INTEGER NOT NULL,
    sample_message          TEXT,
    -- v0.9.0: Windows event histograms. Empty '{}' for non-Windows
    -- traffic — existing v0.8.x rows continue to work unchanged
    -- because they default to '{}' on read.
    event_id_histogram      TEXT    NOT NULL DEFAULT '{}',
    channel_histogram       TEXT    NOT NULL DEFAULT '{}',
    provider_histogram      TEXT    NOT NULL DEFAULT '{}',
    PRIMARY KEY (source, log_type, window_start)
);

CREATE INDEX IF NOT EXISTS idx_events_window_start
    ON events_window(window_start);
"""

# v0.9.0: ALTER TABLE migrations for accumulator databases created by
# v0.8.x or earlier. CREATE TABLE IF NOT EXISTS is a no-op when the
# table exists with the OLD column set, so we explicitly ADD COLUMN
# any missing v0.9.0 columns. Idempotent: re-running is safe (the
# pragma_table_info check skips columns that already exist).
_V090_NEW_COLUMNS = [
    ("event_id_histogram", "TEXT NOT NULL DEFAULT '{}'"),
    ("channel_histogram", "TEXT NOT NULL DEFAULT '{}'"),
    ("provider_histogram", "TEXT NOT NULL DEFAULT '{}'"),
]


@dataclass(frozen=True)
class WindowRow:
    source: str
    log_type: str
    window_start: int
    event_count: int
    byte_count: int
    severity_histogram: dict[str, int]
    signal_grade_histogram: dict[str, int]
    tier_histogram: dict[str, int]
    flags_histogram: dict[str, int]
    confidence_sum: float
    first_seen: int
    last_seen: int
    sample_message: str | None
    # v0.9.0: Windows event histograms. Empty dicts for non-Windows
    # traffic. event_id keys are stringified ints (JSON dict keys can
    # only be strings) — reporter casts back to int where needed.
    event_id_histogram: dict[str, int] = field(default_factory=dict)
    channel_histogram: dict[str, int] = field(default_factory=dict)
    provider_histogram: dict[str, int] = field(default_factory=dict)

    @property
    def average_confidence(self) -> float:
        return self.confidence_sum / self.event_count if self.event_count else 0.0


class Accumulator:
    """SQLite-backed time-windowed profile state.

    Single-writer assumption: in the v0.1 pipeline only the accumulator
    task writes to this database, so the sync ``sqlite3`` driver suffices.
    Read concurrency from the reporter is handled via WAL mode.
    """

    def __init__(
        self,
        database: str | Path = ":memory:",
        window_seconds: int = DEFAULT_WINDOW_SECONDS,
        max_disk_percent: float = DEFAULT_MAX_DISK_PERCENT,
        min_size_bytes: int = DEFAULT_MIN_SIZE_BYTES,
        max_size_bytes: int = DEFAULT_MAX_SIZE_BYTES,
        retention_check_interval: int = DEFAULT_RETENTION_CHECK_INTERVAL,
        clock: callable = time.time,
    ) -> None:
        if window_seconds <= 0:
            raise ValueError(f"window_seconds must be > 0, got {window_seconds}")
        self._database = str(database)
        self._window_seconds = window_seconds
        self._max_disk_percent = max_disk_percent
        self._min_size_bytes = min_size_bytes
        self._max_size_bytes = max_size_bytes
        self._retention_check_interval = max(1, retention_check_interval)
        self._clock = clock
        self._conn = sqlite3.connect(self._database, isolation_level=None)
        self._records_since_check = 0
        self._setup()

    # -- public API ----------------------------------------------------------

    def record(self, event: SyslogEvent, classification: Classification) -> None:
        """Fold one classified event into the rollup for its window."""
        now = int(self._clock())
        window_start = (now // self._window_seconds) * self._window_seconds
        source = event.hostname or "unknown"
        log_type = classification.log_type or "unknown"
        severity = event.severity or "unknown"
        message = event.message or ""
        byte_count = len(event.raw.encode("utf-8")) if event.raw else 0

        # v0.9.0: extract Windows event semantics for the histograms.
        # Each is None on non-Windows traffic — _bump_opt skips Nones,
        # so the histograms stay empty for the dominant Linux-syslog case.
        win = event.windows
        win_event_id_str = str(win.event_id) if win and win.event_id is not None else None
        win_channel = win.channel if win else None
        win_provider = win.provider if win else None

        cur = self._conn.execute(
            """SELECT event_count, byte_count, severity_histogram,
                      signal_grade_histogram, tier_histogram, flags_histogram,
                      confidence_sum, first_seen, sample_message,
                      event_id_histogram, channel_histogram, provider_histogram
               FROM events_window
               WHERE source = ? AND log_type = ? AND window_start = ?""",
            (source, log_type, window_start),
        )
        row = cur.fetchone()

        event_flags = list(event.flags or ())

        if row is None:
            sev_hist = {severity: 1}
            sig_hist = {classification.signal_grade: 1}
            tier_hist = {classification.tier_recommendation: 1}
            flags_hist: dict[str, int] = {}
            for f in event_flags:
                flags_hist[f] = flags_hist.get(f, 0) + 1
            event_id_hist = _bump_opt({}, win_event_id_str)
            channel_hist = _bump_opt({}, win_channel)
            provider_hist = _bump_opt({}, win_provider)
            self._conn.execute(
                """INSERT INTO events_window
                   (source, log_type, window_start, event_count, byte_count,
                    severity_histogram, signal_grade_histogram, tier_histogram,
                    flags_histogram, confidence_sum, first_seen, last_seen,
                    sample_message,
                    event_id_histogram, channel_histogram, provider_histogram)
                   VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    source,
                    log_type,
                    window_start,
                    byte_count,
                    json.dumps(sev_hist),
                    json.dumps(sig_hist),
                    json.dumps(tier_hist),
                    json.dumps(flags_hist),
                    classification.confidence,
                    now,
                    now,
                    message[:500],
                    json.dumps(event_id_hist),
                    json.dumps(channel_hist),
                    json.dumps(provider_hist),
                ),
            )
        else:
            (
                count,
                bytes_,
                sev_json,
                sig_json,
                tier_json,
                flags_json,
                conf_sum,
                first_seen,
                sample,
                event_id_json,
                channel_json,
                provider_json,
            ) = row
            sev_hist = _bump(json.loads(sev_json), severity)
            sig_hist = _bump(json.loads(sig_json), classification.signal_grade)
            tier_hist = _bump(json.loads(tier_json), classification.tier_recommendation)
            flags_hist = json.loads(flags_json)
            for f in event_flags:
                flags_hist[f] = flags_hist.get(f, 0) + 1
            event_id_hist = _bump_opt(json.loads(event_id_json or "{}"), win_event_id_str)
            channel_hist = _bump_opt(json.loads(channel_json or "{}"), win_channel)
            provider_hist = _bump_opt(json.loads(provider_json or "{}"), win_provider)
            self._conn.execute(
                """UPDATE events_window
                   SET event_count = ?,
                       byte_count = ?,
                       severity_histogram = ?,
                       signal_grade_histogram = ?,
                       tier_histogram = ?,
                       flags_histogram = ?,
                       confidence_sum = ?,
                       last_seen = ?,
                       sample_message = COALESCE(sample_message, ?),
                       event_id_histogram = ?,
                       channel_histogram = ?,
                       provider_histogram = ?
                   WHERE source = ? AND log_type = ? AND window_start = ?""",
                (
                    count + 1,
                    bytes_ + byte_count,
                    json.dumps(sev_hist),
                    json.dumps(sig_hist),
                    json.dumps(tier_hist),
                    json.dumps(flags_hist),
                    conf_sum + classification.confidence,
                    now,
                    sample if sample else message[:500],
                    json.dumps(event_id_hist),
                    json.dumps(channel_hist),
                    json.dumps(provider_hist),
                    source,
                    log_type,
                    window_start,
                ),
            )

        self._records_since_check += 1
        if self._records_since_check >= self._retention_check_interval:
            self._records_since_check = 0
            self._enforce_retention()

    def query_period(self, start: int, end: int) -> Iterator[WindowRow]:
        """Yield WindowRow for every window with activity overlapping ``[start, end]``.

        A window matches if any event landed in the period — so a window
        whose ``window_start`` falls before ``start`` but received its last
        event after ``start`` is still returned (the report "last 5 minutes"
        must include in-flight rollups, not just windows that started in
        that period).
        """
        cur = self._conn.execute(
            """SELECT source, log_type, window_start, event_count, byte_count,
                      severity_histogram, signal_grade_histogram, tier_histogram,
                      flags_histogram, confidence_sum, first_seen, last_seen,
                      sample_message,
                      event_id_histogram, channel_histogram, provider_histogram
               FROM events_window
               WHERE last_seen >= ? AND first_seen <= ?
               ORDER BY window_start ASC, event_count DESC""",
            (start, end),
        )
        for row in cur:
            yield WindowRow(
                source=row[0],
                log_type=row[1],
                window_start=row[2],
                event_count=row[3],
                byte_count=row[4],
                severity_histogram=json.loads(row[5]),
                signal_grade_histogram=json.loads(row[6]),
                tier_histogram=json.loads(row[7]),
                flags_histogram=json.loads(row[8]),
                confidence_sum=row[9],
                first_seen=row[10],
                last_seen=row[11],
                sample_message=row[12],
                event_id_histogram=json.loads(row[13] or "{}"),
                channel_histogram=json.loads(row[14] or "{}"),
                provider_histogram=json.loads(row[15] or "{}"),
            )

    def total_events(self) -> int:
        cur = self._conn.execute("SELECT COALESCE(SUM(event_count), 0) FROM events_window")
        return cur.fetchone()[0]

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> Accumulator:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- internals -----------------------------------------------------------

    def _setup(self) -> None:
        # WAL gives concurrent reads from the reporter without blocking
        # writes from the pipeline. NORMAL synchronous trades a small
        # crash-recovery window for noticeably better write throughput —
        # acceptable for an observe-only profiler.
        if self._database != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.executescript(_SCHEMA)
        # v0.9.0: bring v0.8.x-or-earlier databases up to the current
        # column set. CREATE TABLE IF NOT EXISTS above is a no-op when
        # the table already exists, so we explicitly add any missing
        # columns. Idempotent — re-running against an up-to-date schema
        # is a no-op too.
        self._migrate_v090()

    def _migrate_v090(self) -> None:
        existing = {
            row[1] for row in self._conn.execute("PRAGMA table_info(events_window)")
        }
        for column_name, column_def in _V090_NEW_COLUMNS:
            if column_name in existing:
                continue
            log.info("accumulator: adding column %s (v0.9.0 migration)", column_name)
            self._conn.execute(
                f"ALTER TABLE events_window ADD COLUMN {column_name} {column_def}"
            )

    def _enforce_retention(self) -> None:
        if self._database == ":memory:":
            return
        db_path = Path(self._database)
        if not db_path.exists():
            return

        try:
            disk_total = shutil.disk_usage(db_path.parent).total
        except OSError as exc:
            log.warning("retention check failed to stat disk: %s", exc)
            return

        cap = int(disk_total * self._max_disk_percent / 100)
        cap = max(self._min_size_bytes, min(cap, self._max_size_bytes))

        current = db_path.stat().st_size
        if current < cap:
            return

        # Evict oldest 10 % of windows. floor at one row.
        total_rows = self._conn.execute(
            "SELECT COUNT(*) FROM events_window"
        ).fetchone()[0]
        if total_rows == 0:
            return
        evict_count = max(1, total_rows // 10)
        cutoff_row = self._conn.execute(
            "SELECT window_start FROM events_window ORDER BY window_start ASC LIMIT 1 OFFSET ?",
            (evict_count,),
        ).fetchone()
        if cutoff_row is None:
            return
        cutoff = cutoff_row[0]

        log.info(
            "retention: db=%d bytes cap=%d → evicting %d oldest rows (window_start < %d)",
            current,
            cap,
            evict_count,
            cutoff,
        )
        self._conn.execute("DELETE FROM events_window WHERE window_start < ?", (cutoff,))
        # VACUUM reclaims space; can be slow on big DBs, but the cap keeps it bounded.
        self._conn.execute("VACUUM")


def _bump(histogram: dict[str, int], key: str) -> dict[str, int]:
    histogram[key] = histogram.get(key, 0) + 1
    return histogram


def _bump_opt(histogram: dict[str, int], key: str | None) -> dict[str, int]:
    """Bump only when key is a non-None, non-empty string. Used for Windows
    histograms so non-Windows events leave the dicts empty.
    """
    if key:
        histogram[key] = histogram.get(key, 0) + 1
    return histogram
