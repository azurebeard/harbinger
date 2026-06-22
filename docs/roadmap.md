# Harbinger — Roadmap

## Scope

**Harbinger is observe-only by design.** It listens to forwarded syslog,
classifies events with a local model, and writes profile reports.
It never modifies, routes, filters, or otherwise interferes with live
traffic going to Sentinel.

Active routing was on the early backlog and was dropped on 2026-06-19:
changing live ingestion is a different product shape (approval
workflows, threat model, blast radius on production telemetry) and
out of scope for this codebase. Operators who want a routing layer
build it downstream of the report — e.g. rsyslog `if $programname ==
'x' then stop` rules, or syslog-ng filters keyed on the recommended
tiers from Harbinger's output. This boundary is permanent.

## v0.1.0 — observe-only profiler ✅ released 2026-05-06

Goal: produce a profile report classifying signal vs noise per log source, with Sentinel tier recommendations and Azure meterage (GB/day projections).

- [x] Repo scaffold (Apache 2.0, Python 3.11+, Typer, pytest)
- [x] Syslog UDP/TCP listener (RFC 3164 + 5424)
- [x] Parser (`SyslogEvent` dataclass, best-effort)
- [x] CLI (`harbinger run`, `harbinger version`)
- [x] Ollama classifier wrapper (Phase 1)
- [x] SQLite accumulator with disk-% retention (Phase 2)
- [x] JSON + Markdown profile report renderer + `harbinger report` CLI (Phase 3)
- [x] Pipeline wiring in `harbinger run` (listener → classifier → accumulator) — Phase 4
- [x] Schema lockdown — public JSON Schema + `docs/schema.md` (Phase 5)
- [x] Integration test + syslog-ng/journald docs + benchmark guide (Phase 6)
- [x] Full security review + commit — Phase 7 (verdict: Approved)

## v0.1.1 — hardening patch ✅ released 2026-05-06

All four open security-review carry-over from the v0.1.0 verdict resolved:
- TCP listener concurrency cap (SEC-L-01a)
- `LimitOverrunError` graceful recovery (SEC-L-01b)
- Classifier cache-key collision fix — full-message blake2b hash (SEC-L-03)
- Per-source token-bucket rate cap (SEC-L-04)

## v0.2.0 — monetary cost projection ✅ released 2026-05-06

- `harbinger/pricing.py` with hardcoded **UK South** Sentinel rates (USD), "valid as of" docstring
- `SourceReport.estimated_monthly_cost` (per-tier breakdown + recommended-tier value)
- `tier_savings_usd_per_month` headline + Markdown callout when > 0
- `scripts/refresh-pricing.py` regenerates `pricing.py` from Azure Retail Prices API on demand

## v0.3.0 — parser depth ✅ released 2026-05-06

- Typed RFC 5424 structured-data (`dict[str, dict[str, str]]`) with proper `\]` `\"` `\\` escape handling
- Parser-side anomaly flags: `missing_priority`, `unknown_format`, `future_timestamp`, `oversized_message`, `malformed_structured_data`
- Opt-in multiline event joining via `ListenerConfig.multiline_join_window_seconds` (default off)

## v0.4.0 — anomaly visibility + multiline cap ✅ released 2026-05-06

- Top-level `anomalies` and per-source `flags` in `profile.json`
- `ListenerConfig.max_pending_multiline_sources` (default 1000) with LRU eviction (closes SEC-OBS-2)
- Schema bumped to `profile-v0.3.json`

## v0.4.1 — live-test enablers ✅ released 2026-05-06

- `harbinger replay <file>` for offline pipeline runs
- `harbinger smoketest` for end-to-end install validation
- `docs/live-test.md` VM playbook

## v0.5.0 — live Azure Retail Prices API ✅ released 2026-05-06

- `harbinger.pricing` lazy-loads: cache → API → bundled fallback
- `harbinger refresh-pricing` CLI for on-demand refresh
- `pricing:` config block (`cache_path`, `ttl_seconds`, `offline`)
- `HARBINGER_PRICING_OFFLINE=1` env var for air-gapped operators
- Tests stay deterministically offline via `conftest.py` autouse fixture

## v1.0.0 — first public release ✅ released 2026-06-22

