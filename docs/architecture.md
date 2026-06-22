# Harbinger — Architecture

This document describes the runtime architecture of Harbinger as shipped in v1.0.x. It is the source of truth for "how does Harbinger actually work?" — the implementation in `harbinger/` is the second source of truth, and any disagreement between the two is a bug in this document.

---

## 1. Design principles

Harbinger is shaped by five non-negotiable principles. Every architectural decision derives from these.

### 1.1 Observe-only

Harbinger never modifies, filters, or routes traffic flowing to Microsoft Sentinel. It receives a *copy* of syslog events from a fan-out at the rsyslog or syslog-ng relay; the original copy reaches Sentinel unchanged. There is no code path that could suppress an event before it leaves the relay.

This is a permanent design property, not a configuration choice and not a v1 limitation. Operators who need a routing layer build it downstream of Harbinger's report.

### 1.2 Local-first AI

Classification runs against a local Ollama HTTP endpoint by default (`http://localhost:11434`). Event content never leaves the host that runs Harbinger. The only outbound network calls are to the Azure Retail Prices API (`prices.azure.com`) and the optional Frankfurter FX API (`api.frankfurter.app`) — both for cost projections, both fully disable-able for air-gapped environments.

Harbinger does not ship a cloud-inference path.

### 1.3 Human approval, not autonomous action

The report is the output. The operator decides what to do with it — Harbinger does not change Sentinel's Data Collection Rules, does not tag log sources, does not write back into any third-party system. Recommendations are advisory.

### 1.4 No back-pressure on the upstream

The listener uses a bounded queue (10,000 events) and drops on overflow with a counter rather than blocking. Under sustained load, the operator's syslog forwarder never stalls because Harbinger is slow — the worst case is some events going un-profiled, which the heartbeat exposes via `drops_classifier_q` and `drops_accumulator_q`.

### 1.5 Transparency and explainability

Every classified event records the model's raw confidence. Confidence-floor downgrades preserve the original number so an operator tuning the floor can see the gap between what the model said and what Harbinger decided to trust. Anomaly flags expose parser-side concerns (oversized messages, future timestamps, malformed structured data) directly in the report.

---

## 2. System components

```mermaid
flowchart LR
    subgraph "Edge senders"
      A[Linux syslog]
      B[Windows hosts<br/>via NXLog/Winlogbeat]
      C[.evtx files]
    end

    subgraph "Collector layer (existing)"
      R[rsyslog / syslog-ng]
    end

    subgraph "Existing path (untouched)"
      S[Microsoft Sentinel]
    end

    subgraph "Harbinger"
      L[Listener<br/>UDP/TCP, queue 10k, rate-limited]
      P[Parser<br/>RFC 3164/5424 + Windows JSON]
      C1[Classifier<br/>Ollama HTTP, LRU cache, conf floor]
      AC[Accumulator<br/>SQLite WAL, time-window rollups]
      RP[Reporter<br/>JSON / Markdown / HTML]
    end

    EV[evtx_replay<br/>offline ingest]

    A --> R
    B --> R
    R -- fan-out --> S
    R -- fan-out --> L
    C -.-> EV
    L --> P
    P --> C1
    C1 --> AC
    EV --> AC
    AC --> RP
    RP --> O[profile.json + profile.md]
```

### 2.1 Listener (`harbinger/listener.py`)

Accepts syslog over UDP, TCP, or both on a configurable bind address (`127.0.0.1:1514` by default — operators set `0.0.0.0` deliberately and pair with firewall rules). Defends the downstream pipeline with three independent mechanisms:

- **Bounded queue** (10,000 events). Overflow drops with a counter (`drops_classifier_q`).
- **TCP connection cap** (default 256). Excess connections are accepted at the kernel level then closed immediately. Never back-pressures the kernel.
- **Per-source token-bucket rate limiter** (default 1000 events/s per source IP, burst 2000). Drops with `drops_rate_limit`. Set `rate_limit_per_source: 0` to disable.

Additional knobs:

- **Multiline join** (off by default) — when enabled, continuation lines (RFC 3164 leading-whitespace convention) are joined into the previous event from the same source, with a per-event hold time and an LRU-bounded pending set (default 1000 sources).
- **Drop programnames** (empty by default) — defensive in-process filter for the rsyslog → Ollama → Harbinger feedback loop when Ollama and Harbinger co-reside.

### 2.2 Parser (`harbinger/parser.py`, `harbinger/windows.py`)

Best-effort, never raises. Handles:

- **RFC 3164** (BSD syslog) — priority decoding, TAG/PID extraction via regex, timestamp parsing.
- **RFC 5424** — typed structured data (`dict[str, dict[str, str]]`) with full escape handling, future-timestamp anomaly flag (5-minute tolerance).
- **Windows JSON-over-syslog** — both NXLog `to_json()` and Winlogbeat/ECS dot-notation formats. Brace-balanced JSON scanner (no regex, no catastrophic backtracking) locates the embedded `{...}` and extracts `EventID`, `Channel`, `Provider`, `Level`, `Task`, and `EventData`.

