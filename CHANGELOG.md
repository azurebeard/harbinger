# Changelog

All notable changes to Harbinger are recorded here. Format is loosely based on [Keep a Changelog](https://keepachangelog.com/) and Harbinger follows [Semantic Versioning](https://semver.org/).

## [1.0.1] — 2026-06-22

Comprehensive documentation remediation. No code changes; same 215 tests pass; same `pip-audit` clean dependency closure; same `profile-v0.4.json` schema.

### Documentation rewrites

- **`README.md`** — reorganised to answer the spec questions (what, why, how, observe-only rationale, install, quick start, example output, requirements, security considerations, limitations, roadmap, documentation index). Added a contents table, badges, and a Mermaid architecture overview.
- **`docs/architecture.md`** — restructured around the five design principles (observe-only, local-first AI, human approval, no upstream back-pressure, transparency). Added Mermaid component diagram, Mermaid data-flow sequence diagram, explicit trust-boundary diagram, exhaustive failure-modes table, and a non-goals section with rationale for each excluded capability.
- **`docs/schema.md`** — regenerated from `harbinger/schema/profile.schema.json` and the source code. Now documents the full v0.4 schema (including the Windows sub-struct), all v0.6/v0.7/v0.8 config knobs (rate limiting, multiline join, drop programnames, confidence floor, body truncation, preflight, multi-region pricing, currency conversions, FX cache), every CLI command and flag, and the heartbeat counter set.

### New documents

- **`docs/sample-profile.json`** — complete realistic example covering Linux events, Windows events, anomalies, and noise sources. Validates against `profile-v0.4.json` (verified in CI via the schema round-trip test).
- **`SECURITY.md`** — security model, threat model (in-scope and out-of-scope), disclosure process via GitHub Security Advisories, dependency policy, reproducible-audit instructions.
- **`LIMITATIONS.md`** — honest accounting of what Harbinger can and can't do across classification, operations, cost projection, ingest, classifier output, and reporting. Closes the gap between the README's high-level claims and the underlying engineering reality.
- **`CONTRIBUTING.md`** — development setup, test layout, coding standards, public-schema stability policy, pull-request workflow, release process.
- **`FAQ.md`** — frequently asked questions across general / architecture / installation / configuration / classifier / cost projection / operational / comparison / project topics.
- **`docs/BLOG_IDEAS.md`** — ten blog post ideas for promoting Harbinger without crossing into marketing.
- **`docs/TALK_TRACKS.md`** — five conference session ideas at varying depths.

### Updated documents

No source files changed. Only the docs.

### Why a patch release

This is documentation-only with no behaviour change. Patch release is the correct semver gate. The `harbinger.__version__` bumps to `1.0.1` so users can see at a glance that they're on the docs-complete release.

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
