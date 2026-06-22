# Harbinger — Benchmarking & Tuning Notes

Practical guidance for sizing the pipeline against real traffic. Harbinger is observe-only by design, so the only failure mode that matters is *dropping events*: the heartbeat will tell you when that's happening.

## What to watch in the heartbeat

`harbinger run` emits a stderr line every 30 seconds (configurable with `--heartbeat`). Example:

```
2026-05-06 12:00:00 INFO harbinger.pipeline: pipeline {'events_received': 12340,
 'events_classified': 12340, 'events_recorded': 12340,
 'drops_classifier_q': 0, 'drops_accumulator_q': 0,
 'classifier_p50_ms': 410.2, 'classifier_p95_ms': 720.5,
 'parsed_q_depth': 0, 'classified_q_depth': 0}
```

Key fields:

| Field | Meaning | What to do if it climbs |
|---|---|---|
| `drops_classifier_q` | Listener pushed events faster than classifier workers could pull them. | Increase `--workers`, or use a smaller/faster model. |
| `drops_accumulator_q` | Classifier produced classifications faster than the SQLite writer could record them. | Rare in practice; SQLite handles tens of thousands of writes/sec. Investigate disk I/O. |
| `classifier_p95_ms` | 95th-percentile classifier round-trip time. | If > a couple of seconds, model is the bottleneck. |
| `parsed_q_depth` | Backlog waiting to be classified. | Should oscillate near 0. Steady growth = classifier too slow. |

## Tuning `--workers`

The right worker count is roughly:

```
required_workers ≈ events_per_second × p95_seconds
```

Examples:

| Sustained syslog rate | phi4-mini p95 ≈ 0.5 s | llama3.2:3b p95 ≈ 1.5 s |
|---:|---:|---:|
| 10 events/s | 1 worker | 1 worker (some headroom) |
| 50 events/s | 2 workers (default) | 4–5 workers |
| 200 events/s | 4–5 workers | reduce traffic or swap model |
| 1000+ events/s | not single-host territory — either shard across multiple Harbinger instances or accept best-effort under sustained spikes (drops are visible in the heartbeat) |

The cache helps a lot for repetitive traffic (the same auth-failure line repeated 1000 times only hits the model once). High `cache_size` in the config helps; default 4096 entries is generous.

## Choosing a model

Phi-4-mini (default) is the right starting point on CPU-only hosts:

| Model | Size | CPU latency p95 | Notes |
|---|---:|---:|---|
| `phi4-mini` | ~2.5 GB | ~0.4 s | Default; best size/latency trade-off for CPU-only hosts. |
| `qwen2.5:1.5b` | ~1 GB | ~0.3 s | Smallest viable; fastest cold-start. Good when RAM is tight. |
| `qwen2.5:3b` | ~2 GB | ~1.0 s | Worth trying on noisy systems where signal is hard to pull out of mixed traffic. |
| `llama3.2:3b` | ~2 GB | ~1.5 s | Slightly larger; sometimes nicer JSON conformance. |
| `gemma2:2b` | ~1.5 GB | ~0.7 s | Lighter; less consistent on JSON output. |

Hardware: numbers above assume 8 vCPU on commodity hardware. With a GPU, every model collapses into the sub-100 ms range and worker count stops mattering.

To swap models without restarting Harbinger logic, change `classifier.model` in `config/harbinger.yaml` and restart `harbinger run`.

## Repeatable benchmark recipe

1. Start Harbinger pointed at an in-memory accumulator:

   ```yaml
   # bench.yaml
   listener:
     bind: "127.0.0.1"
     port: 1514
   accumulator:
     database: ":memory:"
   ```

2. Drive load from a second shell:

   ```bash
   for i in $(seq 1 10000); do
     printf '<34>Oct 11 22:14:15 host01 sshd[%d]: Failed password\n' "$i" |
       nc -u -w0 127.0.0.1 1514
   done
   ```

3. After ~30 s, watch the heartbeat for steady-state numbers.

4. `Ctrl-C` Harbinger; the final-state line on stderr summarises totals.

5. Re-run with different `--workers` and model values to compare.

## When you're dropping events

- Increase `--workers` first. Cheap, often sufficient.
- If `drops_classifier_q` is non-zero with workers ≥ 8, the model is the bottleneck. Switch to a smaller/faster model OR move to a host with a GPU.
- Bump `classifier.cache_size` (default 4096) so more repeat events cache-hit and skip Ollama. Real syslog traffic tends to be highly repetitive (the same auth-failure line, the same cron tick) and the cache routinely hits 90 %+ once warm — a generously-sized cache is the cheapest way to recover steady-state throughput.
- If `drops_*_q` is still non-zero with all the above tuned, observation is best-effort under sustained load — that's the trade-off for being non-blocking on the upstream syslog forwarder. The pipeline never back-pressures the upstream; it drops at the queue and the heartbeat records it.