Anomaly flags raised: `missing_priority`, `unknown_format`, `future_timestamp`, `oversized_message`, `malformed_structured_data`. These surface in both the event's `flags` field and the aggregate `anomalies` block in the final report.

### 2.3 Classifier (`harbinger/classifier.py`, `harbinger/prompts.py`)

Calls a local Ollama HTTP endpoint with a system prompt + few-shot examples + the current event body. Returns a 4-tuple: `(log_type, signal_grade, tier_recommendation, confidence)`. Defensive design:

- **Content-hash LRU cache** keyed on `(facility, app_name, blake2b(message))`. Repeat events skip the model. Default size 4096; real syslog routinely hits 90 %+ cache rates once warm.
- **Confidence floor** (default 0.6) — model results below the floor are downgraded to `unknown / unknown / unknown`. Original confidence is preserved on the downgraded result so `average_confidence` in the report still reflects what the model said. Catches confidently-wrong hallucinations on patterns the few-shot examples don't cover.
- **Body truncation** (default 1024 chars) — bounds prompt input length and caps the worst-case latency for noisy senders. Original event preserved unchanged in the accumulator.
- **Preflight** (on by default) — warms the model with one synthetic classification before the listener opens. First real event then sees warm-call latency instead of cold-start.
- **Per-event timeout** (default 30 s) — failures fall through to `Classification.unknown()`. The pipeline never blocks on a slow or unavailable model.

The few-shot prompt includes an explicit `unknown` anchor (a synthetic event labelled `unknown / unknown / unknown / 0.3`) so small models have a learned escape hatch.

### 2.4 Accumulator (`harbinger/accumulator.py`)

SQLite with WAL mode (`journal_mode=WAL`, `synchronous=NORMAL`). Bucketed time-window rollups per `(source, log_type, window_start)`, default window 5 minutes. Each row stores:

- Counts: `event_count`, `byte_count`, `confidence_sum`
- Time bounds: `first_seen`, `last_seen` (Unix timestamps)
- Histograms (stored as JSON strings): `severity_histogram`, `signal_grade_histogram`, `tier_histogram`, `flags_histogram`, `event_id_histogram`, `channel_histogram`, `provider_histogram`
- A `sample_message` (first 500 chars of the first event seen for the row)

Retention is disk-bounded: when the DB grows past a percentage of total disk size (default 2 %, clamped between 100 MB and 5 GB), the oldest 10 % of windows are evicted and the database is `VACUUM`ed. Migrations are idempotent — opening a v0.8.x database on v0.9.x runs `ALTER TABLE ADD COLUMN` for the three Windows-histogram columns and continues.

### 2.5 Reporter (`harbinger/reporter.py`)

Renders the accumulator state into a `ProfileReport` (Python dataclass) and writes:

- `profile.json` — the public, schema-pinned output
- `profile.md` — human-readable Markdown via Jinja2 (template in `templates/report.md.j2`)
- `profile.html` — same data through `templates/report.html.j2`

Computes derived fields:

- `gb_per_day_projection` (decimal GB, matches Azure billing meters)
- `estimated_monthly_cost.by_tier` (analytics / basic / auxiliary) using live or cached Azure Retail Prices
- `for_recommended_tier` (falls back to Analytics rates when `tier_recommendation = "unknown"` — conservative, never an under-estimate)
- `tier_savings_usd_per_month` (sum across rows of `analytics_cost - recommended_cost`)
- Top-10 `noise_sources` (rows with dominant signal_grade in {low, noise})
- `WindowsBreakdown` per source (top 20 EventIDs by count, all channels, all providers) — only populated when the row observed Windows events

### 2.6 Pipeline orchestration (`harbinger/pipeline.py`)

Wires the components together with asyncio queues. Two stages, both with bounded queues (10,000) and drop-on-overflow:

- `listener` → `parsed_q` → `N classifier workers` (default 2, configurable via `--workers`)
- `classifier workers` → `classified_q` → `accumulator writer`

Emits a one-line heartbeat to stderr every `--heartbeat` seconds (default 30 s) with the full counter set documented in [`docs/schema.md`](schema.md) §4.

Shutdown is two-phase: SIGINT or SIGTERM sets a stop event → listener exits → classifier workers and accumulator drain with a 5-second timeout per stage → accumulator closed last so no in-flight rows are lost.

### 2.7 EVTX replay (`harbinger/evtx_replay.py`)