- Documentation-only refresh ahead of the public flip. No code change versus v0.9.1.
- README rewritten to reflect the v0.9 capability surface (Windows ingest, FX cache, multi-region pricing, hardened systemd unit). Broken `pip install -e ".[dev,classifier]"` (non-existent extra) replaced with the working `./scripts/install.sh` flow.
- Model guidance aligned across README / live-test / benchmark / example config on `phi4-mini` as the recommended default, with documented alternatives.
- `docs/live-test.md` tarball path updated to track the v1.0.0 release tag.
- 215 tests pass (unchanged). Release CI gated on `pip-audit` (clean) + `pytest`.

## v0.9.1 — transitive CVE patches ✅ released 2026-06-19

- Closes OPEN-1 from the comprehensive security review
- `urllib3>=2.7.0`, `idna>=3.15` pinned in `pyproject.toml` dependencies
- `scripts/install.sh` defensively upgrades both for existing venvs
- No code change; `pip-audit` clean on fresh install

## v0.9.0 — Windows event ingestion ✅ released 2026-06-19

- `harbinger/windows.py` — new module, `WindowsEvent` dataclass + JSON-over-syslog detection
- `SyslogEvent.windows` — optional sub-struct populated when the parser detects NXLog or Winlogbeat output
- 3 Windows few-shot anchors (Security 4624, Sysmon 1, Defender 1116) + compact summary form for the prompt
- Accumulator schema migration: 3 new histogram columns (`event_id`, `channel`, `provider`)
- Reporter: per-source `WindowsBreakdown` (top 20 EventIDs, channels, providers); `null` on non-Windows rows
- Schema bump to `profile-v0.4.json` — additive `windows` sub-struct on SourceReport
- New CLI: `harbinger replay-evtx <file>` — optional `pip install "harbinger[evtx]"` extra
- `docs/windows-events.md` — NXLog CE / Winlogbeat / EVTX operator recipes
- Backwards-compatible: v0.8.x databases auto-migrate on Accumulator open; v0.8.x callers unaffected
- 215 tests pass (+25 new). Scope deliberately excludes a native WEF/WEC implementation (out of shape for an observe-only profiler).

## v0.8.0 — optional FX cache ✅ released 2026-06-19

- `harbinger/fx.py` — new module, lazy cache + Frankfurter (ECB) provider
- `harbinger refresh-fx` — new CLI command, populates `data/fx-cache.json` on demand
- `PricingConfig.fx_*` — five new operator knobs (cache path, TTL, offline, base, API URL)
- `pricing.conversion_factor()` resolution: operator map → fx cache → 1.0+WARNING
- Operator's `currency_conversions` always wins — v0.6 workflow unchanged for fixed-rate / audit use cases
- Configurable provider URL — air-gapped operators can mirror Frankfurter internally
- 171 tests pass (+17 new)

## v0.7.0 — classifier quality + ergonomics ✅ released 2026-06-19

- `ClassifierConfig.confidence_floor` (default 0.6) — downgrades model results below the floor to `unknown / unknown / unknown` (original confidence preserved for tuning visibility)
- `ClassifierConfig.max_body_chars` (default 1024) — bounds prompt input length; truncated marker `…[truncated]` so the model knows it sees a partial event
- `ClassifierConfig.preflight` (default true) — `Classifier.preflight()` warms the model with one synthetic classification before the listener opens
- `prompts.FEW_SHOT_EXAMPLES` gains an explicit `unknown` anchor so small models have a learned escape hatch
- `config/harbinger.example.yaml` documents all v0.6.4 + v0.7.0 knobs
- Minor bump because the same syslog stream produces materially different reports on v0.7.0 vs v0.6.x (more events land in the `unknown` bucket)
- No schema change — `profile-v0.3.json` already supported `"unknown"`
- 154 tests pass (+9 new)

## v0.6.4 — defense-in-depth patch ✅ released 2026-06-19

- `.gitleaks.toml` allowlist for `localhost:11434` (kills 9-verdict false-positive streak)
- `ListenerConfig.drop_programnames` — defensive in-process filter for the Harbinger -> Ollama loop, complementing the v0.6.3 rsyslog-level filter
- `harbinger.parser` — RFC 3164 now populates `app_name` and `proc_id` (previously always None for 3164)
- `harbinger.cli` — centralised `_configure_logging()` that caps `httpx` at WARNING (eliminates per-Ollama-call log spam)
- 145 tests pass (+7 new)

