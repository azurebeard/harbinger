# Harbinger — Public Schema and Stability Contract

This document is the canonical reference for the parts of Harbinger that external tools and operators can rely on to remain stable across the v1.x line.

**Stability promise (v1.x):**

- Fields, types, and value enumerations defined here will not be removed or change meaning in a patch release.
- New fields may be added at any time. Consumers MUST ignore unknown fields.
- Anything not described here is internal and may change without notice.

Breaking changes — including renaming or removing a documented field — are announced in [`CHANGELOG.md`](../CHANGELOG.md) under a clearly labelled minor or major release entry and accompanied by a schema `$id` bump.

The machine-readable JSON Schema (Draft 2020-12) lives at [`harbinger/schema/profile.schema.json`](../harbinger/schema/profile.schema.json). The schema is published to PyPI as part of the wheel and is reachable at runtime via `importlib.resources` for downstream validators.

| Schema version | Schema `$id` | Shipped in | Notes |
|---|---|---|---|
| `profile-v0.4.json` | `https://github.com/azurebeard/harbinger/schemas/profile-v0.4.json` | v0.9.0 onwards (current) | Adds optional `windows` sub-struct on `SourceReport` |
| `profile-v0.3.json` | (historical) | v0.4.0 – v0.8.x | Added top-level `anomalies` + per-source `flags` |
| `profile-v0.2.json` | (historical) | v0.2.0 – v0.3.x | Added monetary cost projection |

---

## 1. `profile.json` — report output

Emitted by `harbinger report`.

### Top-level shape

| Field | Type | Description |
|---|---|---|
| `generated_at` | string (date-time, UTC ISO-8601) | Timestamp at which the report was rendered. |
| `window_start` | string (date-time) | Inclusive lower bound of the report period. |
| `window_end` | string (date-time) | Inclusive upper bound of the report period. |
| `duration_seconds` | integer ≥ 1 | `window_end - window_start`. Divisor for GB/day projections. |
| `total_events` | integer ≥ 0 | Sum of `event_count` across all source rows. |
| `total_bytes` | integer ≥ 0 | Sum of `byte_count` (raw UTF-8 line bytes) across all source rows. |
| `total_sources` | integer ≥ 0 | Distinct `(source, log_type)` pairs in the period. |
| `pricing` | object | Pricing metadata. See § 1.1. |
| `tier_savings_usd_per_month` | number ≥ 0 | Projected monthly savings (in `pricing.currency`) of adopting every row's `tier_recommendation` over an Analytics-everywhere baseline. Field name retains the `_usd_` token for backwards compatibility — actual currency is whatever `pricing.currency` is set to. |
| `anomalies` | object (string → integer ≥ 0) | Aggregate parser-side anomaly counts across all sources. See § 1.4 for flag names. |
| `sources` | array of `SourceReport` | All rows, sorted by `event_count` descending. |
| `noise_sources` | array of `SourceReport`, max 10 | Top-10 rows where dominant `signal_grade ∈ {low, noise}`. |

### 1.1 `pricing` (top-level metadata)

| Field | Type | Description |
|---|---|---|
| `currency` | string | ISO-4217 currency code. Configurable via `pricing.currency`. Defaults to `"USD"`. |
| `as_of` | string (date) | Date the underlying rates were last verified (live API fetch or bundled-fallback timestamp). |
| `region` | string | Azure region the rates apply to (e.g. `uksouth`, `eastus`). |

### 1.2 `SourceReport`

