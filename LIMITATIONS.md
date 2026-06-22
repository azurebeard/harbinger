# Limitations

Harbinger is honest about what it can and can't do. This document covers the known limitations of the v1.x line. It is not a list of bugs (those live in the GitHub issue tracker) — it is a list of design boundaries and known trade-offs.

If something in this document blocks you, raise an issue: there may be a tuning knob that closes the gap, or it may be a real gap worth fixing.

---

## 1. Classification accuracy

### 1.1 The classifier is a small local LLM

Harbinger ships pointing at `phi4-mini` by default — a ~2.5 GB model that runs comfortably on a 4-vCPU CPU-only VM. Small models handle the common patterns well (`ssh-auth`, `cron`, `nginx-access`, `firewall-deny`, `windows-security-logon`, etc.) but have known weak spots:

| Failure mode | Mitigation |
|---|---|
| **Confidently wrong on rare formats.** Small models can return high confidence on vendor-specific log shapes that don't resemble any few-shot example. | The confidence floor (default 0.6) downgrades these to `unknown / unknown / unknown`. The original confidence is preserved on the downgraded row, so an operator tuning the floor can see exactly which rows are being caught. |
| **Inconsistent JSON output under load.** Small models occasionally emit invalid JSON in the response. | The classifier validates the response shape and falls through to `Classification.unknown()` on parse failure. No event loss. |
| **English-language assumption.** The few-shot prompts and labels are English. Non-English log payloads (e.g. localised Windows event descriptions) classify worse than English. | Operators can extend the few-shot prompt in `harbinger/prompts.py` for their environment. |
| **Vendor-specific log shapes.** SonicWall, FortiGate, Palo Alto, Cisco ASA, Imperva, Akamai — each has its own log conventions. Out-of-the-box accuracy varies. | Tune the few-shot prompts, or swap to a larger model (`qwen2.5:3b`, `llama3.2:3b`) at the cost of higher CPU latency. |

### 1.2 Confidence scoring is not calibrated

The `confidence` field comes directly from the model's output. It is *not* a probability calibrated against ground truth — it is the model's own assessment of how sure it is. Two implications:

- A `confidence = 0.85` does **not** mean "85 % of these classifications will be correct".
- The right way to use `confidence` is comparatively: between two rows on the same model in the same environment, higher confidence is generally more trustworthy.

The `average_confidence` field in `SourceReport` is the mean across the row's events. Operators tuning the confidence floor should look at the histogram of confidences per log_type rather than treating any specific threshold as universal.

### 1.3 The classifier sees truncated bodies

Events longer than `max_body_chars` (default 1024) are truncated before being sent to the model, with a `…[truncated]` marker. The original event is preserved unchanged in the accumulator and the report. Truncation can degrade classification accuracy for log formats that put the discriminative content late in the line (rare but possible).

---

## 2. Operational

### 2.1 Single-host design

Harbinger is a single-process application with a single SQLite accumulator. There is no clustering, no shared state, no horizontal scaling. For estates that need it:

- **High throughput (>~1000 events/s sustained):** shard by source IP at the rsyslog/syslog-ng level. Each Harbinger instance gets a subset; reports are merged at the human-readable layer.
- **HA / failover:** run two Harbinger instances against the same fan-out. The accumulator state diverges (each sees the full event stream) — that's fine for profiling.
- **Geo-distributed:** one Harbinger per region or per collector.

### 2.2 No real-time alerting

Harbinger is a profiling tool, not a SIEM. The pipeline is observe-and-aggregate, not observe-and-alert. There are no alert rules, no notification integrations, no Slack hooks. The report is rendered on demand.

If you want alerts on classifier output, periodically render the JSON, diff it, and feed the diff to your existing alert pipeline.

### 2.3 Reports are batch, not streaming

`harbinger report` queries the accumulator for a time window and renders. There is no live-updating dashboard. The accumulator rolls events up into 5-minute buckets (configurable via `accumulator.window_seconds`), so report granularity is bounded below by that.

