# Harbinger — Architecture

## Position in the pipeline

Harbinger sits **alongside** the existing log path to Microsoft Sentinel, not in series with it. The observe-only design is permanent: nothing Harbinger does can affect what Sentinel ingests.

```
[Linux Syslog Sources]
        │
        ▼
[rsyslog / syslog-ng relay] ─────────► [Microsoft Sentinel]   (untouched)
        │
        │ (mirror / tee)
        ▼
┌──────────────────────────────────┐
│           HARBINGER              │
│                                  │
│  Listener  →  Parser  →  Queue   │
│      ▼                           │
│  Classifier (Ollama, local)      │
│      ▼                           │
│  Accumulator (SQLite, windowed)  │
│      ▼                           │
│  Reporter (JSON / Markdown / HTML)│
└──────────────────────────────────┘
        │
        ▼
[Profile Report — signal vs noise + tier recommendations]
```

The relay is configured to **fan out** events: one copy to Sentinel as today, one copy to Harbinger's listening port. rsyslog `omfwd` and syslog-ng `destination { network(...) }` both support multiple destinations natively.

## Module map

| Module | Responsibility |
|--------|----------------|
| `harbinger.listener` | UDP/TCP intake on configurable host:port. Bounded queue. Never back-pressures the upstream. Per-source rate limiting, TCP connection cap, optional multiline join, configurable programname filter. |
| `harbinger.parser` | RFC 3164 + RFC 5424 → `SyslogEvent` dataclass. JSON-over-syslog detection for Windows events. Best-effort, never raises. |
| `harbinger.classifier` | Ollama HTTP wrapper. Labels each event with `log_type`, `signal_grade`, `tier_recommendation`, `confidence`. Confidence floor, body truncation, preflight warmup, content-hash LRU cache. |
| `harbinger.accumulator` | Time-windowed rollups in SQLite per `(source, log_type)`. WAL mode, disk-bounded retention, idempotent migrations. |
| `harbinger.reporter` | Render JSON / Markdown / HTML report from accumulator state via Jinja2. Azure Retail Prices integration, multi-region pricing, multi-currency conversion. |
| `harbinger.windows` | NXLog / Winlogbeat / ECS Windows event extraction from JSON-over-syslog. |
| `harbinger.evtx_replay` | Offline `.evtx` file ingest (optional `evtx` extra). |
| `harbinger.config` | YAML loader. |
| `harbinger.cli` | Typer entry point. |

## Classification dimensions

The classifier outputs four labels per event:

| Label | Values | Notes |
|-------|--------|-------|
| `log_type` | free-form, e.g. `ssh-auth`, `kernel`, `web-access`, `firewall-deny`, `apt-package`, `windows-security-logon` | Bucketed for accumulator rollup. |
| `signal_grade` | `high` / `medium` / `low` / `noise` | Drives noise-suppression recommendations. |
| `tier_recommendation` | `analytics` / `basic` / `auxiliary` | Maps to Sentinel's three log tiers. |
| `confidence` | `0.0` – `1.0` | Confidence below the configurable floor downgrades to `unknown`. |

## Inference

- **Default:** local Ollama (`http://localhost:11434`), `phi4-mini` recommended.
- **CPU-only viable** — no GPU requirement for any supported model.
- **Air-gapped supported** — the only outbound network calls are to the Azure Retail Prices API and the Frankfurter FX API for cost projections, both of which can be disabled with `pricing.offline: true` and `pricing.fx_offline: true`.

## Safety properties

- Listener uses a bounded queue (`maxsize=10_000`); overflow drops events with a warning rather than blocking.
- Parser never raises — malformed input falls through to `rfc="unknown"` with the original line preserved in `message`.
- Classifier failures must never cause event loss — failed classifications are recorded as `signal_grade="unknown"` and counted in the report.
- Harbinger has no path that can suppress, drop, or modify events flowing to Sentinel. This is a permanent design property.

## Data persistence

| Store | Path (default) | Purpose |
|-------|----------------|---------|
| SQLite | `data/harbinger.sqlite` | Accumulator state (per-window rollups). Local-only, never transmitted. |
| Reports | `./reports/<timestamp>/` | Generated profile reports. |
| Pricing cache | `data/pricing-cache.<region>.json` | Azure Retail Prices cache, region-suffixed. |
| FX cache | `data/fx-cache.json` | Optional Frankfurter FX rates. |

`data/` is `.gitignore`d; reports are not.