| Field | Type | Description |
|---|---|---|
| `source` | string | Hostname from the parsed event, falling back to the sender IP, then `"unknown"`. |
| `log_type` | string (≤ 64 chars) | Classifier-assigned kebab-case category (e.g. `ssh-auth`, `cron`, `firewall-deny`, `windows-security-logon`). `"unknown"` if classification failed or was downgraded by the confidence floor. |
| `event_count` | integer ≥ 0 | Events observed for this `(source, log_type)`. |
| `byte_count` | integer ≥ 0 | Total UTF-8 bytes observed for this row. |
| `gb_per_day_projection` | number ≥ 0 | `byte_count / duration_seconds × 86400 / 10⁹`. **Decimal GB**, not GiB — matches Azure billing meters. |
| `severity_distribution` | object (string → integer ≥ 0) | Map `severity → count` (e.g. `{"critical": 5, "warning": 100}`). Severity names come from RFC 5424 §6.2.1. |
| `signal_grade` | enum | `high \| medium \| low \| noise \| unknown`. Dominant grade across the row's events. Ties broken by rank order (`high > medium > low > noise > unknown`). |
| `tier_recommendation` | enum | `analytics \| basic \| auxiliary \| unknown`. Same tie-break logic. |
| `average_confidence` | number ∈ [0, 1] | Mean classifier confidence across the row's events. Reflects the model's raw confidence even when the confidence-floor downgrade applied. |
| `sample_message` | string \| null | First message seen for the row, truncated to 500 chars. Useful for spot-checking classifications. |
| `estimated_monthly_cost` | object | Projected monthly cost (in `pricing.currency`) for this row. See § 1.3. |
| `flags` | object (string → integer ≥ 0) | Counts of parser-side anomaly markers attributed to events in this row. See § 1.4 for flag names. |
| `windows` | object \| null | **v0.4:** Windows event semantics aggregated across this row. Null / omitted on non-Windows rows. See § 1.5. |

### 1.3 `SourceReport.estimated_monthly_cost`

| Field | Type | Description |
|---|---|---|
| `by_tier.analytics` | number ≥ 0 | Projected monthly cost if this row's traffic were routed to Sentinel's Analytics tier. |
| `by_tier.basic` | number ≥ 0 | Projected monthly cost on Basic Logs. |
| `by_tier.auxiliary` | number ≥ 0 | Projected monthly cost on Auxiliary Logs. |
| `for_recommended_tier` | number ≥ 0 | Projected monthly cost on the row's `tier_recommendation`. Falls back to the Analytics rate if the recommendation is `"unknown"` (conservative — no surprises). |

### 1.4 Anomaly flag names

Emitted in both the top-level `anomalies` object and each `SourceReport.flags` object. Counts are event counts. Consumers MUST treat the list of flag names as open — new flags may be added without notice.

| Flag | Meaning |
|---|---|
| `missing_priority` | The event arrived without a `<PRI>` prefix. RFC 3164 normally allows this; the parser still ingests the event but flags the absence. |
| `unknown_format` | The event had a `<PRI>` prefix but matched neither RFC 3164 nor RFC 5424 layout. Surfaces malformed senders. |
| `future_timestamp` | RFC 5424 only. The event's timestamp is more than 5 minutes ahead of the wall clock — usually a sign of upstream clock skew. |
| `oversized_message` | The message body is over 8192 bytes. May indicate a misuse of syslog as a transport for blob payloads. |
| `malformed_structured_data` | RFC 5424 STRUCTURED-DATA failed to parse (unterminated `[...]` blocks, broken escape sequences). The event is still ingested with `structured_data = None`. |

### 1.5 `SourceReport.windows` (v0.4 addition)

Populated when at least one event in the `(source, log_type)` row carried an NXLog or Winlogbeat JSON-over-syslog payload with recognisable Windows event fields (either `EventID` or `Channel`). Null / omitted on rows that observed no Windows events.

| Field | Type | Description |
|---|---|---|
| `top_event_ids` | object (string → integer ≥ 0) | Histogram of Windows EventID → count, truncated to the top 20 IDs. Keys are stringified integers (JSON object keys must be strings) — consumers cast back to int as needed. |
| `channels` | object (string → integer ≥ 0) | Histogram of Windows event Channel → count (e.g. `"Security"`, `"Microsoft-Windows-Sysmon/Operational"`). All observed channels included. |
| `providers` | object (string → integer ≥ 0) | Histogram of Windows Provider name → count (e.g. `"Microsoft-Windows-Security-Auditing"`). All observed providers included. |

### 1.6 A complete example

See [`docs/sample-profile.json`](sample-profile.json) for a full example covering Linux syslog, Windows JSON-over-syslog, anomalies, and noise sources.

---

## 2. CLI surface

The shape of these commands is stable across the v1.x line. New flags and commands may be added.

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
| `--heartbeat` | float | `30.0` (seconds) | stable |
| `--workers / -w` | int | `2` | stable |

