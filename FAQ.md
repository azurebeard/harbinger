# Frequently Asked Questions

## General

### What is Harbinger?

A local tool that listens to a copy of your syslog feed, classifies each event with a small local LLM, and produces a report telling you which sources are signal vs noise and which Sentinel tier each one belongs in. The traffic actually reaching Sentinel is untouched.

### Why "Harbinger"?

A harbinger is someone who goes ahead of the main party and reports on what's coming. The tool goes ahead of your Sentinel ingestion and reports on what you're about to spend money on.

### Why was this built?

Sentinel charges by ingested gigabyte. Most organisations send everything to the Analytics tier "just in case". A significant slice of that spend is funding storage for liveness probes, cron ticks, and routine kernel chatter that no analyst will ever query. Sentinel offers cheaper tiers (Basic at ~1/5 cost, Auxiliary at ~1/100), but figuring out which sources should land where is a manual review job that operators rarely have time for. Harbinger automates the first pass.

### Is it free?

Yes. Apache 2.0. No commercial tier. No telemetry. No phone-home.

### Who maintains it?

[@azurebeard](https://github.com/azurebeard). See [`CONTRIBUTING.md`](CONTRIBUTING.md) if you want to help.

---

## Architecture and scope

### Why "observe-only"? Why doesn't it just route the traffic for me?

Three reasons:

1. **Blast radius.** Anything that modifies live security telemetry needs an approval workflow, threat model, and rollback path. Bundling that with a profiler doubles the surface area for marginal benefit.
2. **Trust.** Operators evaluating Harbinger should never wonder whether it might quietly drop a critical event. The answer is "no — by construction".
3. **Composability.** rsyslog and syslog-ng already do filtering well. Harbinger tells you *what* to filter; your existing tooling does the filtering.

See [`docs/architecture.md`](docs/architecture.md) § 1.1 and § 6.

### Could you add active routing as an opt-in feature?

No. The cost of supporting it (config validation, dry-run mode, audit trail, rollback, threat model, integration tests against a real Sentinel workspace) is large, and the value goes to operators who could equally well achieve the same outcome with five lines of rsyslog config. It's not on any future roadmap. See the non-goals table in [`docs/architecture.md`](docs/architecture.md) § 6.

### What about WEC/WEF for Windows events?

Out of scope. WEC/WEF is its own product surface (WS-Management / Kerberos / SOAP) and wrong shape for an observe-only profiler. Operators forward Windows events into Harbinger via NXLog, Winlogbeat, Snare, or any other agent that can speak JSON-over-syslog. For offline ingest, `harbinger replay-evtx` reads `.evtx` files directly. Recipes in [`docs/windows-events.md`](docs/windows-events.md).

### Why local LLMs only? Why not GPT/Claude/Gemini?

Two reasons:

1. **Data residency.** Event content includes hostnames, IPs, usernames, command lines. Sending that to a hosted LLM provider is a non-trivial data-protection conversation. Harbinger's design is "event content never leaves the host" — that's the only model that's safe out of the box.
2. **Cost.** Hosted inference per event would be financially silly at the volumes Harbinger is designed for (tens of thousands of events per minute, mostly cache hits).

If your environment is happy to send log content to a hosted LLM, you can swap the classifier — `harbinger/classifier.py` is the only file you'd change. But the OSS ships pointed at Ollama.

---

## Installation and operation

### Can I run this on a Mac?

For development, yes. The CLI runs fine on macOS. The documented production path (systemd unit) is Linux-only.

### Can I run it on Windows?

Harbinger itself runs on Linux. *Sending events from* Windows hosts is well supported — see [`docs/windows-events.md`](docs/windows-events.md) for NXLog, Winlogbeat, and EVTX recipes.

### What VM size do I need?

Minimum: 4 vCPU, 8 GB RAM, 20 GB disk for a single-host deployment with sub-second classification latency on `phi4-mini`. Smaller is workable for short captures or replay sessions. Full sizing in [`docs/benchmark.md`](docs/benchmark.md).

### Does it need a GPU?

No. `phi4-mini` runs comfortably on CPU. With a GPU every model latency collapses into sub-100 ms range; for sustained estates above ~1000 events/s a GPU is worth considering.

### Can I run it in a container?

Yes, though there's no pre-built image in the OSS release. The `Dockerfile` is left to the operator — the install is a `pip install -e .` plus a YAML config, so any minimal Python 3.11+ base image works. Don't forget to expose the listener port and mount a volume for `data/`.

### How do I make it survive a reboot?

Use the systemd unit at [`scripts/harbinger.service`](scripts/harbinger.service). Full recipe in [`docs/live-test.md`](docs/live-test.md) § 7b.

### How much disk does the accumulator use?

Bounded by the `accumulator.max_disk_percent` knob (default 2 % of total disk, clamped between 100 MB and 5 GB). Once the cap is reached, the oldest 10 % of windows are evicted. For a 1 TB disk: 20 GB ceiling, which translates to roughly 6 months of rollups at typical small-estate volumes.

### Can I run multiple instances?

Yes — each instance has its own SQLite accumulator. For high-throughput sharding, partition by source IP at the rsyslog/syslog-ng layer. For HA, run two instances against the same fan-out; each sees the full event stream and renders identical reports.

---

## Configuration

### Where do I configure things?

`config/harbinger.yaml`. The example with every knob documented inline is at [`config/harbinger.example.yaml`](config/harbinger.example.yaml). The schema reference for every config key is at [`docs/schema.md`](docs/schema.md) § 3.

### Can I change the Ollama model?

Yes — set `classifier.model` in the config. See [`docs/benchmark.md`](docs/benchmark.md) for trade-offs between `phi4-mini` (default), `qwen2.5:1.5b` (smaller/faster), `qwen2.5:3b` (better at noisy systems), and others.

### Can I make Harbinger render reports in GBP / EUR / JPY / ?

Yes. Two paths:

1. **Pinned rate** — set `pricing.currency: "GBP"` and add `currency_conversions: {GBP: 0.79}` to your config. The rate you supply is the multiplier from USD to your currency. Best for audit and compliance use cases.
2. **Hands-off** — set `pricing.currency: "GBP"` and run `harbinger refresh-fx` once to populate the Frankfurter (ECB) cache. Subsequent reports use the cached daily rate. Best for general operational use.

Operator-pinned rates always win over the FX cache.

### Can I disable network access entirely?

Yes. Set `pricing.offline: true` and `pricing.fx_offline: true`. Harbinger will use bundled illustrative pricing and operator-supplied currency rates (or fall back to USD with a WARNING).

### Can I mirror Frankfurter internally for an air-gapped environment?

Yes. Stand up a service that responds to `GET /latest?from=USD` with the same JSON shape Frankfurter does (`{"amount": 1.0, "base": "USD", "date": "...", "rates": {...}}`) and set `pricing.fx_api_url` to point at it.

---

## Classifier and reports

### How accurate is the classifier?

It depends on the model and your environment. `phi4-mini` (the default) handles common syslog shapes (`ssh-auth`, `cron`, `nginx-access`, `firewall-deny`, `windows-security-logon`) well — accuracy on those is in the 90 %+ range on internal benchmarks. Vendor-specific or unusual shapes can fail.

The confidence floor (default 0.6) catches the worst failure mode (confidently-wrong classifications) by downgrading them to `unknown`. The `average_confidence` field in the report tells you how sure the model was, and a high `unknown` count is a strong signal that the model isn't ready for your environment without tuning.

See [`LIMITATIONS.md`](LIMITATIONS.md) § 1 for the full breakdown.

### What is the confidence floor doing?

It's a guardrail against the model being confidently wrong. If the model returns `0.85` confidence but the floor is set to `0.6`, the classification is preserved as-is. If the model returns `0.45` confidence, the row is downgraded to `unknown / unknown / unknown` — the floor decides "we don't trust this result". The model's raw confidence is still preserved in `average_confidence` so you can see the gap.

Default 0.6 is conservative. Tune it:

- Lower (`0.3–0.5`) if you want the model's best guess even when it's hedging.
- Higher (`0.7–0.8`) if you want only high-confidence classifications and are happy with a larger `unknown` bucket.
- `0.0` disables the downgrade entirely.

### What does "unknown" mean in the report?

Three possible meanings, all valid:

1. The classifier returned an HTTP error or malformed JSON, and the pipeline fell through to a default unknown classification.
2. The model returned a real classification but the confidence was below the floor.
3. The few-shot prompts genuinely don't cover the log shape (rare vendor format, application telemetry, internal debug output).

A growing `unknown` bucket is a tuning signal. Look at the `sample_message` for affected rows and decide whether to extend the few-shot prompts, lower the floor, or accept the unknowns as truly novel traffic.

### Why are my recommendations all "Analytics"?

Likely causes:

- The classifier model is too small to discriminate. Try `qwen2.5:3b` or `llama3.2:3b`.
- The few-shot prompts don't match your environment. Extend `harbinger/prompts.py` with examples that look like your real traffic.
- Your environment really is high-signal everywhere. Possible but unusual.

### Can I see the model's reasoning?

Not by default — the classifier asks for the 4-tuple only. If you want to see why the model chose a label, run `harbinger run --log-level DEBUG` and look at the model output in the logs.

### How do I tune the classifier prompts?

Edit `harbinger/prompts.py`. Add or modify few-shot examples to match your environment. The structure is straightforward — each example is a `{"role": "user", "content": "<event>"}` → `{"role": "assistant", "content": "<json result>"}` pair.

After tuning, run `harbinger replay` against a captured syslog file and inspect the resulting report to verify the change had the intended effect.

---

## Cost projection

### How is `gb_per_day_projection` calculated?

`byte_count / duration_seconds × 86400 / 10^9`. Decimal GB (matches Azure billing). The `byte_count` is the raw UTF-8 byte length of the syslog line.

### How is `estimated_monthly_cost` calculated?

`gb_per_day_projection × 30.4375 × Azure per-GB rate for the tier`. The 30.4375 multiplier is the average days per month (`365.25 / 12`).

### Why does the projection assume a 24-hour rate when I only ran for an hour?

It's a projection — Harbinger is extrapolating an observed rate to a daily and monthly equivalent. For accurate projections, run Harbinger for at least 24 hours over a representative period (avoid weekends if your traffic is workday-dominated).

### Does Harbinger account for Sentinel free tier or commitment discounts?

No. The projection is "what would the per-GB rate cost?" without commitment-tier discounts, free-tier allowances, or transform-rule reductions at the DCR. See [`LIMITATIONS.md`](LIMITATIONS.md) § 3 for the full caveats. Treat the numbers as directional.

### Is the pricing data current?

Live API: 7-day cache. Run `harbinger refresh-pricing` to force a fetch. Offline / fallback: bundled illustrative rates with an `as_of` date in the output so you know how stale they are.

---

## Operational

### How do I know if events are being dropped?

Watch the heartbeat. `drops_classifier_q`, `drops_accumulator_q`, and `drops_rate_limit` should all be zero in steady state. If any of them grows, follow the tuning guide in [`docs/benchmark.md`](docs/benchmark.md).

### Why is the first event slow?

Cold-start. Ollama loads the model into memory on the first call (8–25 s on a small CPU VM). Subsequent calls run at 1–5 s. The default `classifier.preflight: true` setting performs one synthetic classification before the listener opens to absorb this cost.

### Why is the classifier latency creeping up?

Likely the cache is cold or the model is being evicted. Bump `classifier.cache_size` and check whether other processes are competing for memory. If you've swapped to a larger model, expect linearly higher per-call latency.

### My rsyslog forwarder is in a loop with Ollama. What do I do?

You've co-resident'd Harbinger and Ollama on the same host with rsyslog catching everything. Ollama's HTTP request logs get re-forwarded to Harbinger, which classifies them and asks Ollama, which logs the request, and so on. Two defences:

1. Configure rsyslog to exclude `ollama` and `harbinger` from the fan-out. The bundled `setup-syslog-server.sh` does this by default via the `LOOP_BREAK_FILTER` knob.
2. Use the listener-level `drop_programnames: [ollama, harbinger]` filter as a belt-and-braces fallback when sitting behind a collector that doesn't filter.

### Can I run Harbinger in a Kubernetes pod?

Yes, with caveats: the JVM-style sidecar pattern works well (Harbinger as a sidecar to a Fluent Bit / rsyslog log shipper). The bound queue + drop-on-overflow design means Harbinger never blocks the application pod even if Ollama is unreachable. SQLite on a PV works fine; expect roughly 50 IOPS sustained.

### How do I upgrade to a new version?

Bump the tarball/clone, re-run `./scripts/install.sh`. The accumulator's schema migrations are idempotent — pre-existing databases auto-migrate on open.

### What does the `as_of` date on pricing actually mean?

The date the bundled illustrative rates were last verified by hand against Microsoft's published list (for the offline / fallback path), or the date of the live API response (for the cached online path). It's surfaced in the report so consumers know how trustworthy the cost numbers are.

---

## Comparison

### How is this different from a Sentinel DCR transformation?

DCR transforms run at ingest time, modify or drop events on the way into Sentinel, and are tested via Azure's tooling. Harbinger runs alongside the ingestion path, never modifies traffic, and is tested via Python's normal CI tools. They solve different problems:

- DCR transforms: I know exactly what I want to drop or transform, and I want it enforced at ingest.
- Harbinger: I want to *figure out* what to drop or transform, and I want a report I can review before acting.

The natural workflow is "run Harbinger for a week to identify candidates → use the report to design DCR transforms → deploy the transforms".

### How is this different from CRIBL Stream / Logstash / Vector?

Those are general-purpose log pipelines that can route, transform, and filter at scale. Harbinger is a single-purpose profiler that classifies events with an LLM and produces a report. You could build something Harbinger-shaped on top of CRIBL or Vector by wiring up an Ollama HTTP destination plus your own aggregation; Harbinger is the off-the-shelf version focused on Sentinel cost optimisation.

### How does this compare to Microsoft Sentinel's own tier recommendations?

Microsoft has Sentinel Workbooks and the cost-management view that show ingest by table. Harbinger differs in two ways:

1. **Pre-ingest visibility.** Microsoft's tools tell you what's already in Sentinel. Harbinger tells you what's *about to be* in Sentinel — useful before you commit to a tier change.
2. **Event-level classification.** Microsoft's tools are table-level. Harbinger classifies each event, so two sources sending into the same table can get different tier recommendations.

Both views are useful; they answer different questions.

---

## Project and licence

### Can I use Harbinger commercially?

Yes — Apache 2.0 allows commercial use, modification, redistribution, and patent grant. No royalty, no attribution-in-product requirement (the licence is in the repo and that's enough).

### Can I fork and rename it?

Yes. Apache 2.0. Please don't claim Harbinger is yours, but a fork under a new name is fine. The licence requires you keep the original copyright notice in source files you copy unchanged.

### Will you accept my pull request?

If it's in scope (see [`CONTRIBUTING.md`](CONTRIBUTING.md)), well-tested, and the change is a clean improvement — yes. If it's a non-goal (active routing, cloud inference, WEC/WEF, etc.) — no. Open an issue first for anything beyond a typo or one-line fix.

### Is there commercial support?

Not currently. File issues on GitHub. Security issues via the disclosure process in [`SECURITY.md`](SECURITY.md).

### Is there a roadmap?

Not a committed one. The pre-1.0 backlog has all shipped. Future direction is issue-driven. See [`docs/roadmap.md`](docs/roadmap.md) for the release history and the permanent-non-goals list.