Optional offline ingest path for binary `.evtx` Windows Event Log files. Lazy-imports `python-evtx` (only required when this command is used); if the dependency is missing, surfaces a `RuntimeError` with the exact `pip install` command rather than an `ImportError`. Parses each record's Windows Event XML via stdlib `xml.etree.ElementTree` (XXE-safe in modern Python). Maps Windows severity levels (0–5) to syslog severity. Pushes synthesised `SyslogEvent`s into the same accumulator the live pipeline uses, so EVTX-sourced and syslog-sourced events coexist in one database.

---

## 3. Data flow

```mermaid
sequenceDiagram
    participant Sender as syslog sender
    participant Relay as rsyslog/syslog-ng
    participant Sentinel as Microsoft Sentinel
    participant L as Listener
    participant P as Parser
    participant C as Classifier
    participant Ollama as Ollama (local)
    participant A as Accumulator
    participant R as Reporter

    Sender->>Relay: RFC 3164 / 5424 event
    Relay-->>Sentinel: original (untouched)
    Relay->>L: fan-out copy
    L->>L: rate-limit + queue
    L->>P: SyslogEvent
    P->>P: parse + windows.try_extract
    P->>C: parsed event
    C->>C: cache lookup
    alt cache miss
      C->>Ollama: POST /api/chat
      Ollama-->>C: JSON {log_type, signal_grade, tier, confidence}
      C->>C: confidence_floor downgrade if needed
    end
    C->>A: (event, classification)
    A->>A: bucket into (source, log_type, window)
    A->>A: update histograms
    Note over R: on `harbinger report`
    R->>A: query window range
    A-->>R: rolled-up rows
    R->>R: render JSON + Markdown
```

---

## 4. Trust boundaries

```mermaid
flowchart LR
    subgraph "Untrusted"
      Net["Remote senders<br/>(authenticity unknown)"]
    end

    subgraph "Semi-trusted"
      Relay["rsyslog/syslog-ng<br/>(operator config)"]
    end

    subgraph "Trusted host"
      direction TB
      L[Harbinger listener]
      P[Parser]
      C[Classifier]
      AC[Accumulator]
      RP[Reporter]
      OL[Ollama]
      Pri[Pricing/FX cache]
    end

    subgraph "Outbound (HTTPS)"
      AZ[prices.azure.com]
      FR[api.frankfurter.app]
    end

    Net -- syslog --> Relay
    Relay -- syslog --> L
    L --> P
    P --> C
    C <--> OL
    C --> AC
    AC --> RP
    Pri -- pricing read --> RP
    Pri <-. live fetch .-> AZ
    Pri <-. live fetch .-> FR
```

| Boundary | What crosses it | Threat model |
|---|---|---|
| Remote sender → Relay | Syslog over UDP/TCP | Spoofed source addresses, malformed payloads, oversized messages. Handled by the operator's existing syslog hygiene (TLS termination, source allowlists). |
| Relay → Harbinger | Syslog over UDP/TCP on the loopback (or operator-chosen bind) | Same risks. Harbinger flags `oversized_message` / `malformed_structured_data` / `unknown_format`; rate-limits per source IP. |
| Harbinger ↔ Ollama | HTTP on `localhost:11434` by default | Loopback is the only safe plaintext target. Non-loopback endpoints SHOULD use HTTPS or an SSH-tunnelled loopback. The example config and the source code call this out inline. |
| Harbinger → `prices.azure.com` | HTTPS (no auth) | Operator-disable-able via `pricing.offline: true` or `HARBINGER_PRICING_OFFLINE=1`. |
| Harbinger → `api.frankfurter.app` | HTTPS (no auth) | Optional. Disable via `pricing.fx_offline: true`. Endpoint configurable for air-gapped operators who want to mirror Frankfurter internally. |

---

## 5. Failure modes

