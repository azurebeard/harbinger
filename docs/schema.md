# Harbinger — Public Schema (v0.3)

This document is the canonical reference for the parts of Harbinger that external tools and operators can rely on to remain stable across the v0.1.x line.

**Stability promise (v0.3.x):**

- Fields, types, and value enumerations defined here will not be removed or change meaning in a patch release.
- New fields may be added at any time. Consumers must ignore unknown fields.
- Anything not described here is internal and may change without notice.

The promise resets at minor versions (`v0.4.x`, `v1.0.x`). Breaking changes — including renaming or removing a documented field — are announced in [`CHANGELOG.md`](../CHANGELOG.md) under a clearly labelled minor release entry. v0.3 introduced `anomalies` (top-level) and per-source `flags` as additive fields on top of the v0.2 shape; the schema `$id` bumped to `profile-v0.3.json`.

---

## 1. `profile.json` — report output

Emitted by `harbinger report`. JSON Schema: [`harbinger/schema/profile.schema.json`](../harbinger/schema/profile.schema.json).

### Top-level shape

| Field | Type | Description |
|---|---|---|
| `generated_at` | string (date-time) | UTC ISO-8601 timestamp at which the report was rendered. |
| `window_start` | string (date-time) | Inclusive lower bound of the report period. |
| `window_end` | string (date-time) | Inclusive upper bound of the report period. |
| `duration_seconds` | integer ≥ 1 | `window_end - window_start`. Divisor for GB/day projections. |
| `total_events` | integer ≥ 0 | Sum of `event_count` across all source rows. |
| `total_bytes` | integer ≥ 0 | Sum of `byte_count` across all source rows. |
| `total_sources` | integer ≥ 0 | Distinct `(source, log_type)` pairs in the period. |
| `pricing` | object | Metadata about the rates used for `estimated_monthly_cost` numbers. See below. |
| `tier_savings_usd_per_month` | number ≥ 0 | Estimated monthly USD savings if every source were re-tiered to its recommended tier vs an Analytics-everywhere baseline. |
| `anomalies` | object | Aggregate parser-side anomaly counts across all sources. Keys: flag names; values: event counts. |
| `sources` | array of `SourceReport` | All rows, sorted by `event_count` descending. |
| `noise_sources` | array of `SourceReport`, max 10 | Top-10 rows where dominant `signal_grade ∈ {low, noise}`. |

### `pricing` (top-level metadata)

| Field | Type | Description |
|---|---|---|
| `currency` | string | ISO-4217 currency code. v0.2 always `"USD"`. |
| `as_of` | string (date) | Date the hardcoded rates were last verified. |
| `region` | string | Azure region the rates apply to. v0.2 always `"uksouth"`. |

### `SourceReport`

| Field | Type | Description |
|---|---|---|
| `source` | string | Hostname from the parsed event, falling back to the sender IP, then `"unknown"`. |
| `log_type` | string (≤ 64 chars) | Classifier-assigned kebab-case category. `"unknown"` if classification failed. |
| `event_count` | integer ≥ 0 | Events observed for this `(source, log_type)`. |
| `byte_count` | integer ≥ 0 | Total UTF-8 bytes observed for this row. |
| `gb_per_day_projection` | number ≥ 0 | `bytes / duration_seconds * 86400 / 10^9`. **Decimal GB**, not GiB — matches Azure billing meters. |
| `severity_distribution` | object | Map `severity → count` (e.g. `{"critical": 5, "warning": 100}`). |
| `signal_grade` | enum | `high \| medium \| low \| noise \| unknown`. Dominant value across observed events. Ties broken by rank order (high > medium > low > noise > unknown). |
| `tier_recommendation` | enum | `analytics \| basic \| auxiliary \| unknown`. Same tie-break logic. |
| `average_confidence` | number ∈ [0, 1] | Mean classifier confidence across the row's events. |
| `sample_message` | string \| null | First message seen for the row, truncated to 500 chars. |
| `estimated_monthly_cost` | object | Projected monthly USD cost for this row. See below. |
| `flags` | object | Counts of parser-side anomaly markers attributed to events in this row. Keys: flag names; values: event counts. |

### `SourceReport.estimated_monthly_cost`

