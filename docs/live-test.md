# Harbinger — Live-test playbook

A focused checklist for validating Harbinger end-to-end against a real Ollama model on a Linux VM. Optimised for "stand up the VM, run through this in 30 minutes, see a profile report on real syslog traffic".

---

## 1. VM minimum

| Resource | Minimum | Notes |
|---|---|---|
| OS | Ubuntu 24.04 LTS | Ubuntu 22.04 also works; debian-family preferred for the rsyslog defaults. |
| vCPU | 4 | phi4-mini wants ≥4 cores for sub-second classifications on CPU. |
| RAM | 8 GB | 4 GB will OOM under load with phi4-mini resident. |
| Disk | 20 GB | ~3 GB for Ollama + model, ~1 GB for Python + venv, rest for SQLite + reports. |
| Network | NAT or public | Localhost-only for Ollama and Harbinger; rsyslog forwards to 127.0.0.1. |

---

## 2. Install Ollama and pull the model

```bash
curl -fsSL https://ollama.com/install.sh | sh
sudo systemctl enable --now ollama
ollama pull phi4-mini
```

Smoke test the model directly:

```bash
ollama run phi4-mini 'Reply with the JSON {"ok": true} and nothing else.'
# Expected: {"ok": true}
```

If the response isn't valid JSON, the model is loaded but unhappy — try `ollama pull phi4-mini` again or fall back to `ollama pull qwen2.5:3b` and update `classifier.model` in the config.

---

## 3. Install Harbinger

Pick one of the two install paths.

### Option A — release tarball

```bash
sudo apt update && sudo apt install -y python3.12-venv wget tar
VERSION=v1.0.0    # check https://github.com/azurebeard/harbinger/releases for the latest tag
wget "https://github.com/azurebeard/harbinger/archive/refs/tags/${VERSION}.tar.gz"
tar xzf "${VERSION}.tar.gz"
cd "harbinger-${VERSION#v}"
./scripts/install.sh
```

The install script creates the venv, installs Harbinger + dev deps, copies the example config, and prints the next-step commands.

### Option B — `git clone`

```bash
sudo apt update && sudo apt install -y python3.12-venv git
git clone https://github.com/azurebeard/harbinger.git
cd harbinger
./scripts/install.sh
```

Either way you can now invoke Harbinger via the wrapper without activating the venv:

```bash
./harbingerctl version
./harbingerctl --help
```

Or activate the venv if you prefer the bare command:

```bash
source .venv/bin/activate
harbinger --help
```

---

## 4. Validate the install before any real traffic

```bash
# Terminal 1 — start the listener
cp config/harbinger.example.yaml config/harbinger.yaml
harbinger run --config config/harbinger.yaml --heartbeat 5

# Terminal 2 — send synthetic load
harbinger smoketest --count 200 --delay-ms 5
```

In Terminal 1 within ~30 seconds you should see heartbeat lines like:

```
2026-05-06 12:00:05 INFO harbinger.pipeline: pipeline {'events_received': 200,
 'events_classified': 200, 'events_recorded': 200, 'drops_classifier_q': 0,
 'drops_accumulator_q': 0, 'drops_rate_limit': 0,
 'classifier_p50_ms': 380.0, 'classifier_p95_ms': 720.0,
 'parsed_q_depth': 0, 'classified_q_depth': 0}
```

**What good looks like:**

- `events_received == events_recorded` — no drops in the steady state.
- `classifier_p95_ms` between 200 and 1500 — the model is alive and roughly the right size for this VM.
- `parsed_q_depth` and `classified_q_depth` near 0 — pipeline is keeping up.

**Render a report:**

```bash
harbinger report --since 5m --output-dir ./reports
cat ./reports/<timestamp>/profile.md
```

The Markdown report should show several `log_type` rows (ssh-auth, cron, sudo, kernel-network, firewall-deny, package-mgmt) with sensible signal grades and tier recommendations.

---

## 5. Wire up real syslog traffic

```bash
sudo tee /etc/rsyslog.d/60-harbinger.conf <<'EOF'
*.* @127.0.0.1:1514
EOF
sudo systemctl reload rsyslog
```

Generate some real activity:

```bash
# Simulate auth events
ssh nonexistent@127.0.0.1                # (will fail, generates sshd log)
sudo -k && sudo true                     # privilege use
logger -p auth.warning "test from harbinger live-test"
```

Watch the heartbeat in Terminal 1 — `events_received` should climb steadily.

---

## 6. Hour-long capture for a meaningful report

Leave Harbinger running for 60+ minutes against real traffic. In another terminal occasionally verify:

```bash
sudo journalctl -u rsyslog --since '5 minutes ago'   # confirm rsyslog is happy
ls -la data/harbinger.sqlite                          # DB is growing
```

Then render:

```bash
harbinger report --since 1h --output-dir ./reports
```

**Success criteria for the live test:**

- ≥3 distinct `log_type` values in the report (variety beyond ssh-auth).
- Confidence values mostly above 0.7.
- `anomalies` (top-level) is either empty or contains only what you'd expect from your specific environment.
- `tier_savings_usd_per_month` calculated and non-zero (assumes rsyslog generates some noise-grade traffic during the hour, which it nearly always does).
- `drops_classifier_q` near zero — if non-zero, increase `--workers`.

---

## 7. Capture for offline reuse

When you find an interesting traffic pattern, save it:

```bash
sudo nc -ul -p 1514 > capture.log &
# (point rsyslog at this temporarily, or use another forwarding rule)
```

Then re-run that exact data offline:

```bash
harbinger replay capture.log --config config/harbinger.yaml
```

This makes code-change cycles cheap — every classifier prompt tweak or pipeline tweak gets tested against the same real-world data without needing the VM live.

---

## 7b. (Optional) Run Harbinger under systemd for production

For long-running deployments where you want auto-restart, logging via the journal, and no shell-session dependence:

```bash
sudo useradd --system --home /opt/harbinger --shell /usr/sbin/nologin harbinger
sudo install -d -o harbinger -g harbinger /opt/harbinger
sudo cp -r ./* /opt/harbinger/                    # from the repo root
sudo chown -R harbinger:harbinger /opt/harbinger
sudo -u harbinger bash -c 'cd /opt/harbinger && ./scripts/install.sh'

sudo install -m 644 /opt/harbinger/scripts/harbinger.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now harbinger
sudo journalctl -u harbinger -f                  # watch it run
```

The unit template hardens the service with `NoNewPrivileges`, `ProtectSystem=strict`, `ProtectHome`, `PrivateTmp`, and `MemoryDenyWriteExecute`. Adjust `ReadWritePaths` if you move the database or report directory.

## 8. Tear down

```bash
deactivate
sudo systemctl disable --now ollama         # stops the model server
sudo rm /etc/rsyslog.d/60-harbinger.conf
sudo systemctl reload rsyslog
```

The whole `harbinger/` checkout including `data/harbinger.sqlite` is contained in the user's home directory — `rm -rf` it to remove all state.

---

## Useful telemetry from your test

A few values worth noting from any first run:

1. The VM spec (CPU / RAM) and the resulting `classifier_p95_ms`.
2. Any `drops_*` counters that appeared during the run.
3. The list of `log_type` values the classifier produced — were any obviously wrong?
4. `tier_savings_usd_per_month` from the report.
5. Anything that looked off in `anomalies`.

If anything surprises you, raise an issue at https://github.com/azurebeard/harbinger/issues — reports from real estates help tune the classifier prompts and the default thresholds.
