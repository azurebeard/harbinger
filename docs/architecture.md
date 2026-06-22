# Harbinger — Architecture (v0.1)

## Position in the pipeline

Harbinger sits **alongside** the existing log path to Microsoft Sentinel, not in series with it. The observe-mode design is non-negotiable for v0.1: nothing Harbinger does can affect what Sentinel ingests.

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

| Module | Status (v0.1) | Responsibility |
|--------|---------------|----------------|
| `harbinger.listener` | ✅ functional | UDP/TCP intake on configurable host:port. Bounded queue. Never back-pressures the upstream. |
| `harbinger.parser` | ✅ functional | RFC 3164 + RFC 5424 → `SyslogEvent` dataclass. Best-effort, never raises. |
| `harbinger.classifier` | ⏳ stub | Ollama HTTP wrapper. Labels each event with `log_type`, `signal_grade`, `tier_recommendation`, `confidence`. |
| `harbinger.accumulator` | ⏳ stub | Time-windowed rollups in SQLite per `(source, log_type)`. |
| `harbinger.reporter` | ⏳ stub | Render JSON / Markdown / HTML report from accumulator state via Jinja2. |
| `harbinger.config` | ✅ functional | YAML loader. Schema is narrow today; widened as modules land. |
| `harbinger.cli` | ✅ functional | Typer entry point — `run` + `version`. |

## Classification dimensions

The classifier outputs four labels per event:

| Label | Values | Notes |
|-------|--------|-------|
| `log_type` | free-form, e.g. `ssh-auth`, `kernel`, `web-access`, `firewall-deny`, `apt-package` | Bucketed for accumulator rollup. |
| `signal_grade` | `high` / `medium` / `low` / `noise` | Drives noise-suppression recommendations. |
| `tier_recommendation` | `analytics` / `basic` / `auxiliary` | Maps to Sentinel's three log tiers. |
| `confidence` | `0.0` – `1.0` | Used to mark uncertain classifications for human review. |

## Inference

- **Default:** local Ollama (`http://localhost:11434`), Phi-4-mini or Llama 3.2 3B.
- **CPU-only viable** — no GPU requirement for v0.1.
- **Optional cloud path (productised):** anonymised samples (PII / hostnames / IPs stripped) sent to a hosted endpoint. Opt-in only, with explicit anonymisation policy.

## Safety properties

- Listener uses a bounded queue (`maxsize=10_000`); overflow drops events with a warning rather than blocking.
- Parser never raises — malformed input falls through to `rfc="unknown"` with the original line preserved in `message`.
- Classifier failures must never cause event loss — failed classifications are recorded as `signal_grade="unknown"` and counted in the report.
- v0.1 has no path that can suppress, drop, or modify events flowing to Sentinel. That capability is gated behind v0.2 + explicit configuration + security review review.

## Data persistence

| Store | Path (default) | Purpose |
|-------|----------------|---------|
| SQLite | `data/harbinger.sqlite` | Accumulator state (per-window rollups). Local-only, never transmitted. |
| Reports | `./reports/<timestamp>/` | Generated profile reports. |

`data/` is `.gitignore`d; reports are not.
