#!/usr/bin/env bash
# Harbinger — one-shot installer.
#
# Usage:
#   ./scripts/install.sh
#
# Run from the repo root after cloning or extracting the source tarball.
# Creates a .venv, installs Harbinger + dev dependencies, copies the example
# config into place if needed, and prints the next-step commands.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$REPO_DIR"

echo "==> Harbinger install"
echo "    Repo: $REPO_DIR"
echo

# --- 1. Python -------------------------------------------------------------
if ! command -v python3 >/dev/null 2>&1; then
    echo "Error: python3 is required." >&2
    echo "       On Debian/Ubuntu: sudo apt install python3 python3-venv" >&2
    exit 1
fi

PYVER="$(python3 -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')"
PYMAJ="${PYVER%.*}"
PYMIN="${PYVER#*.}"
if [[ "$PYMAJ" -lt 3 ]] || [[ "$PYMAJ" -eq 3 && "$PYMIN" -lt 11 ]]; then
    echo "Error: Python 3.11+ required, found $PYVER." >&2
    exit 1
fi
echo "    Python:   $PYVER  ok"

# --- 2. Venv ---------------------------------------------------------------
if [[ -d ".venv" ]]; then
    echo "    .venv:    already exists  ok"
else
    echo "    .venv:    creating..."
    python3 -m venv .venv
fi

# --- 3. Install ------------------------------------------------------------
echo "    pip:      upgrading..."
.venv/bin/pip install --quiet --upgrade pip
echo "    install:  harbinger + dev deps (this may take a minute)..."
.venv/bin/pip install --quiet -e ".[dev]"
# v0.9.1: defensive upgrade of transitive deps that have shipped CVE
# patches since their last httpx release-train pin. Clears pip-audit
# findings on fresh installs without waiting for httpx to bump its
# own minimum-version constraints upstream.
.venv/bin/pip install --quiet --upgrade "urllib3>=2.7.0" "idna>=3.15" >/dev/null 2>&1 || true
INSTALLED_VERSION="$(.venv/bin/harbinger version 2>/dev/null || echo 'unknown')"
echo "    version:  ${INSTALLED_VERSION}  ok"

# --- 4. Config -------------------------------------------------------------
mkdir -p config data reports
if [[ -f "config/harbinger.yaml" ]]; then
    echo "    config:   config/harbinger.yaml exists (not touched)  ok"
elif [[ -f "config/harbinger.example.yaml" ]]; then
    cp config/harbinger.example.yaml config/harbinger.yaml
    echo "    config:   copied example → config/harbinger.yaml  ok"
else
    echo "    config:   no example config in the repo — skipped"
fi

# --- 5. Next steps ---------------------------------------------------------
cat <<'EOF'

==> Done.

Quick checks:
    ./harbingerctl version                  # confirm install
    ./harbingerctl smoketest --count 10     # send 10 synthetic events

Run the pipeline (Terminal 1):
    ./harbingerctl run --config config/harbinger.yaml --heartbeat 5 --workers 1

Render a report:
    ./harbingerctl report --since 5m --output-dir ./reports

Or, if you prefer the activated-venv flow:
    source .venv/bin/activate
    harbinger --help

For a real syslog → Sentinel live test:
    docs/live-test.md

For deployment under systemd:
    scripts/harbinger.service  (template)
EOF