## v0.6.3 — loop-break filter ✅ released 2026-06-19

- `setup-syslog-server.sh` gains `LOOP_BREAK_FILTER` (default on) + `LOOP_BREAK_PROGRAMS` knob
- Generated rsyslog config wraps the fan-out in a `programname != 'ollama' and ...` filter
- Eliminates the Harbinger -> Ollama -> rsyslog -> Harbinger feedback amplification loop (which inflated event volume ~20× in the live test)
- No application code change — pipeline already proved stable under the unfiltered load (0 drops in 70 min @ 1215 events)

## v0.6.2 — install ergonomics ✅ released 2026-06-19

- `scripts/install.sh` one-shot installer
- `./harbingerctl` venv-less launcher at the repo root
- `scripts/harbinger.service` hardened systemd unit template
- `.github/workflows/release.yml` auto-creates GitHub Releases on tag push
- Fresh-VM install cut from ~8 steps to 4 commands

## v0.6.1 — pricing matcher fix + perf patch ✅ released 2026-06-19

- `pricing.PRODUCT_NAME` corrected (`"Microsoft Sentinel"` → `"Sentinel"`); live API integration now works
- Bundled fallback rates refreshed to today's verified UK South values
- Default `classifier.timeout_seconds` raised 10s → 30s for slow-CPU cold-start
- Few-shot prompt trimmed 7 → 4, Ollama `num_ctx`/`num_predict` bounded
- Smoketest fixture uses a 5-host pool — profile reports are human-readable

## v0.6.0 — multi-region + multi-currency ✅ released 2026-05-06

- `PricingConfig.region` configurable; per-region cache files
- `PricingConfig.currency` + `currency_conversions` (operator-supplied factors)
- `harbinger.pricing.monthly_cost()` returns the configured currency
- No public schema change — `pricing.region`/`pricing.currency` are already documented as operator-set

## Backlog (no fixed order)

- ~~Windows Event ingestion~~ → shipped in v0.9.0
- ~~Forex API refresh script~~ → shipped in v0.8.0

> **Dropped 2026-06-19:**
> - Sentinel Log Analytics push (DCR-based)
> - Analyst feedback loop (CLI confirm/override of classifications)
> - **Active tier routing** — see the Scope section above. Permanently
>   out of scope: changes live ingestion, which this tool will not do.

## Backlog (before public flip)

- Multi-region pricing support (config-driven `pricing.region`; multiple region rate tables in `pricing.py`)
- Multi-currency conversion (GBP / EUR via a fixed-rate table OR a daily refresh script)

## v0.3 — monetary cost projection

- Hardcoded Sentinel pricing module (`harbinger/pricing.py`) with "valid as of" docstring per region/tier
- Cost projection added to the profile report alongside meterage
- `scripts/refresh-pricing.py` helper to regenerate the hardcoded rates
- Visual cost dashboard remains in the productised tier (v1.0)

## v0.3 — Windows Event Collector

- WEC subscription support
- Windows event channel classification (Security, System, Application, Sysmon, Defender)

## v1.0 — productised cloud edition

- Hosted dashboard
- Hosted inference (faster, no GPU prerequisite)
- Curated, validated rule packs by workload
- Policy engine with approval workflows
- Cost modelling visualisation UI
- Azure Marketplace ISV listing

## Open questions tracked from handover

| # | Question | Owner | Status |
|---|----------|-------|--------|
| 1 | Final name — Harbinger vs Prelude? | product | Working: Harbinger (OSS), Prelude reserved as productised brand |
| 2 | Ollama model — Phi-4-mini vs Llama 3.2 3B? | dev | benchmark in v0.1 |
| 3 | Classification prompt — zero-shot or few-shot? | dev | start few-shot with fixtures |
| 4 | Anonymisation spec for cloud send | security review | required before cloud path lands |
| 5 | Sentinel pricing — hardcode or Retail Prices API? | dev | Retail Prices API (auto-refreshing) |
| 6 | rsyslog example in quickstart? | docs | done — see `quickstart.md` |