| Field | Type | Description |
|---|---|---|
| `by_tier` | object | Map of tier → projected monthly USD. Always contains `analytics`, `basic`, `auxiliary`. |
| `for_recommended_tier` | number ≥ 0 | Projected monthly USD on the row's `tier_recommendation`. Falls back to the Analytics rate if the recommendation is `"unknown"` (conservative — no surprises). |

### Notes

- v0.2 adds **monetary cost projection** alongside the v0.1 GB/day meterage. Numbers are USD, **UK South region only**, and based on hardcoded illustrative rates. See [`harbinger/pricing.py`](../harbinger/pricing.py) for the underlying values; regenerate via `python scripts/refresh-pricing.py`.
- Multi-region and multi-currency support is on the roadmap (post-v0.3).
- `tier_recommendation = "unknown"` rows are conservatively priced at the Analytics tier — worst-case spend, never an under-estimate.
- `noise_sources` is a convenience subset of `sources` — every entry there also appears in `sources`.
- v0.3 anomaly flag names: `missing_priority`, `unknown_format`, `future_timestamp`, `oversized_message`, `malformed_structured_data`. Values are event counts. Future flag names will be added as additive entries — consumers must ignore unknown keys.

---

## 2. CLI surface

The shape of these commands is stable across v0.1.x. New flags and commands may be added.

### `harbinger run`

Drives the observe-mode pipeline.

```
harbinger run [--config PATH] [--log-level LEVEL]
              [--echo-events] [--heartbeat SECONDS] [--workers N]
```

| Flag | Type | Default | Stability |
|---|---|---|---|
| `--config / -c` | path | `config/harbinger.yaml` | stable |
| `--log-level / -l` | string | `INFO` | stable |
| `--echo-events` | flag | off | stable |
| `--heartbeat` | float | `30.0` | stable |
| `--workers / -w` | int | `2` | stable |

Stdout: empty by default. With `--echo-events`, one parsed-event JSON object per line. Stderr: heartbeat + log messages.

### `harbinger report`

Renders a profile report.

```
harbinger report [--config PATH] [--since DURATION] [--output-dir PATH]
```

| Flag | Type | Default | Stability |
|---|---|---|---|
| `--config / -c` | path | `config/harbinger.yaml` | stable |
| `--since / -s` | duration | `1h` | stable |
| `--output-dir / -o` | path | `./reports` | stable |

Duration syntax: `\d+[smhdw]` (e.g. `30m`, `2h`, `1d`, `1w`).

Output: writes `profile.json` and `profile.md` into `<output-dir>/<UTC-timestamp>/`.

### `harbinger version`

Prints the package version on stdout.

---

## 3. Configuration file (YAML)

Path: passed via `--config`. Default: `config/harbinger.yaml`.

All keys are optional — defaults apply when a key is missing.

```yaml
listener:
  bind: "127.0.0.1"          # Bind address. Loopback by default.
  port: 1514                 # Unprivileged port; 514 requires root.
  transport: "udp"           # "udp" | "tcp" | "both"

classifier:
  endpoint: "http://localhost:11434"   # Ollama HTTP endpoint
  model: "phi4-mini"                   # Local Ollama model
  timeout_seconds: 10.0                # Per-event classification timeout
  cache_size: 4096                     # In-memory LRU cache size

accumulator:
  database: "data/harbinger.sqlite"    # SQLite path or ":memory:"
  window_seconds: 300                  # Rollup bucket size
  max_disk_percent: 2.0                # Retention cap, % of total disk
  min_size_bytes: 104857600            # 100 MB floor
  max_size_bytes: 5368709120           # 5 GB ceiling
  retention_check_interval: 1000       # Check every N records
```

| Section | Stability |
|---|---|
| `listener.*` | stable |
| `classifier.*` | stable |
| `accumulator.*` | stable |

---

## 4. Internal — explicitly NOT stable

The following are implementation details and may change without notice in any release:

- The SQLite schema in `data/harbinger.sqlite` (table layout, column types, histogram JSON encoding). Use `harbinger report` to consume the data; do not query the database directly.
- All Python module names, classes, dataclasses, and function signatures *except* `harbinger.__version__`.
- Pipeline queue capacity, drain timeout, and worker semaphore counts.
- Heartbeat metric field names (subject to expansion).
- Few-shot prompt content and system-prompt wording in `harbinger.prompts`.
- The Markdown template structure (section headings, table layouts in `templates/report.md.j2`). Render Markdown for humans; consume `profile.json` for tools.