**Stdout:** empty by default. With `--echo-events`, one parsed-event JSON object per line.
**Stderr:** heartbeat lines + log messages.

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
**Output:** writes `profile.json` and `profile.md` into `<output-dir>/<UTC-timestamp>/`.

### `harbinger replay`

Runs the pipeline offline against a captured syslog file (one event per line) — useful for tuning the classifier without live traffic.

```
harbinger replay <file> [--config PATH] [--log-level LEVEL]
```

### `harbinger replay-evtx`

Runs the pipeline offline against a binary `.evtx` Windows Event Log file. Requires the `evtx` extra: `pip install "harbinger[evtx]"`.

```
harbinger replay-evtx <file> [--config PATH] [--log-level LEVEL]
```

### `harbinger smoketest`

Sends synthetic events to a running listener for end-to-end install validation.

```
harbinger smoketest [--target HOST:PORT] [--count N] [--delay-ms MS]
```

| Flag | Type | Default | Stability |
|---|---|---|---|
| `--target / -t` | host:port | `127.0.0.1:1514` | stable |
| `--count / -n` | int | `100` | stable |
| `--delay-ms` | int | `10` (0 = burst) | stable |

### `harbinger refresh-pricing`

Forces a refresh of the Azure Retail Prices cache for the configured region. Useful after long offline periods or when verifying that price tables track Microsoft's published list.

### `harbinger refresh-fx`

Populates the optional Frankfurter FX rate cache. Bypasses the `pricing.fx_offline` knob — always attempts a live fetch.

### `harbinger version`

Prints the package version on stdout.

---

## 3. Configuration file (YAML)

Path: passed via `--config`. Default: `config/harbinger.yaml`.

All keys are optional — built-in defaults apply when a key is missing. The canonical commented example lives at [`config/harbinger.example.yaml`](../config/harbinger.example.yaml).

### 3.1 `listener:` section

| Key | Type | Default | Description |
|---|---|---|---|
| `bind` | string | `"127.0.0.1"` | Bind address. Loopback by default. Set to `"0.0.0.0"` to receive from remote hosts (pair with firewall rules). |
| `port` | int | `1514` | Bind port. `1514` is unprivileged; `514` requires root or `CAP_NET_BIND_SERVICE`. |
| `transport` | enum | `"udp"` | `"udp"` \| `"tcp"` \| `"both"`. |
| `max_tcp_connections` | int | `256` | TCP connection cap. Excess connections are accepted and closed immediately (no back-pressure on upstream). |
| `rate_limit_per_source` | float | `1000.0` | Per-source-IP token-bucket cap, events/second. Set to `0` to disable. |
| `rate_limit_burst` | float | `2000.0` | Token-bucket maximum. |
| `multiline_join_window_seconds` | float | `0.0` | Per-event hold time for multiline-continuation joining. `0` disables. |
| `max_pending_multiline_sources` | int | `1000` | LRU cap on pending multiline sources. Excess sources evict the least-recently-seen entry. |
| `drop_programnames` | list[string] | `[]` | Defensive in-process filter — events whose parsed `app_name` matches any entry are silently dropped at the listener before the parser queue. |

### 3.2 `classifier:` section

| Key | Type | Default | Description |
|---|---|---|---|
| `endpoint` | string | `"http://localhost:11434"` | Ollama HTTP endpoint. Loopback is the only safe plaintext target — every classified syslog line is sent here. |
| `model` | string | `"phi4-mini"` | Ollama model name. See [`docs/benchmark.md`](benchmark.md) for alternatives. |
| `timeout_seconds` | float | `30.0` | Per-event classification timeout. Cold-start on small CPU VMs can take 8–25 s; warm calls 1–5 s. |
| `cache_size` | int | `4096` | LRU cache of `(facility, app_name, blake2b(message))` → result. |
| `confidence_floor` | float | `0.6` | Results below this confidence are downgraded to `unknown / unknown / unknown`. Original confidence preserved in `average_confidence`. Set to `0.0` to disable the downgrade. |
| `max_body_chars` | int | `1024` | Event bodies are truncated to this many characters before being sent to the model (raw event preserved unchanged in the accumulator). `0` disables truncation. |
| `preflight` | bool | `true` | Warm the model with one synthetic classification before opening the listener. |

