# Changelog

All notable changes to Harbinger are recorded here. Format is loosely based on [Keep a Changelog](https://keepachangelog.com/) and Harbinger follows [Semantic Versioning](https://semver.org/).

## [1.0.0] — 2026-06-22

First public release. Apache 2.0.

### Capabilities

**Syslog ingest**
- UDP/TCP listener on configurable host:port (default `127.0.0.1:1514`, no root required)
- RFC 3164 and RFC 5424 parsing
- Per-source rate limiting (token bucket), TCP connection cap, configurable programname filter
- Optional multiline event join with LRU-bounded pending set
- Anomaly detection (missing priority, future timestamps, oversized messages, malformed structured data)

**Classification**
- Ollama-backed classifier with confidence floor, body truncation, preflight warmup
- Few-shot prompting with explicit `unknown` anchor so small models have a learned escape hatch
- Content-hash LRU cache to skip repeat events
- Per-event timeout with graceful fall-through to `signal_grade=unknown`

**Windows events**
- JSON-over-syslog detection for NXLog and Winlogbeat formats
- Per-source Windows breakdowns (top EventIDs, channels, providers)
- Optional offline `.evtx` file ingest via `harbinger replay-evtx`
- Operator recipes in [`docs/windows-events.md`](docs/windows-events.md)

**Accumulation and reporting**
- SQLite (WAL mode) with disk-bounded retention and idempotent migrations
- JSON + Markdown reports (HTML template included), JSON Schema-pinned at `profile-v0.4.json`
- Live Azure Retail Prices API integration with region- and currency-aware caching
- Optional Frankfurter (ECB) FX cache for hands-off currency conversion
- Air-gapped support (`pricing.offline: true`, `pricing.fx_offline: true`)

**CLI**
- `harbinger run` — pipeline
- `harbinger report` — render profile report from accumulator state
- `harbinger replay <file>` — offline pipeline against captured syslog
- `harbinger replay-evtx <file>` — offline Windows event log ingest
- `harbinger smoketest` — synthetic-event end-to-end install validation
- `harbinger refresh-pricing` — force-refresh Azure pricing cache
- `harbinger refresh-fx` — populate Frankfurter FX cache

**Operations**
- One-shot installer ([`scripts/install.sh`](scripts/install.sh))
- Repo-root launcher ([`./harbingerctl`](./harbingerctl)) — invokes the venv-installed CLI without activation
- Hardened systemd unit template ([`scripts/harbinger.service`](scripts/harbinger.service)) with `NoNewPrivileges`, `ProtectSystem=strict`, `MemoryDenyWriteExecute`, `RestrictAddressFamilies`
- rsyslog collector setup script ([`setup-syslog-server.sh`](setup-syslog-server.sh)) with configurable loop-break filter to prevent self-amplification when Ollama and Harbinger co-reside

**Quality**
- 215 tests pass against the runtime suite (one opt-in real-Ollama integration test skipped by default)
- Release CI gated on `pip-audit` (clean against runtime dependency closure) and `pytest`
- Minimum-version pins on `urllib3>=2.7.0` and `idna>=3.15` so fresh installs pass `pip-audit` without waiting for upstream re-pinning

### Permanent scope boundaries

Harbinger is **observe-only by design**. It does not modify, route, filter, or otherwise interfere with traffic flowing to Sentinel. Operators who need a routing layer build it downstream of the report (e.g. rsyslog `if $programname == 'x' then stop` rules, syslog-ng filters keyed on the recommended tiers).

See [`docs/roadmap.md`](docs/roadmap.md) for the full list of capabilities deliberately excluded from this codebase (native WEC/WEF endpoint, Sentinel Log Analytics push, analyst feedback loop) and the rationale for each.

### Requirements

- Python 3.11+
- Linux (tested on Ubuntu 22.04 / 24.04; any modern Debian or RHEL family should work)
- Ollama with one supported model pulled (default recommendation: `phi4-mini`)
- 4 vCPU / 8 GB RAM / 20 GB disk for a single-host deployment with sub-second classification latency

Full sizing guidance in [`docs/benchmark.md`](docs/benchmark.md).
