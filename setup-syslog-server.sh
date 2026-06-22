#!/usr/bin/env bash
# setup-syslog-server.sh
#
# Turns this Linux box into a syslog collector that fans out to Harbinger.
#
# What it does:
#   1. Installs rsyslog if missing.
#   2. Enables UDP+TCP listening on port 514 for inbound syslog from remote hosts.
#   3. Forwards every received event to 127.0.0.1:1514 (Harbinger's default port)
#      — harmless if Harbinger isn't running yet; rsyslog just drops the UDP
#      packets silently.
#   4. Excludes Ollama and Harbinger's own logs from the fan-out (configurable)
#      to prevent the Harbinger -> Ollama -> rsyslog -> Harbinger feedback loop.
#      When Ollama and Harbinger co-reside on the same host, the loop can
#      inflate event volume an order of magnitude or more without this filter.
#   5. Opens ufw 514/udp + 514/tcp if ufw is active.
#   6. Restarts rsyslog, verifies the listeners are up, sends a test event.
#
# Run as a user with sudo (it'll prompt). Idempotent — re-runs are safe and
# back up any existing collector config before overwriting.
#
# Run order:
#   1. ./setup-syslog-server.sh        (this script)
#   2. ./scripts/install.sh            (install Harbinger)
#   3. Harbinger picks up the fanned-out events automatically
#
# Or in the reverse order — Harbinger first, then this script. Either is fine.

set -euo pipefail

# ============================================================================
# Config — edit these before running if you need to deviate from defaults
# ============================================================================

# IP to bind the syslog listener on. "0.0.0.0" listens on every interface.
# Set to a specific IP to restrict to one interface (recommended in prod).
SYSLOG_BIND_ADDR="0.0.0.0"

# Set to "no" to disable the TCP listener (UDP only). TCP is reliable but
# slightly more overhead per event.
ENABLE_TCP="yes"

# Set to "no" if you don't want this box to forward to Harbinger
# (e.g. you're using it as a plain syslog collector).
FORWARD_TO_HARBINGER="yes"
HARBINGER_TARGET="127.0.0.1:1514"

# Set to "no" to skip ufw firewall rules.
OPEN_FIREWALL="yes"

# Loop-break filter — when "yes", the fan-out rule excludes events from the
# programs listed in LOOP_BREAK_PROGRAMS. Prevents the Harbinger -> Ollama ->
# rsyslog -> Harbinger amplification loop (which inflates event volume ~20×
# on a quiet box and confuses the classifier with its own log output).
#
# Excluded programs still land in /var/log/syslog via the default rules — they
# just don't get forwarded to Harbinger. Set to "no" only if you specifically
# want to classify Ollama/Harbinger logs (e.g. tuning the classifier's prompt).
LOOP_BREAK_FILTER="yes"
LOOP_BREAK_PROGRAMS=("ollama" "harbinger")

# ============================================================================

log()  { printf '\n==> %s\n' "$*"; }

if [[ "$EUID" -ne 0 ]]; then
    SUDO="sudo"
else
    SUDO=""
fi

# --- 1. Install rsyslog if missing -----------------------------------------
log "rsyslog: checking install"
if ! command -v rsyslogd >/dev/null 2>&1; then
    echo "    rsyslogd not found — installing..."
    $SUDO apt update
    $SUDO apt install -y rsyslog
else
    INSTALLED_VERSION="$(rsyslogd -v 2>&1 | head -1 || echo 'unknown')"
    echo "    rsyslog already installed: ${INSTALLED_VERSION}"
fi

# --- 2. Write collector config ---------------------------------------------
log "rsyslog: writing collector config"

CONFIG_PATH="/etc/rsyslog.d/00-collector.conf"

# Back up any existing collector config — useful for diffs after re-runs.
if [[ -f "$CONFIG_PATH" ]]; then
    BACKUP="${CONFIG_PATH}.bak.$(date +%Y%m%d%H%M%S)"
    $SUDO cp "$CONFIG_PATH" "$BACKUP"
    echo "    backed up existing $CONFIG_PATH → $BACKUP"
fi

TCP_BLOCK=""
if [[ "$ENABLE_TCP" == "yes" ]]; then
    TCP_BLOCK="module(load=\"imtcp\")