### 3.3 `accumulator:` section

| Key | Type | Default | Description |
|---|---|---|---|
| `database` | string | `"data/harbinger.sqlite"` | SQLite path. Use `":memory:"` for ephemeral captures (retention then does not apply). |
| `window_seconds` | int | `300` | Rollup bucket size (5 min default). |
| `max_disk_percent` | float | `2.0` | Retention cap, % of total disk size. |
| `min_size_bytes` | int | `104857600` | 100 MB floor on the retention cap. |
| `max_size_bytes` | int | `5368709120` | 5 GB ceiling on the retention cap. |
| `retention_check_interval` | int | `1000` | Check retention every N record inserts. |

### 3.4 `pricing:` section

| Key | Type | Default | Description |
|---|---|---|---|
| `cache_path` | string | `"data/pricing-cache.json"` | Azure Retail Prices cache. Suffixed with region at runtime (e.g. `pricing-cache.uksouth.json`). |
| `ttl_seconds` | int | `604800` (7 days) | Cache TTL. |
| `offline` | bool | `false` | Skip the network entirely. Equivalent to `HARBINGER_PRICING_OFFLINE=1`. |
| `region` | string | `"uksouth"` | ARM region name for the Retail Prices API filter. |
| `currency` | string | `"USD"` | Report-render currency (ISO-4217). |
| `currency_conversions` | dict[string, float] | `{"USD": 1.0}` | Operator-supplied USD→target multipliers. Entries here **always win** over the FX cache. |
| `fx_cache_path` | string | `"data/fx-cache.json"` | Optional Frankfurter FX cache. |
| `fx_ttl_seconds` | int | `86400` (1 day) | FX cache TTL. |
| `fx_offline` | bool | `false` | Skip the FX network on `report`. `refresh-fx` ignores this flag. |
| `fx_base` | string | `"USD"` | FX base currency. |
| `fx_api_url` | string | `"https://api.frankfurter.app/latest"` | FX provider endpoint. Configurable so air-gapped operators can mirror Frankfurter internally. |

### 3.5 Stability matrix

| Section | Stability |
|---|---|
| `listener.*` | stable |
| `classifier.*` | stable |
| `accumulator.*` | stable |
| `pricing.*` | stable |

---

## 4. Heartbeat metrics

`harbinger run` emits a one-line metrics summary to stderr every `--heartbeat` seconds. The full list of counter names:

| Counter | Meaning |
|---|---|
| `events_received` | Total events read by the listener since startup. |
| `events_classified` | Total events that completed classification (including unknown fallthrough). |
| `events_recorded` | Total events written into the accumulator. |
| `drops_classifier_q` | Events dropped because the listener → classifier queue was full. |
| `drops_accumulator_q` | Events dropped because the classifier → accumulator queue was full. |
| `drops_rate_limit` | Events dropped by the per-source rate limiter. |
| `classifier_p50_ms` | Median classifier round-trip latency over the last 1024-event window. |
| `classifier_p95_ms` | 95th-percentile classifier latency. |
| `parsed_q_depth` | Current depth of the parsed-event queue. |
| `classified_q_depth` | Current depth of the classified-event queue. |

The list is open — new counters may be added at any time. Consumers building dashboards should treat unrecognised counters as informational.

---

## 5. Internal — explicitly NOT stable

The following are implementation details and may change without notice in any release:

- The SQLite schema in `data/harbinger.sqlite` (table layout, column types, histogram JSON encoding). Use `harbinger report` to consume the data; do not query the database directly.
- All Python module names, classes, dataclasses, and function signatures *except* `harbinger.__version__`.
- Pipeline queue capacity, drain timeout, and worker semaphore counts.
- Few-shot prompt content and system-prompt wording in `harbinger.prompts`.
- The Markdown template structure (section headings, table layouts in `templates/report.md.j2`). Render Markdown for humans; consume `profile.json` for tools.
- The HTML template (`templates/report.html.j2`).
- The shape of the binary `.evtx` ingest path (the on-disk format is owned by Microsoft, but the Python-side dataflow is not stable).
