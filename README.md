# Harbinger

> An AI-powered log pre-classifier for Microsoft Sentinel.

**Status:** v1.0.0 — observe-only profiler, production-ready
**Licence:** [Apache 2.0](LICENSE)
**Repo:** https://github.com/azurebeard/harbinger

---

## What it does

Harbinger sits **in front of** Microsoft Sentinel ingestion. It listens to syslog traffic forwarded by rsyslog or syslog-ng, classifies each event with a local Ollama model, and produces a profile report that tells you:

- What is high-signal vs noise per log source
- Which Sentinel tier (Analytics / Basic / Auxiliary) each source belongs in
- Estimated GB/day volume and monthly cost projection (live Azure Retail Prices API, region- and currency-aware)
- Top noise sources you could suppress or tier down
- Windows-side breakdowns (top EventIDs, channels, providers) when NXLog or Winlogbeat is forwarding events as JSON-over-syslog

**Harbinger is observe-only by design.** It runs alongside your existing flow, classifies in shadow mode, and outputs a report. It does not filter, route, or otherwise modify the traffic going to Sentinel — and never will. Active routing is a different product shape (approval workflows, threat-model, blast radius on live ingestion) and out of scope for this codebase. If you need a routing layer, build it downstream of the report using `rsyslog` or `syslog-ng` filters keyed on the recommended tiers.

---

## Quickstart

```bash
# 1. Clone (or download a release tarball) and install
git clone https://github.com/azurebeard/harbinger.git
cd harbinger
./scripts/install.sh

# 2. Pull a local model
ollama pull phi4-mini

# 3. Start the listener (binds 127.0.0.1:1514 UDP by default — needs no root)
./harbingerctl run --config config/harbinger.yaml --heartbeat 5

# 4. Send 200 synthetic events from a second shell
./harbingerctl smoketest --count 200

# 5. Render a report
./harbingerctl report --since 5m --output-dir ./reports
```

See [`docs/quickstart.md`](docs/quickstart.md) for an rsyslog forwarding example and [`docs/live-test.md`](docs/live-test.md) for the 30-minute VM playbook including systemd deployment.

---

## Requirements

| Component | Minimum |
|---|---|
| Python | 3.11+ |
| Ollama | Latest stable, with one supported model pulled |
| OS | Linux (tested on Ubuntu 22.04 / 24.04; any Debian or RHEL family should work) |
| vCPU | 4 (for sub-second classifications on CPU; fewer is workable but cold-starts are slower) |
| RAM | 8 GB |
| Disk | 20 GB (Ollama + model + Harbinger + SQLite retention) |

Default recommended model is `phi4-mini` — small, CPU-friendly, ~0.4 s p95 on a 4-vCPU host. Alternatives benchmarked in [`docs/benchmark.md`](docs/benchmark.md).

---

## Architecture

```
[Linux syslog sources] ──► [rsyslog / syslog-ng] ──► [Microsoft Sentinel]  (unchanged)
                                  │
                                  │ fan-out (UDP/TCP 1514)
                                  ▼
                  ┌────────────────────────────────┐
                  │         HARBINGER              │
                  │  Listener → Parser →           │
                  │  Classifier (Ollama) →         │
                  │  Accumulator (SQLite) →        │
                  │  Reporter (JSON + Markdown)    │
                  └────────────────────────────────┘
                                  │
                                  ▼
                    Profile report + tier recommendations
```

Windows events flow in via NXLog / Winlogbeat over the same syslog transport, or via `harbinger replay-evtx` for offline `.evtx` files. See [`docs/windows-events.md`](docs/windows-events.md).

Full design: [`docs/architecture.md`](docs/architecture.md). Roadmap and scope boundaries: [`docs/roadmap.md`](docs/roadmap.md). Output schema contract: [`docs/schema.md`](docs/schema.md).

---

## What's in v1.0

- Syslog listener (RFC 3164 + 5424 + JSON-over-syslog Windows event detection) with per-source rate limiting, TCP connection cap, multiline join, and configurable programname filter
- Ollama-backed classifier with confidence floor, body truncation, preflight warmup, and a content-hash LRU cache
- SQLite accumulator with WAL mode, disk-bounded retention, and idempotent migrations
- JSON + Markdown profile reports (JSON Schema-pinned at `profile-v0.4.json`) with Azure Retail Prices integration, multi-region pricing, multi-currency conversion, and optional Frankfurter FX cache
- One-shot installer (`scripts/install.sh`), launcher (`./harbingerctl`), and hardened systemd unit template
- `harbinger smoketest`, `harbinger replay`, `harbinger replay-evtx`, `harbinger refresh-pricing`, `harbinger refresh-fx` CLI commands
- 215 tests; release CI gated on `pip-audit` (clean) + `pytest`

Detailed change history: [`CHANGELOG.md`](CHANGELOG.md).

---

## Open-core principle

The OSS edition is **complete and useful standalone** — not a teaser. A productised cloud edition with hosted inference, managed dashboards, curated rule packs, and policy/approval workflow is on the roadmap as a separate offering.