input(type=\"imtcp\" port=\"514\" address=\"$SYSLOG_BIND_ADDR\")"
fi

FORWARD_BLOCK=""
if [[ "$FORWARD_TO_HARBINGER" == "yes" ]]; then
    if [[ "$LOOP_BREAK_FILTER" == "yes" && ${#LOOP_BREAK_PROGRAMS[@]} -gt 0 ]]; then
        FILTER_EXPR=""
        for prog in "${LOOP_BREAK_PROGRAMS[@]}"; do
            part="\$programname != '$prog'"
            if [[ -z "$FILTER_EXPR" ]]; then
                FILTER_EXPR="$part"
            else
                FILTER_EXPR="$FILTER_EXPR and $part"
            fi
        done
        FORWARD_BLOCK="# Fan out every event to Harbinger (observe-mode, UDP) — except programs
# that would create the Harbinger -> Ollama -> rsyslog -> Harbinger feedback loop.
# Excluded programs: ${LOOP_BREAK_PROGRAMS[*]}
# (Filtered events still reach /var/log/syslog via the default rules.)
# Safe even if Harbinger isn't running — UDP delivery failures are silent.
if $FILTER_EXPR then {
    *.* @$HARBINGER_TARGET
}"
    else
        FORWARD_BLOCK="# Fan out every event to Harbinger (observe-mode, UDP).
# WARNING: loop-break filter is DISABLED. If Ollama or Harbinger logs reach
# this rsyslog instance, expect ~20x event amplification from the feedback
# loop (Harbinger -> Ollama -> journal -> rsyslog -> Harbinger).
# Safe even if Harbinger isn't running — UDP delivery failures are silent.
*.* @$HARBINGER_TARGET"
    fi
fi

$SUDO tee "$CONFIG_PATH" >/dev/null <<EOF
# Syslog collector — written by setup-syslog-server.sh
#
# Listens on $SYSLOG_BIND_ADDR:514 (UDP$([[ "$ENABLE_TCP" == "yes" ]] && echo " + TCP" || true))
# Forwards: $([[ "$FORWARD_TO_HARBINGER" == "yes" ]] && echo "→ $HARBINGER_TARGET" || echo "(none)")
# Loop-break filter: $([[ "$LOOP_BREAK_FILTER" == "yes" && "$FORWARD_TO_HARBINGER" == "yes" ]] && echo "ON (excludes: ${LOOP_BREAK_PROGRAMS[*]})" || echo "off")
#
# To roll back: sudo rm $CONFIG_PATH && sudo systemctl reload rsyslog

# Inbound UDP from remote hosts.
module(load="imudp")
input(type="imudp" port="514" address="$SYSLOG_BIND_ADDR")

$TCP_BLOCK

$FORWARD_BLOCK
EOF

echo "    wrote $CONFIG_PATH"

# --- 3. Firewall -----------------------------------------------------------
if [[ "$OPEN_FIREWALL" == "yes" ]] && command -v ufw >/dev/null 2>&1; then
    if $SUDO ufw status | grep -qi "Status: active"; then
        log "ufw: opening 514/udp + 514/tcp"
        $SUDO ufw allow 514/udp comment "syslog UDP" || true
        if [[ "$ENABLE_TCP" == "yes" ]]; then
            $SUDO ufw allow 514/tcp comment "syslog TCP" || true
        fi
        $SUDO ufw status numbered | grep -E "514" || true
    else
        echo
        echo "    ufw not active — no firewall rules added."
        echo "    If a firewall is in front of this VM (cloud NSG/Security Group),"
        echo "    open inbound UDP 514$([[ "$ENABLE_TCP" == "yes" ]] && echo " and TCP 514") from your sender hosts."
    fi
fi

# --- 4. Restart rsyslog ----------------------------------------------------
log "rsyslog: restarting"
$SUDO systemctl restart rsyslog
sleep 2
$SUDO systemctl status rsyslog --no-pager --lines=0 | head -5

# --- 5. Verify the listeners are actually up -------------------------------
log "verify: listeners on 514"
UDP_LISTENING="$($SUDO ss -ulnp 2>/dev/null | grep -E ':514\s' || true)"
if [[ -n "$UDP_LISTENING" ]]; then
    echo "    UDP 514: $(echo "$UDP_LISTENING" | head -1)"
else
    echo "    WARNING: nothing listening on UDP 514. Check 'journalctl -u rsyslog'."
fi
if [[ "$ENABLE_TCP" == "yes" ]]; then
    TCP_LISTENING="$($SUDO ss -tlnp 2>/dev/null | grep -E ':514\s' || true)"
    if [[ -n "$TCP_LISTENING" ]]; then
        echo "    TCP 514: $(echo "$TCP_LISTENING" | head -1)"
    else
        echo "    WARNING: nothing listening on TCP 514. Check 'journalctl -u rsyslog'."
    fi
fi

# --- 6. Smoketest ----------------------------------------------------------
log "smoketest: local logger event"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
TEST_MSG="setup-syslog-server.sh test event ${STAMP}"
logger -p user.info "$TEST_MSG"
sleep 1
if $SUDO grep -q "$STAMP" /var/log/syslog 2>/dev/null; then
    echo "    OK: test event reached /var/log/syslog"
elif $SUDO journalctl --since "30 seconds ago" --no-pager 2>/dev/null | grep -q "$STAMP"; then
    echo "    OK: test event reached the journal"
else
    echo "    WARNING: test event not visible in /var/log/syslog or the journal."
    echo "             Check 'sudo journalctl -u rsyslog' for errors."
fi

# --- 7. Print next steps ---------------------------------------------------
THIS_IP="$(hostname -I 2>/dev/null | awk '{print $1}' || echo 'YOUR_VM_IP')"
cat <<EOF

==> Done.

Listening:
    UDP $SYSLOG_BIND_ADDR:514
$([[ "$ENABLE_TCP" == "yes" ]] && echo "    TCP $SYSLOG_BIND_ADDR:514")
$([[ "$FORWARD_TO_HARBINGER" == "yes" ]] && echo "
Fan-out:
    every event → $HARBINGER_TARGET")
$([[ "$LOOP_BREAK_FILTER" == "yes" && "$FORWARD_TO_HARBINGER" == "yes" ]] && echo "
Loop-break filter: ON
    Excluding programs: ${LOOP_BREAK_PROGRAMS[*]}
    (These programs still log to /var/log/syslog — they're just not fanned out to Harbinger.)
    Disable by setting LOOP_BREAK_FILTER=\"no\" at the top of this script.")

Test from this box:
    logger -p user.warning "test from \$(hostname)"
    sudo tail -1 /var/log/syslog

Test from a REMOTE host (replace IP):
    logger -n $THIS_IP -P 514 -d "test from remote"
    # or for TCP:
    logger -n $THIS_IP -P 514 -T "test from remote (TCP)"

Watch the live stream:
    sudo tail -f /var/log/syslog

Roll back (remove the collector config):
    sudo rm $CONFIG_PATH
    sudo systemctl reload rsyslog

Next: install Harbinger (./scripts/install.sh) and start the
      pipeline. Forwarded events will flow into Harbinger
      automatically — no further rsyslog config needed.
EOF