| Failure | Detection | Behaviour |
|---|---|---|
| **Queue saturation** (listener → classifier) | `drops_classifier_q` counter increments in the heartbeat | Events drop at the queue. Pipeline never back-pressures the upstream relay. Tuning: more `--workers`, smaller/faster classifier model, larger `cache_size`. |
| **Queue saturation** (classifier → accumulator) | `drops_accumulator_q` increments | Rare in practice. SQLite handles tens of thousands of writes/sec on commodity disk. Investigate IOPS contention if seen. |
| **Ollama unavailable** | HTTP errors logged at WARNING; classifier returns `Classification.unknown()` | No event loss. Reports show a growing `"unknown"` bucket. Pipeline keeps running until Ollama recovers. |
| **Ollama timeout** | Per-event timeout (default 30 s) hits | Same as above — falls through to `unknown`. The 30 s default covers cold-start latency on small CPU VMs. |
| **Malformed payload** | Parser flags `unknown_format` or `malformed_structured_data` | Event still ingested with `rfc="unknown"` and the original line preserved. Flag count surfaces in the report. |
| **Parser exception** | Should never occur — parser is best-effort by design | If it did: fail loud, do not silently drop. Caught by the test suite (`test_parser*.py`). |
| **Classifier returns malformed JSON** | Classifier-side schema validation | Falls through to `Classification.unknown()`. Original event preserved in the accumulator. |
| **Future-timestamped event** | RFC 5424 timestamp > now + 5 min | Flagged as `future_timestamp`. Often indicates clock skew on the upstream sender. |
| **Oversized message (>8 KB)** | Parser length check | Flagged as `oversized_message`. Event still ingested. |
| **TCP line too long (>64 KB)** | Listener `LimitOverrunError` recovery | Line skipped; connection stays open. No event generated. |
| **Disk filling up** | Accumulator retention check fires every N inserts | Oldest 10 % of windows evicted, `VACUUM` runs. Retention bounded by `min_size_bytes` ≤ `max_disk_percent × disk_total` ≤ `max_size_bytes`. |
| **Pricing API unavailable** | httpx error during `report` | Falls back to bundled illustrative rates, logs WARNING, includes `as_of` date so the operator knows the numbers are stale. |
| **FX API unavailable** | Same | Falls back to operator's `currency_conversions` map; if neither has the target currency, renders in USD-equivalent with a WARNING. Never crashes. |
| **Database corruption** | SQLite error on open | Operator-visible at startup. Recovery is to delete the file and restart — the only durable state is the rollups, which can be regenerated by replaying captured syslog. |
| **Configuration error** | YAML parse failure or unknown key | Startup fails loud with the offending key and a pointer to `config/harbinger.example.yaml`. |

---

## 6. Non-goals

These are deliberate exclusions. Each has been considered, has a clear rationale, and is not on any future roadmap.

| Non-goal | Why |
|---|---|
| **Active tier routing** — modifying or filtering events on the way to Sentinel | A different product shape (approval workflows, threat model, blast radius on live ingestion). Operators who want routing build it downstream of the report using rsyslog or syslog-ng filters keyed on the recommended tiers. |
| **Native WEC/WEF endpoint** — Windows Event Forwarding subscription support | WEC/WEF is its own product (WS-Management / Kerberos / SOAP). Out of shape for an observe-only profiler. Operators forward Windows events via NXLog / Winlogbeat / Snare over the existing syslog transport, or use `harbinger replay-evtx` for offline ingest. |
| **Sentinel Log Analytics push (DCR-based)** — sending the profile report into a Log Analytics workspace | The report is meant for human / external-tooling consumption. If you want it inside Sentinel, ingest the JSON via your existing DCR. |
| **Analyst feedback loop** — interactive `confirm / override` of classifications | Out of scope for an observe-only profiler. The classifier output is advisory; operators tune via the few-shot prompts, the confidence floor, or by replacing the model. |
| **Cloud inference** — sending events to a hosted LLM | Event content never leaves the host. Adding a cloud path would shift the trust model and require anonymisation guarantees Harbinger is not designed to provide. |
| **Hosted dashboard / UI** | Harbinger is a CLI tool. The report is JSON + Markdown + HTML; embed it in your own tooling. |

---

## 7. Persistence

| Store | Default path | Purpose | Lifecycle |
|---|---|---|---|
| SQLite database | `data/harbinger.sqlite` | Per-window rollups. Local-only, never transmitted. | Retention enforced (see § 2.4). Operator can delete to reset. |
| Reports | `./reports/<UTC-timestamp>/` | Generated `profile.json` + `profile.md` + `profile.html`. | Never auto-deleted. Operator's choice. |
| Pricing cache | `data/pricing-cache.<region>.json` | Azure Retail Prices results. | 7-day TTL by default; refreshed lazily on `report` or via `harbinger refresh-pricing`. |
| FX cache | `data/fx-cache.json` | Frankfurter ECB rates. | 1-day TTL; refreshed via `harbinger refresh-fx`. Optional. |

`data/` is `.gitignore`d. Reports are not — operators are expected to decide where they go.

---

## 8. Threat model summary

Harbinger is a defensive observability tool. It does not authenticate syslog senders (the upstream relay does that), does not enforce confidentiality on the loopback Ollama channel (the operating system does that), and does not protect against a malicious operator (root on the host already wins).

It does try hard to be a *good citizen on a noisy host*:

- Never blocks the upstream relay.
- Never crashes on malformed input.
- Caps memory (bounded queues, LRU caches).
- Caps disk (retention).
- Caps network egress (only `prices.azure.com` and optionally `api.frankfurter.app`, both disable-able).
- Runs unprivileged (bind port 1514 by default; the systemd unit has `NoNewPrivileges`, `ProtectSystem=strict`, `PrivateTmp`, `MemoryDenyWriteExecute`, `RestrictAddressFamilies`).

See [`SECURITY.md`](../SECURITY.md) for the full security posture and the disclosure process.
