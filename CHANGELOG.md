# Changelog

All notable changes to Harbinger are recorded here. Format is loosely based on [Keep a Changelog](https://keepachangelog.com/) and Harbinger follows [Semantic Versioning](https://semver.org/).

## [1.0.0] — 2026-06-22

First public release.

No code change versus v0.9.1 — same pipeline, same schema (`profile-v0.4.json`), same 215 tests passing, same CI gates (`pip-audit` clean + `pytest`). v1.0.0 is a documentation-only refresh that:

- Rewrites `README.md` to reflect the v0.9 capability surface (Windows event ingestion, optional FX cache, multi-region pricing, hardened systemd unit). Removes a broken `pip install` reference (the non-existent `classifier` extra) that had been carried over from the v0.1 scaffold.
- Aligns model guidance across `README.md`, `docs/live-test.md`, `docs/benchmark.md`, and `config/harbinger.example.yaml` on a single recommended default (`phi4-mini`) with documented alternatives (`qwen2.5:1.5b`, `qwen2.5:3b`, `llama3.2:3b`, `gemma2:2b`) and their CPU-latency trade-offs.
- Updates `docs/live-test.md` so the documented tarball install path tracks the v1.0.0 release tag.
- Removes the v0.1-era status checklist from the README and replaces it with a v1.0 capability summary plus links to the canonical reference docs.

The version bump to 1.0.0 reflects the maturity of the codebase (12 internal releases over two months, comprehensive security review with Approved verdict, CI-gated release path) rather than any feature delta versus v0.9.1.

## [0.9.1] — 2026-06-19

Closes OPEN-1 from the comprehensive security review.

Bumps minimum-version pins on two transitive dependencies (both pulled in via `httpx`) so fresh installs run `pip-audit` clean:

- `urllib3>=2.7.0` — closes PYSEC-2026-141 / -142 (redirect + proxy handling). Harbinger does not follow redirects or use proxies on the pricing/FX endpoints; reachability was indirect, but visible to operators auditing the dep tree.
- `idna>=3.15` — closes PYSEC-2026-215 (hostname encoding). Harbinger's outbound hostnames (`prices.azure.com`, `api.frankfurter.app`, `localhost:11434`) are pure ASCII; reachability was none in practice, but again visible to `pip-audit`.

`scripts/install.sh` gains a defensive `pip install --upgrade urllib3 idna` line so existing operators on older venvs pick up the patches on next install without needing a venv rebuild.

No code change. No schema change. 215 tests pass.

## [0.9.0] — 2026-06-19

Windows event ingestion. Profile reports now include per-source Windows event breakdowns (top EventIDs, channels, providers) when NXLog or Winlogbeat is forwarding events as JSON-over-syslog. New optional `harbinger replay-evtx <file>` command for offline ingest of binary `.evtx` files. Schema bumps to `profile-v0.4.json` (additive `windows` sub-struct on each per-source row). 215 tests pass (+25 new).

Scope deliberately kept narrow: Harbinger does **not** implement a WEF / WEC server. The right shape is "operator already runs NXLog or Winlogbeat or a Windows Server WEC; harbinger consumes downstream over the existing syslog transport." See [`docs/windows-events.md`](docs/windows-events.md) for the three operator paths.

### Added — `harbinger/windows.py` (parser support)
- New `WindowsEvent` dataclass: `event_id`, `channel`, `provider`, `level`, `task`, `event_data: dict[str, str]`.
- `try_extract(message) -> WindowsEvent | None`: detects a balanced JSON `{...}` in the syslog message body and extracts Windows fields. Recognises two source-format shapes:
  - **NXLog `to_json()`** (top-level `EventID`, `Channel`, `SourceName`, `EventData`)
  - **Winlogbeat / ECS dot-notation** (`event.code`, `winlog.channel`, `event.provider`, `winlog.event_data.*`)
- Brace-balanced JSON-object scanner (no regex; respects double-quoted strings and backslash escapes) — handles JSON with literal `}` inside `EventData` values like PowerShell command lines.
- Silent on every failure path: no JSON, malformed JSON, non-object JSON, missing signature → returns `None`. Non-Windows traffic pays a `str.find("{")` per event.

### Added — `SyslogEvent.windows` (parser integration)
- New optional field on `SyslogEvent`, defaults to `None`. Populated by the parser when `windows.try_extract(message)` finds a Windows event. All v0.8.x callers that ignore the field keep working.

### Added — `harbinger/prompts.py` extensions
- 3 new Windows few-shot anchors covering the high-density Windows security sources: Security 4624 (Logon), Sysmon 1 (Process Create), Defender 1116 (Malware Detected). Drives the classifier toward consistent `windows-*` log_type names.
- New `_summarize_windows(event)` helper: when `event.windows is not None`, the classifier user-turn shows a compact `Windows event | id=X | channel=Y | task=Z | data={...}` form instead of the raw 500-1000 char NXLog/Winlogbeat JSON. Both saves tokens and gives small models a cleaner reasoning surface. Truncation (`max_body_chars` from v0.7.0) still applies if the summary is long.

### Added — `harbinger/accumulator.py` migration
- Schema v0.9.0 adds three new TEXT columns: `event_id_histogram`, `channel_histogram`, `provider_histogram` (all default `'{}'`).
- Idempotent `_migrate_v090()` runs `ALTER TABLE ADD COLUMN` against any pre-v0.9.0 database missing the columns. v0.8.x sqlite files keep working — opened DBs are upgraded in place; existing rows continue to read back with empty Windows histograms.

### Added — `harbinger/reporter.py` — `WindowsBreakdown` sub-struct
- New `WindowsBreakdown` dataclass: `top_event_ids` (capped at top 20 by count), `channels`, `providers`. Attached to `SourceReport.windows` only when a (source, log_type) row actually saw Windows events; non-Windows rows render with `windows: null` and don't bloat the JSON.

### Added — `harbinger refresh-fx`-style new CLI: `harbinger replay-evtx <file>`
- Iterates records from a binary `.evtx` file (Windows Event Log forensic format), parses each record's Windows Event XML, and pushes through the classifier + accumulator pipeline.
- Optional `evtx` extra (`pip install "harbinger[evtx]"`) gates the `python-evtx` dependency. The runtime pipeline does NOT require python-evtx; only this command does.
- Lazy import with a helpful error: missing python-evtx surfaces `RuntimeError: ... Install with: pip install "harbinger[evtx]"` rather than `ImportError`.
- Same accumulator → same `harbinger report` rendering. EVTX-sourced and syslog-sourced events coexist in one database.

### Changed — schema bump to `profile-v0.4.json`
- Adds optional `windows` property to the SourceReport definition (type `["object", "null"]`, not in `required`). v0.3-aware consumers must accept the new optional property (the `additionalProperties: false` on SourceReport required this addition explicitly).
- `windows` properties: `top_event_ids` (object of stringified-int keys → int counts), `channels` (object), `providers` (object). All three are required when the parent object is present.

### Changed — `.gitleaks.toml` allowlist
- Added the Windows Event XML namespace URN (`http://schemas.microsoft.com/win/2004/08/events/event`) to the allowlist. This is an opaque namespace identifier (Microsoft has used it since Vista in 2006), not an HTTP endpoint that gets fetched. Surfaces in `harbinger/evtx_replay.py` and the EVTX test fixtures.

### Changed — `tests/conftest.py`
- No change required — pricing/fx fixtures unaffected.

### Added — documentation
- `docs/windows-events.md` — operator recipes for the three Windows ingestion paths (NXLog CE, Winlogbeat via Logstash, EVTX file replay). Includes volume-tuning guidance and three troubleshooting scenarios.

### Notes
- **The Markdown report does not yet render the `windows` block.** Reports show event_id_histogram via the JSON output only in v0.9.0. Markdown rendering is queued as a v0.9.x ergonomic patch — the JSON is the public stability contract; Markdown is for human readers and changing freely.
- A rules-first classifier (bundled table for known EventIDs that short-circuits Ollama) was discussed during scoping and deferred. Few-shot anchors handle the common cases at acceptable accuracy in the meantime.
- Direct WEC ingestion (Harbinger as the WEF endpoint, speaking WS-Management) was discussed and ruled out — it's a fundamentally different product shape (Kerberos / certs / SOAP) and not what an observe-only profiler should be doing.

## [0.8.0] — 2026-06-19

Optional foreign-exchange cache. Operators who maintain `currency_conversions` by hand keep that workflow (and that map always wins); operators who want hands-off FX can now run `harbinger refresh-fx` on a schedule and leave the conversion map empty. Frankfurter (ECB-sourced, free, no key) is the default provider; configurable for air-gapped mirrors. No schema change. 171 tests pass (+17 new).

### Added
- `harbinger/fx.py` — new module mirroring the `harbinger/pricing.py` shape (lazy cache → API → empty-fallback, with reset for tests). Public surface: `configure()`, `reset()`, `load_rates()`, `rate_for(currency)`, `update_cache()`.
- `harbinger refresh-fx` — new CLI command. Forces a fresh fetch from the configured provider (default Frankfurter), writes `data/fx-cache.json`, prints common-currency rates and a summary of the long tail.
- `PricingConfig.fx_cache_path / fx_ttl_seconds / fx_offline / fx_base / fx_api_url` — five new operator-facing knobs, all with safe defaults.
- `config/harbinger.example.yaml` — documents all five knobs with explicit guidance on when to use the FX cache vs. when to keep `currency_conversions` pinned.
- `tests/test_fx.py` — 17 tests covering rate semantics, cache read/write, stale cache, wrong-base cache, corrupt cache, offline mode, explicit-refresh-bypasses-offline, API failure modes, malformed-rate filtering, and three pricing-integration cases (operator override wins, fx fallback, final 1.0 fallback).

### Changed
- `harbinger/pricing.py::conversion_factor()` — resolution order is now (1) operator's `currency_conversions[CURRENCY]`, (2) `fx.rate_for(CURRENCY)`, (3) `1.0` with WARNING. Operator entries always win; the cache fills gaps. v0.7.x callers who never populated the fx cache see identical behaviour — `fx.rate_for()` returns `None` for everything when no cache exists, so the function still falls through to `1.0`.
- `harbinger/cli.py::report()` — wires `cfg.pricing.fx_*` into `fx.configure()` so the cache is consulted (with the same offline / TTL knobs that govern pricing).
- `tests/conftest.py` — `fx` is now reset to defaults and forced offline at the start of each test, mirroring how `pricing` has been isolated since v0.5.

### Why
The v0.6.0 multi-currency work made `currency_conversions` an operator-maintained map. That's the right answer for compliance / audit / quarter-end reporting (operator pins the rate). It's the wrong answer for hands-off deployments where the operator wants their report to render in GBP/EUR/JPY without remembering to refresh the map. v0.8.0 is the hands-off path; the manual path is unchanged.

Frankfurter chosen as default because: free, no API key, no signup, ECB-sourced (authoritative), open-source backend (auditable), used by lots of OSS projects, updated on TARGET working days (predictable). The endpoint is configurable so operators can swap providers without touching code.

### Notes
- The fx cache holds rates with `base=USD` to match the Retail Prices API output — single-step conversion math, no double-hop.
- Failure is silent at load time and loud at fetch time. `report` with no cache and no operator entry logs a WARNING and renders in USD-equivalent (1.0 factor) — never crashes. `refresh-fx` with a failed fetch exits non-zero with a clear error message.
- `update_cache()` bypasses the runtime `offline` knob by design — it's an explicit operator action, distinct from passive loading during `report`.
- Air-gapped operators: set `fx_offline: true`, mirror Frankfurter at an internal URL, and point `fx_api_url` at the mirror. `refresh-fx` works against any endpoint that returns the Frankfurter response shape.

## [0.7.0] — 2026-06-19

Classifier quality + ergonomics release. Three independent behaviour changes informed by the v0.6.3 70-minute live test. Minor version bump (vs. patch) because classifier output changes meaningfully for the same input — the same syslog stream produces different reports on v0.7.0 than on v0.6.x. No schema change. No public CLI surface change. 154 tests pass (+9 new).

### Added — `ClassifierConfig.confidence_floor: float = 0.6` (B1)
Validated classifier results with `confidence < floor` are downgraded to the `unknown` tier/grade triple. Motivation: the v0.6.3 live test captured the model returning `0.881` confidence for `kernel-network` on an Ollama internal log line — confidently wrong on a pattern it had no few-shot example for. The floor lets operators choose how much hallucinated classification is acceptable.

The original model confidence is preserved on the downgraded `Classification` so `average_confidence` in the report still reflects what the model said. Operators tuning the floor can see the gap between model confidence and the categorical override.

`prompts.FEW_SHOT_EXAMPLES` gains an explicit `unknown` anchor — a synthetic Ollama `llama_model_loader` line classified as `unknown / unknown / unknown / 0.3` — so small models have a learned escape hatch instead of defaulting to "closest-looking known label at high confidence."

Default `0.0` on the `Classifier` constructor preserves v0.6.x behaviour for direct callers (tests, library users); the CLI wires the operator-visible default of `0.6` from `ClassifierConfig`.

### Added — `ClassifierConfig.max_body_chars: int = 1024` (B2)
Event bodies longer than this are truncated to `max_body_chars` characters before being placed in the prompt. Truncated content is marked with `…[truncated]` so the model knows it's seeing a partial event and operators capturing prompts can grep for it.

Original `event.raw` is preserved unchanged in the accumulator; truncation applies only to the prompt input. Bytes accounting and the SQLite record are unaffected.

Motivation: the live test's loop-traffic lines (GGUF metadata dumps, 200–500 chars each) drove p50 ~25 % higher than the v0.6.1 smoketest baseline despite identical model + hardware. Truncating at 1024 chars caps the worst case for any future high-volume noisy program.

### Added — `ClassifierConfig.preflight: bool = True` (B3)
When `true`, `harbinger run` performs one synthetic classification immediately after constructing the `Classifier`, before the listener opens. The first real event then sees warm-model latency (~3-5s on a small CPU VM) instead of cold-start latency (8-25s).

`Classifier.preflight()` is a new public method — returns elapsed seconds on success, `None` on failure (logged at WARNING, never raised). Preflight failure does not block startup — the pipeline starts anyway and absorbs the warm-up cost on the first real event, matching v0.6.x behaviour.

The synthetic event is `<14>Oct 11 22:14:15 preflight harbinger-preflight: warmup` — distinctive enough that no real syslog line would collide on its cache key.

### Changed
- `config/harbinger.example.yaml` — documents the three new `classifier:` knobs and the v0.6.4 `listener.drop_programnames` knob with worked examples.
- `harbinger/cli.py` — `_run_pipeline()` wires the new config fields and emits a `Classifier preflight: warming model...` line to stderr before the call so operators know why startup paused. `_replay_file()` wires the new fields too.

### Why this is minor (v0.7.0) not patch
v0.6.x callers see identical behaviour from the `Classifier` constructor with no new arguments. But operators upgrading the deployed `harbinger run` will see:
- Some events that previously had `signal_grade=high` now have `signal_grade=unknown` (the confidence-floor downgrade).
- The `unknown` row in the report grows in proportion to how many low-confidence guesses there were.
- Reports rendered on the same data on v0.6.x vs v0.7.0 will differ in the `unknown` bucket.

That's a meaningful behaviour change. Minor bump is right.

### Notes
- No schema change — `profile-v0.3.json` already includes `"unknown"` in both the `signal_grade` and `tier_recommendation` enums (it was added pre-v0.1 for the failure-path `Classification.unknown()` return). v0.7.0 just exercises that existing enum value as a real (non-failure) outcome.
- No new runtime dependency.
- The classifier constructor gained three keyword arguments, all with backwards-compatible defaults.

## [0.6.4] — 2026-06-19

Quality-of-life patch — three independent operator-side improvements bundled. 145 tests pass (+7 new).

### Added
- `.gitleaks.toml` — allowlist `http://localhost:11434` (the Ollama API endpoint). gitleaks' generic-api-key rule had flagged this as a probable secret on nine consecutive security reviews; it is in fact the documented default endpoint for a locally-installed model server. Allowlisting kills the recurring false positive without weakening real secret detection.
- `ListenerConfig.drop_programnames: list[str]` (default `[]`) — defensive in-process filter. Events whose parsed `app_name` (rsyslog `$programname` equivalent) appears in the list are silently dropped at the listener before reaching the parser queue. Belt-and-braces fallback against the Harbinger -> Ollama feedback loop for operators who run Harbinger without `setup-syslog-server.sh`. Default empty preserves the v0.6.3 contract.
- `tests/test_listener.py` — three new tests: fast-path filter, multiline-path filter, empty-default passthrough.
- `tests/test_parser.py` — four new tests covering the RFC 3164 TAG/PID extraction below.

### Changed
- `harbinger/parser.py` — RFC 3164 events now populate `app_name` and `proc_id` via a new `_RFC3164_TAG_RE` regex. Previously these were always `None` for 3164 traffic, which (a) broke the listener-level filter for the dominant real-world syslog format and (b) made the classifier cache coalesce all programs from one host into a single bucket. The `message` field is unchanged — it still contains the full `TAG[PID]: ...` text — so any consumer reading `message` continues to work exactly as in v0.6.3.
- `harbinger/cli.py` — replaced four ad-hoc `logging.basicConfig()` calls with a `_configure_logging()` helper that also caps `httpx` at `WARNING`. Under sustained classification load, httpx emits one INFO line per Ollama HTTP call, which inflates journald volume and (on a syslog-forwarding box) feeds the classifier its own log exhaust. Transport-level errors still surface at WARNING.

### Why
The 70-minute real-traffic live test in v0.6.3 documented the Harbinger -> Ollama -> rsyslog -> Harbinger feedback loop and established the rsyslog-level filter as the primary defense. v0.6.4 adds the defense-in-depth layer (listener filter) and fixes the parser gap that would have prevented it from working on the dominant real-world syslog format. The gitleaks and httpx changes are unrelated quality wins shipped opportunistically in the same patch.

### Notes
- No schema change. No public CLI surface change. No new dependencies.
- Multiline-join mode: a continuation line whose first line was filtered may be mis-attributed to whatever other pending event shares the same source IP. This is inherent to RFC 3164 multiline semantics (continuation lines carry no programname) and matches existing behaviour for unfiltered interleaved senders. Documented in `ListenerConfig.drop_programnames` docstring.

## [0.6.3] — 2026-06-19

Operator-tooling patch — no application code changes. Adds a configurable loop-break filter to `setup-syslog-server.sh` after a 70-minute real-traffic test on the operator's VM revealed that ~95 % of captured events were the Harbinger -> Ollama -> rsyslog -> Harbinger feedback amplification loop.

### Added
- `setup-syslog-server.sh` — new `LOOP_BREAK_FILTER` knob (defaults to `"yes"`) and `LOOP_BREAK_PROGRAMS` array (defaults to `("ollama" "harbinger")`). When enabled, the rsyslog fan-out rule is wrapped in a `programname` filter so excluded programs still log to `/var/log/syslog` but are not forwarded to Harbinger.
- The generated `/etc/rsyslog.d/00-collector.conf` now self-documents the filter status in its header comment, and the script's `==> Done.` summary tells the operator which programs are excluded and how to disable.

### Why
A 70-min unfiltered live capture on a single-host VM running both Harbinger and Ollama collected 1215 events. Breakdown: 898 events (`ollama[GIN] POST /api/chat` → classified as `web-access`), 156 (`llama_model_loader: loaded meta data` → `kernel-network`), 101 (`llama_model_loader: Dumping metadata` → `audit`) — total 1155 loop events. Only 60 events were real OS traffic (sudo, systemd, cron) or remote senders (2 UDM Pro CEF events). The classifier handled the deluge without dropping anything (0 drops, p50 ~4.3 s, p95 ~4.5 s) but the report becomes uninformative — operators want to see real log volume, not their own classifier's exhaust.

### Notes
- The filter defaults ON because the failure mode (silent runaway amplification) is much worse than the alternative (operator wants Ollama-log classification and has to flip one knob). Operators tuning the classifier prompt against Ollama-style output should set `LOOP_BREAK_FILTER="no"`.
- Pipeline stability under sustained 1215-event load over 70 min with zero drops is the strongest robustness signal we've shipped. Tracking as informal evidence for v1.0 readiness.
- No application code touched — `harbinger/` package, tests, schema all unchanged. 138/138 tests pass.

## [0.6.2] — 2026-06-19

Install ergonomics patch — no application code changes. Docs + scripts only.

Each of these is independently useful; together they cut the fresh-VM install from ~8 manual steps down to 4 commands.

### Added
- `scripts/install.sh` — one-shot installer. Checks Python ≥3.11, creates `.venv`, installs Harbinger + dev deps, copies the example config into place if missing, prints next-step commands. Idempotent — re-running is a no-op.
- `./harbingerctl` — repo-root launcher that invokes the venv-installed CLI without requiring `source .venv/bin/activate`. Resolves the "command not found in new shell" friction that bit during the v0.6.0 live test.
- `scripts/harbinger.service` — systemd unit template for production-style deployments. Runs as a dedicated `harbinger` user, hardened with `NoNewPrivileges`, `ProtectSystem=strict`, `ProtectHome`, `PrivateTmp`, `MemoryDenyWriteExecute`. Recipe in the file header.
- `.github/workflows/release.yml` — automatic GitHub Release on every `v*` tag push. GitHub attaches source tarball + zip automatically, so operators can install via `wget` + `tar`.
- `docs/live-test.md` updated with the two-path install (release tarball vs `git clone`) and a new "Run under systemd" section.

### Why
The v0.6.0 live test surfaced ~5 papercuts on the operator side: `git clone` failing on the private repo, unzipped-directory-wrapping confusion, manual `pip install`, manual config copy, and `harbinger: command not found` after every new shell. v0.6.2 removes each of those.

## [0.6.1] — 2026-06-19

Pricing matcher fix + performance patch. The Retail Prices API integration in v0.5/v0.6 was silently falling back to bundled rates because of a wrong product-name constant; v0.6.1 fixes that, refreshes the bundled rates to today's verified values, and ships several operator-side performance improvements.

### Fixed
- `harbinger.pricing.PRODUCT_NAME` corrected from `"Microsoft Sentinel"` to `"Sentinel"` (the actual `productName` returned by the Retail Prices API). v0.6.0 silently fell back to bundled rates because every API item was rejected on the productName check before the SKU-substring hints ran. Test mocks updated to match.

### Changed
- Bundled fallback rates refreshed to match today's verified UK South values:
  - `analytics`: $4.30 → **$5.38** (+25 %)
  - `basic`: $0.65 → **$1.13** (+74 %)
  - `auxiliary`: $0.13 → **$0.0625** (−52 %)
  - `_FALLBACK_AS_OF`: 2026-05-06 → **2026-06-19**
- Default `classifier.timeout_seconds`: `10.0` → `30.0`. Cold-start on small CPU-only VMs can take 8-25 s; the long timeout only matters at warmup. Subsequent calls usually finish in 1-5 s.
- `FEW_SHOT_EXAMPLES` trimmed from 7 → 4 (kept ssh-auth, cron, firewall-deny, package-mgmt — the most distinct anchors). ~40 % fewer prompt tokens per classifier call.
- Classifier passes `options: {temperature: 0.0, num_ctx: 1024, num_predict: 200, num_thread: -1}` to Ollama — caps context and output, lets Ollama auto-thread.
- `harbinger smoketest` now rotates through a small pool of realistic hostnames (`web01`, `db01`, `fw01`, `mailrelay`, `build01`) instead of generating one unique `host{seq}` per event. Per-event sequence and IP variation is retained so the classifier cache still gets exercised on the miss path. Profile reports become human-readable.

## [0.6.0] — 2026-05-06

Multi-region + multi-currency. `pricing.region` becomes operator-configurable (with per-region cache files) and operator-supplied currency conversion factors apply at render time. No public schema changes — `pricing.region` and `pricing.currency` already existed in v0.3 schema as operator-set fields and just take new values now.

### Added
- `PricingConfig.region` (default `"uksouth"`) — passed as the `armRegionName` filter to the Azure Retail Prices API.
- `PricingConfig.currency` (default `"USD"`) and `PricingConfig.currency_conversions` (default `{"USD": 1.0}`) — multiplier applied to USD costs at render time so reports can render in GBP, EUR, etc. The Retail Prices API itself remains USD-denominated; the conversion is operator-owned.
- New module functions in `harbinger.pricing`:
  - `monthly_cost(byte_count, period_seconds, tier)` — converted-currency variant of the existing `monthly_cost_usd`.
  - `conversion_factor()` — current USD→configured-currency multiplier.
- 11 new tests in `tests/test_pricing_v06.py` covering per-region cache paths, region-change invalidation, currency conversion math, and end-to-end reporter integration.

### Changed
- `cache_path` from `PricingConfig` is now augmented at runtime with the configured region: `data/pricing-cache.json` becomes `data/pricing-cache.uksouth.json`. Multiple regions get parallel caches that don't fight over the same file.
- `harbinger refresh-pricing` displays both the USD rate and the converted rate when a non-USD currency is configured.

### Migration note
- v0.5 deployments with `data/pricing-cache.json` will see the cache miss on first v0.6 report (the path changed). Run `harbinger refresh-pricing` once after upgrading to populate `data/pricing-cache.{region}.json`. The bundled fallback covers the gap.

## [0.5.0] — 2026-05-06

Live Azure Retail Prices API. Pricing rates now fetched from Microsoft's public price API on first use, cached locally, refreshed after a configurable TTL. Bundled fallback rates remain so reports never fail on pricing.

### Added
- `harbinger.pricing` is now a lazy-loading module: cache → live API → bundled fallback. The `as_of` field in `profile.json` reflects the actual fetch date rather than a hardcoded one.
- New `PricingConfig` (`cache_path`, `ttl_seconds`, `offline`) wired into the YAML config under a `pricing:` block.
- `harbinger refresh-pricing` CLI command — forces a fresh API fetch and writes the cache. Operators run this when the published Microsoft pricing changes (or on demand).
- `HARBINGER_PRICING_OFFLINE=1` env var skips the API entirely (equivalent to `pricing.offline=true` in config).
- `tests/conftest.py` autouse fixture forces offline mode and a per-test cache directory — CI cannot accidentally hit the real Azure Retail Prices API.
- 13 new tests in `tests/test_pricing_live.py` covering the full cache → API → fallback decision tree, including corrupt caches, stale caches, missing tiers in the API response, and the idempotence/`force_refresh` semantics.

### Changed
- `harbinger.pricing` module-level constants (`AS_OF`, `ANALYTICS_USD_PER_GB`, `BASIC_USD_PER_GB`, `AUXILIARY_USD_PER_GB`) are now mutable state populated by `load_rates()` rather than hardcoded values. The reporter's interface to pricing is unchanged.
- `scripts/refresh-pricing.py` retains its standalone form for operators who prefer a script over the CLI command. Both write to the same cache.

## [0.4.1] — 2026-05-06

Live-test enablers. Two new CLI commands and a VM playbook so the eventual real-Ollama validation has a deterministic path. No schema changes; no new dependencies.

### Added
- `harbinger replay <file>` — feed a syslog capture file (one event per line) through the full pipeline without binding a network listener. Useful for offline testing, reproducible benchmarks, and re-running the same data after code changes.
- `harbinger smoketest [--target host:port] [--count N] [--delay-ms M]` — generate synthetic syslog traffic covering the seven categories in the few-shot prompt set (ssh-auth, cron, sudo, kernel-network, firewall-deny, package-mgmt, ssh-accepted) so the resulting profile report has variety. Validates the install end-to-end without needing real syslog traffic.
- [`docs/live-test.md`](docs/live-test.md) — concrete VM playbook: minimum spec, Ollama install, Harbinger install, install validation, real-traffic wiring, hour-long capture criteria, offline replay workflow, tear-down. Designed to take 30 minutes start-to-report on a fresh Ubuntu VM.
- 8 new tests in `tests/test_replay_smoketest.py` covering replay's blank-line handling, file accumulator integration, smoketest template parseability, smoketest CLI sending datagrams, and CLI argument validation.

## [0.4.0] — 2026-05-06

Anomaly visibility + multiline cap. Closes the last open security-review carry-over (SEC-OBS-2). Surfaces v0.3's internal parser flags as public schema fields. Schema bumped to `profile-v0.3.json`.

### Added
- Top-level `anomalies` field in `profile.json` — aggregate counts of parser flags across all sources in the period.
- Per-source `flags` field in `SourceReport` — flag counts attributed to events in each `(source, log_type)` row.
- `ListenerConfig.max_pending_multiline_sources` (default `1000`). Caps the multiline-join pending dict; oldest entries are LRU-evicted when the cap is exceeded. Eviction logs at WARNING and yields the evicted event.
- `events_window.flags_histogram` SQLite column. Internal — accumulator schema is documented as not part of the public stability surface.
- Markdown report renders a "⚠ Parser anomalies" section when any flags are present.
- 8 new tests across `tests/test_anomaly_aggregation.py` and `tests/test_multiline_cap.py`.

### Changed
- JSON Schema `$id` bumped from `profile-v0.2.json` to `profile-v0.3.json`. All v0.2 fields retained with identical types and constraints.
- Stability promise resets at v0.4.x.

### Migration note
- v0.4.0 adds the `flags_histogram` column to the SQLite schema via `CREATE TABLE IF NOT EXISTS` — no automatic ALTER. **Operators upgrading from v0.3.0 with an on-disk database must delete `data/harbinger.sqlite` before starting `harbinger run`.** The DB is `.gitignore`d and the upstream pipeline keeps re-populating it from live syslog.

## [0.3.0] — 2026-05-06

Parser depth release. Typed RFC 5424 structured-data, parser-side anomaly flags, opt-in multiline event joining. No public schema changes — `profile.json` shape unchanged from v0.2.

### Added
- `SyslogEvent.flags: list[str]` — parser-side anomaly markers populated during `parse()`. Possible values: `missing_priority`, `unknown_format`, `future_timestamp`, `oversized_message`, `malformed_structured_data`. Surfaced on the event for downstream filtering; not yet aggregated in the profile report.
- `ListenerConfig.multiline_join_window_seconds` (default `0.0`, disabled). When set, lines beginning with whitespace (RFC 3164 §4.1.3 continuation convention) are joined into the previous event from the same source. Useful for stack traces and other multi-line log messages.
- `_split_sd_and_msg()` and `_split_sd_blocks()` — escape-aware parsers for RFC 5424 STRUCTURED-DATA per §6.3.3 (handles `\\`, `\]`, `\"` inside PARAM-VALUE).
- 17 new tests covering typed SD parsing, anomaly flags (including the carve-out that prevents `future_timestamp` firing on RFC 3164's guessed-year timestamps), and multiline joining.

### Changed
- `SyslogEvent.structured_data` changes type from `str | None` to `dict[str, dict[str, str]] | None` mapping SD-ID to a parameter dict. **Internal-only breaking change** — `harbinger.parser` is documented as not part of the public stability surface in [`docs/schema.md`](docs/schema.md). `profile.json` consumers are unaffected.
- The RFC 5424 regex no longer captures the SD section directly. Instead the regex captures up to MSGID and a hand-rolled scanner walks the remaining bytes respecting quote and backslash escapes — fixes the long-standing `\]` truncation bug in pre-v0.3 SD parsing.

## [0.2.0] — 2026-05-06

Monetary cost projection. Adds USD spend estimates per tier on top of v0.1's GB/day meterage. Schema $id bumped to `profile-v0.2.json` — additive only; v0.1 fields preserved unchanged.

### Added
- `harbinger.pricing` — illustrative Microsoft Sentinel rates (USD per decimal-GB) for the **UK South** region, with a "valid as of" date in the module docstring. Pure constants + arithmetic, no I/O.
- `SourceReport.estimated_monthly_cost` — projected monthly USD on each Sentinel tier (`by_tier`) plus the cost on the row's recommended tier (`for_recommended_tier`). Unknown tier recommendations fall back to the Analytics rate (conservative).
- Top-level `pricing` block — `currency` / `as_of` / `region` metadata so consumers can audit which rates were used.
- Top-level `tier_savings_usd_per_month` — headline number: estimated monthly USD saved by adopting recommendations vs an Analytics-everywhere baseline.
- Markdown report shows a "💰 Estimated savings" callout when `tier_savings_usd_per_month > 0`, plus per-row recommended-tier and Analytics-baseline costs.
- `scripts/refresh-pricing.py` — pulls live Sentinel rates from the Azure Retail Prices API (HTTPS, no auth) and regenerates `harbinger/pricing.py`. Validates region name format and rate types before writing.
- 13 new tests in `tests/test_pricing.py`.

### Changed
- JSON Schema `$id` bumped from `profile-v0.1.json` to `profile-v0.2.json`. All v0.1 fields retained with identical types and constraints.
- Stability promise resets at minor versions (`v0.3.x`, `v1.0.x`) rather than only major versions — documented in `docs/schema.md`.

## [0.1.1] — 2026-05-06

Hardening patch. Resolves all four open security-review carry-overs from v0.1.0 (SEC-L-01a TCP cap, SEC-L-01b `LimitOverrunError`, SEC-L-03 cache-key collision, SEC-L-04 per-source rate cap). No surface changes; new optional config knobs only.

### Added
- `harbinger.ratelimit.TokenBucket` — per-source token-bucket rate limiter with lazy refill and idle-bucket pruning. Used by the listener to bound how many events a single source IP can submit before drops kick in.
- `ListenerConfig.max_tcp_connections` (default 256) — cap on simultaneous TCP connections; further attempts are accepted at the kernel level then closed immediately with a logged warning.
- `ListenerConfig.rate_limit_per_source` (default 1000.0 events/sec) and `rate_limit_burst` (default 2000.0) — set the per-source rate budget. Setting either to 0 disables the limiter entirely.
- `PipelineMetrics.drops_rate_limit` — exposed in the heartbeat so operators can spot a misbehaving sender.
- 15 new tests (`tests/test_ratelimit.py`, `tests/test_hardening.py`) covering connection cap, oversize-line skip, per-source rate cap, and the cache-key behavioural change.

### Changed
- `Classifier._cache_key` now hashes the FULL message body with `blake2b(digest_size=16)` instead of `message[:80]`. Distinct events that share a common prefix (e.g. SSH failures from different IPs) no longer collapse to one cache entry. True repeats still hit cache.
- TCP listener catches `ValueError` from `StreamReader.readline()` (raised when a line exceeds the 64 KB buffer limit) and continues with the next line rather than killing the connection.

### Fixed
- SEC-L-01 (TCP concurrency cap + `LimitOverrunError` handling).
- SEC-L-03 (classifier cache-key collision risk).
- SEC-L-04 (no per-source rate cap).

## [0.1.0] — 2026-05-06

First release. Observe-only profiler: listens to forwarded syslog, classifies events with a local Ollama model, and produces a profile report with Azure meterage and Sentinel tier recommendations.

### Added
- Initial repo scaffold (Apache 2.0, Python 3.11+).
- Syslog listener (`harbinger.listener`) — asyncio-based UDP and TCP intake on a configurable port.
- Syslog parser (`harbinger.parser`) — RFC 3164 and RFC 5424 with PRI / facility / severity decoding.
- YAML configuration loader (`harbinger.config`).
- CLI entry point (`harbinger.cli`) — `run` and `version` commands via Typer.
- Classifier (`harbinger.classifier`) — async Ollama wrapper, strict JSON output validation, in-memory LRU cache. All failure modes (timeout, HTTP error, malformed JSON, schema mismatch) fall through to `Classification.unknown()`.
- Prompt module (`harbinger.prompts`) — system prompt + 7 few-shot examples (ssh-auth, cron, sudo, kernel-network, firewall-deny, package-mgmt). Treats event content as untrusted data to defuse prompt injection.
- Accumulator (`harbinger.accumulator`) — SQLite-backed time-windowed rollup state per `(source, log_type, window_start)`. WAL mode + `synchronous=NORMAL`. Bucketing uses record-time, not the (untrusted) parsed event timestamp. Severity / signal-grade / tier histograms accumulate across events.
- Disk-percentage retention policy on the accumulator: 2% of total disk by default, clamped to a 100 MB floor and 5 GB ceiling. When the cap is exceeded the oldest 10% of windows are evicted and the database is `VACUUM`ed. Check cadence: every 1000 inserts.
- Reporter (`harbinger.reporter`) — aggregates `Accumulator` state into a `ProfileReport` (volume, severity distribution, dominant signal/tier rollups, GB/day projection, top-10 noise sources, average confidence). Renders both JSON and Markdown via Jinja2 templates.
- v0.1 reports include Azure **meterage** (GB/day projected per source/log_type) but not monetary cost. Cost projection deferred to v0.3+.
- CLI command `harbinger report --since <duration> --output-dir <path>` — writes `profile.json` and `profile.md` to a timestamped directory. Accepts `30m`, `2h`, `1d`, `1w` style durations.
- Pipeline (`harbinger.pipeline`) wires listener → N classifier workers → accumulator with bounded queues that drop on overflow rather than back-pressuring the upstream syslog forwarder. Two-phase shutdown on SIGINT/SIGTERM: stop listener, drain queues with timeout, close classifier and accumulator last. Periodic stderr heartbeat surfaces events/sec, drops, and classifier p50/p95 latency.
- Public JSON Schema for `profile.json` shipped at `harbinger/schema/profile.schema.json` and exposed as `harbinger.schema.PROFILE_SCHEMA_PATH`. Schema is part of the v0.1.x stability surface — fields and value enums will not be removed or change meaning across patch releases.
- [`docs/schema.md`](docs/schema.md): canonical reference for the public surface — `profile.json` shape, CLI commands and flags, configuration file keys, and an explicit list of internals (SQLite schema, dataclasses, prompt content, Markdown layout) that may change without notice.
- Schema-validation tests (`tests/test_schema.py`) — every renderer output and the JSON Schema must agree, including empty reports and reports populated only with unknown classifications. Drift in either direction fails the suite.
- End-to-end integration test (`tests/test_integration.py`) — drives every line in `tests/fixtures/sample_syslog.txt` through the full pipeline against a deterministic stub classifier and asserts the resulting `profile.json` validates against the public schema and surfaces expected log_types and noise sources.
- Opt-in real-Ollama integration test (`tests/integration/test_real_ollama.py`) — gated on `HARBINGER_REAL_OLLAMA=1`, exercises the actual classifier path against a running Ollama instance.
- [`docs/quickstart.md`](docs/quickstart.md) expanded with rsyslog, syslog-ng, and journald-via-rsyslog forwarding examples plus a production-deployment checklist.
- [`docs/benchmark.md`](docs/benchmark.md) — guidance on tuning `--workers`, choosing a model, watching the heartbeat for drops, and a repeatable benchmark recipe.
- Runtime warning when `classifier.endpoint` is plaintext HTTP and non-loopback (resolves SEC-M-03 from the v0.1.0 review).

### Changed
- `harbinger run` now drives the full observe-mode pipeline rather than just printing parsed events. Heartbeat metrics are emitted to stderr by default; `--echo-events` re-enables the original per-event JSON-on-stdout behaviour for debugging. New flags: `--echo-events`, `--heartbeat`, `--workers`.

- Dependencies: dropped the optional `ollama` SDK; added `httpx>=0.27` to core deps for the classifier's async HTTP path.
