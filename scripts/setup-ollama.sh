#!/usr/bin/env bash
# setup-ollama.sh — pull a default model for Harbinger's classifier.
#
# Usage:
#   scripts/setup-ollama.sh [model-name]
#
# Default model: phi4-mini
# Alternatives:  llama3.2:3b, qwen2.5:3b
#
# Ollama itself must already be installed:
#   curl -fsSL https://ollama.com/install.sh | sh

set -euo pipefail

MODEL="${1:-phi4-mini}"

if ! command -v ollama >/dev/null 2>&1; then
    echo "Error: ollama is not installed. See https://ollama.com/download" >&2
    exit 1
fi

if ! curl -sf http://localhost:11434/api/tags >/dev/null 2>&1; then
    echo "Error: Ollama daemon not responding on http://localhost:11434" >&2
    echo "Start it with:  ollama serve" >&2
    exit 2
fi

echo "Pulling model: ${MODEL}"
ollama pull "${MODEL}"

echo
echo "Model ready. Smoke test:"
echo "  ollama run ${MODEL} 'classify this log line: <34>Oct 11 22:14:15 host sshd: failed password'"
