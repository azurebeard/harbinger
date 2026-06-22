# Harbinger — Quickstart

Get a Harbinger listener running in under five minutes, classify some real syslog traffic, and produce a profile report.

## 1. Install (development checkout)

```bash
git clone https://github.com/azurebeard/harbinger.git
cd harbinger
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
```

## 2. Pull a local Ollama model

```bash
ollama pull phi4-mini
```

If you don't have Ollama:

```bash
curl -fsSL https://ollama.com/install.sh | sh
ollama serve   # in its own shell
```

## 3. Run the pipeline

```bash
cp config/harbinger.example.yaml config/harbinger.yaml
harbinger run --config config/harbinger.yaml
```

You should see `UDP syslog listener bound to 127.0.0.1:1514` on stderr followed by periodic heartbeat lines once events arrive.

## 4. Send a test event

From another shell:

```bash
logger -n 127.0.0.1 -P 1514 -d -t harbinger-test "Failed password for root from 198.51.100.3"
```

(`-d` forces UDP, `-t` sets the tag, `-P` overrides the port.)

To see the parsed events on stdout while running, restart with `--echo-events`:

```bash
harbinger run --config config/harbinger.yaml --echo-events
```

## 5. Wire up your syslog daemon to fan out

Pick the section that matches what you have running.

### 5a. rsyslog

`/etc/rsyslog.d/60-harbinger.conf`:

```rsyslog
# Continue forwarding to your existing destinations (e.g. Sentinel forwarder),
# AND mirror everything to Harbinger on 127.0.0.1:1514.
*.* @127.0.0.1:1514
```

`*.*` matches all facilities/severities. `@` is UDP, `@@` is TCP. Reload:

```bash
sudo systemctl reload rsyslog
```

`omfwd` does not consume the message — existing destinations continue to receive their copies.

### 5b. syslog-ng

`/etc/syslog-ng/conf.d/60-harbinger.conf`:

```conf
destination d_harbinger {
    network("127.0.0.1" port(1514) transport("udp"));
};

log {
    source(s_src);     # or whatever your existing source is named
    destination(d_harbinger);
    flags(flow-control);
};
```

Reload:

```bash
sudo systemctl reload syslog-ng
```

### 5c. systemd-journald only (no rsyslog or syslog-ng)

If you're on a minimal box that only has journald, install rsyslog as a forwarding bridge:

```bash
sudo apt install rsyslog
```

journald automatically forwards to `/dev/log` and rsyslog reads it. Then add the rsyslog snippet from §5a.

If you don't want to install rsyslog, you can stream the journal through `nc`:

```bash
journalctl -f -o short-iso |
  while IFS= read -r line; do
    printf '<14>%s\n' "$line" | nc -u -w0 127.0.0.1 1514
  done
```

That's a coarse hack — it doesn't preserve facility/severity. Prefer the rsyslog bridge for any real workload.

## 6. Render a profile report

After the pipeline has been running for a while, render a report covering the recent traffic:

```bash
harbinger report --since 30m --output-dir ./reports
```

You should see something like:

```
Wrote profile report (1234 events across 8 source/log_type pairs):
  JSON:     ./reports/20260506T120000Z/profile.json
  Markdown: ./reports/20260506T120000Z/profile.md
```

Open the Markdown for a human-readable view; consume the JSON from external tooling. The JSON shape is documented and stable — see [`docs/schema.md`](schema.md).

## 7. Run the tests

```bash
pytest -q
```

To exercise the real classifier path against a running Ollama instance:

```bash
HARBINGER_REAL_OLLAMA=1 pytest tests/integration/ -q
```

## 8. Production-ish deployment

1. Bind the listener to `127.0.0.1` (the default). Only widen to `0.0.0.0` if you genuinely need to receive from other hosts, and pair that with firewall rules limiting who can reach the port.
2. Run Harbinger as a non-root user under systemd. Avoid binding port 514 unless you need legacy compatibility.
3. Tune `--workers` based on observed classifier latency — see [`docs/benchmark.md`](benchmark.md) for guidance.