### 2.4 No incremental report rendering

Each `harbinger report` invocation re-renders from scratch. There is no diff or delta mode. For large accumulators (millions of rows), report rendering takes seconds, not milliseconds.

### 2.5 Linux-only deployment

Harbinger itself runs on Linux. Tested on Ubuntu 22.04 and 24.04; any modern Debian or RHEL family should work. macOS works for development but the documented systemd path does not apply. Windows-as-host is not supported (Windows events flow *in* via JSON-over-syslog or `.evtx` replay — that's well supported).

### 2.6 No web UI

Harbinger is a CLI tool. The report comes out as JSON + Markdown + HTML; the HTML is a styled static file, not a server. Embed the JSON into your own dashboards / SIEM / Grafana / Power BI if you want interactive visualisation.

---

## 3. Cost projection

### 3.1 Recommendations are advisory

`tier_recommendation` is the classifier's best guess at where a source belongs. It is *not* an instruction. An operator must:

1. Inspect the row's `sample_message` and `signal_grade`.
2. Confirm the classification fits their environment.
3. Decide whether to act, and act through their own change-management process.

Harbinger does not, and will not, make tier changes on the operator's behalf. See [`docs/architecture.md`](docs/architecture.md) § 1.3.

### 3.2 Costs are projections, not invoices

`gb_per_day_projection` multiplies observed traffic over the report window up to a 24-hour rate. If your traffic isn't representative of a normal day (weekend run, holiday, post-incident burst), the projection is correspondingly skewed.

`estimated_monthly_cost.by_tier` multiplies the projection by Azure's published per-GB rates. It does not account for:

- **Free tier allowances.** If you're under your free Sentinel ingestion threshold, the absolute numbers will overshoot.
- **Commitment tier discounts.** Reserved-capacity pricing reduces the per-GB rate.
- **Cross-region data transfer.** Pricing assumes the Sentinel workspace is in the same region as the operator-configured `pricing.region`.
- **Data Collection Rules with transforms.** If a DCR drops a fraction of events at ingest, the actual ingested volume is lower than Harbinger's observed volume.

Treat the numbers as **directional**, not as a substitute for your Azure Cost Management view.

### 3.3 Pricing data may be stale

Live API: 7-day cache TTL by default. If you've been offline for longer, run `harbinger refresh-pricing`.

Fallback (when offline or the API is unreachable): bundled illustrative rates with a documented `as_of` date. The `pricing.as_of` field in the report tells the operator when the rates were last verified.

### 3.4 Currency conversion accuracy

Operators with a pinned `currency_conversions` map get whatever rate they configured — Harbinger does not validate against a market source.

Operators relying on the optional Frankfurter FX cache get ECB rates updated on TARGET working days. Weekend and holiday rates are stale by definition. The `as_of` date is included in the report.

---

## 4. Ingest

### 4.1 RFC 3164 timestamps lack a year

RFC 3164 (BSD syslog) timestamps are `MMM DD HH:MM:SS` — no year. The parser assumes the current year for bucketing purposes. Events that arrive in early January from a sender whose clock is set to late December will be bucketed into the wrong year. This is intrinsic to RFC 3164 and not something Harbinger can fix.

For accurate timestamps, use RFC 5424 senders or syslog-over-TLS with proper time sync.

### 4.2 No syslog-over-TLS in the listener

Harbinger's listener accepts UDP and TCP. It does not terminate TLS. For encrypted transport from remote senders, terminate TLS at the upstream relay (rsyslog and syslog-ng both support `omfwd` over TLS) and forward in plaintext to Harbinger over the loopback.

### 4.3 Windows event detection is JSON-or-EVTX only

Harbinger detects Windows events via:

1. NXLog `to_json()` over syslog
2. Winlogbeat / ECS dot-notation over syslog
3. `.evtx` file replay

It does **not** support:

- WEC/WEF subscriptions (out of scope — different product shape)
- Native Windows Event Log forwarding (WMI / WinRM)
- WEC-then-forwarded text format (no embedded JSON or EVTX semantics)

### 4.4 No support for proprietary collector protocols

Splunk Universal Forwarder, Elastic Beats (other than Winlogbeat-via-syslog), Logstash native protocol, NXLog binary protocol, Vector — none of these are accepted. The boundary is "anything that can speak RFC 3164 / 5424 syslog over UDP or TCP". This is a deliberate design choice — adding new collector protocols multiplies the parser surface.

### 4.5 Multiline events require explicit opt-in

By default, each newline-separated line is one event. RFC 3164 stack-trace conventions (continuation lines starting with whitespace) are joined only when `listener.multiline_join_window_seconds > 0`. Joining adds latency — the listener waits up to the window for continuation lines before yielding the parent event.

### 4.6 No event-time bucketing

The accumulator buckets by *record time* (when Harbinger sees the event), not *event time* (the timestamp in the message). This is deliberate — RFC 3164 lacks a year, and event-time bucketing would allow a sender with a skewed clock to corrupt the accumulator's view of "now".

---

## 5. Classifier output

### 5.1 Fixed taxonomy

The classifier emits four labels: `log_type` (free-form kebab-case), `signal_grade` (enum), `tier_recommendation` (enum), `confidence` (0–1). The enums are fixed at v1.x:

- `signal_grade ∈ {high, medium, low, noise, unknown}`
- `tier_recommendation ∈ {analytics, basic, auxiliary, unknown}`

If your organisation uses a different taxonomy, you'll need to map Harbinger's output to yours downstream.

### 5.2 No multi-label classification

Each event gets exactly one `log_type`. An event that genuinely belongs to multiple categories (e.g. an authentication event that is also a security alert) gets the model's best single choice.

### 5.3 No source-aware classification

The classifier sees the message body, facility, and app_name — it does not see the source IP or hostname. Two hosts emitting structurally identical events get identical classifications. This is intentional (avoids overfitting to specific hostnames) but means per-host policies live outside Harbinger.

---

## 6. Reporting

### 6.1 Top-10 noise sources

The `noise_sources` array in the report is hard-capped at 10 entries — the rows with dominant `signal_grade ∈ {low, noise}` by event count. If your environment has more than 10 noise sources, the full list lives in `sources` with `signal_grade == "noise"`.

### 6.2 Windows EventID histogram cap

`SourceReport.windows.top_event_ids` is capped at the top 20 EventIDs by count. For a row with thousands of distinct EventIDs, the long tail is omitted from the report. The full histogram is in the SQLite database; query it directly if you need the tail.

### 6.3 No comparative reports

`harbinger report` renders a single window. There is no built-in "compare this week to last week" mode. Render two reports for two windows and diff the JSON externally.

### 6.4 Sample message truncation

`SourceReport.sample_message` is the first message seen for the row, truncated to 500 characters. The accumulator does not store every message — only the first. If you need a richer sample, capture the raw syslog separately and use `harbinger replay` against the capture.

---

## 7. Known issues being tracked

There are no known correctness defects in v1.0.x as of the release date. New issues are filed at https://github.com/azurebeard/harbinger/issues with the `bug` label.

Performance and accuracy improvements are filed with the `enhancement` label.

---

## 8. What's NOT a limitation (common questions)

These come up regularly enough to call out:

- **"Harbinger isn't blocking malicious traffic."** Correct — Harbinger is observe-only by design. It tells you *what* you're ingesting; it doesn't filter. See the [observe-only rationale](docs/architecture.md#11-observe-only).
- **"There's no scheduled report job."** Use cron or a systemd timer. Harbinger is a tool, not a scheduler.
- **"The Markdown report isn't pretty."** It's machine-renderable, schema-pinned JSON first, human-readable Markdown second. Embed the JSON in your own dashboard if presentation matters.
- **"I need it to write to my SIEM."** Use the JSON output. Every SIEM can ingest JSON.
