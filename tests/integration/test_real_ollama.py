"""Opt-in real-Ollama integration test.

Skipped unless ``HARBINGER_REAL_OLLAMA=1`` is set in the environment AND
the configured model (default ``phi4-mini``) is available locally.

Runs every line in the fixture through the actual classifier and asserts:

  - no exceptions
  - every event yields a Classification with valid enum values
  - at least one event yields a non-unknown signal_grade

Specific log_types are NOT asserted — small-model outputs vary, and
brittle assertions would break on harmless model-version drift. The
test verifies that the integration *runs* and that the validation layer
in ``harbinger.classifier`` correctly handles real model output.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import httpx
import pytest

from harbinger.classifier import VALID_SIGNAL_GRADES, VALID_TIERS, Classifier
from harbinger.parser import parse


_FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "sample_syslog.txt"
_REAL_OLLAMA_FLAG = os.environ.get("HARBINGER_REAL_OLLAMA") == "1"
_OLLAMA_ENDPOINT = os.environ.get(
    "HARBINGER_REAL_OLLAMA_ENDPOINT", "http://localhost:11434"
)
_OLLAMA_MODEL = os.environ.get("HARBINGER_REAL_OLLAMA_MODEL", "phi4-mini")


def _ollama_alive() -> bool:
    if not _REAL_OLLAMA_FLAG:
        return False
    try:
        r = httpx.get(f"{_OLLAMA_ENDPOINT}/api/tags", timeout=2.0)
        return r.status_code == 200
    except (httpx.HTTPError, OSError):
        return False


pytestmark = pytest.mark.skipif(
    not _ollama_alive(),
    reason=(
        "real-Ollama integration test skipped — set HARBINGER_REAL_OLLAMA=1 "
        "and ensure Ollama is running with the configured model pulled"
    ),
)


@pytest.mark.asyncio
async def test_real_ollama_classifies_fixture_lines_without_errors():
    classifier = Classifier(endpoint=_OLLAMA_ENDPOINT, model=_OLLAMA_MODEL, timeout_seconds=30.0)
    try:
        results = []
        for raw in _FIXTURE.read_text().splitlines():
            if not raw.strip():
                continue
            event = parse(raw)
            classification = await classifier.classify(event)
            results.append(classification)

        assert results, "fixture file produced no events"
        for c in results:
            # Either a valid classification or an explicit unknown — never
            # garbage. The Classifier's validation layer guarantees this.
            assert c.signal_grade in (VALID_SIGNAL_GRADES | {"unknown"})
            assert c.tier_recommendation in (VALID_TIERS | {"unknown"})
            assert 0.0 <= c.confidence <= 1.0

        # At least one classification should be non-unknown — the model
        # has to do something useful. If every result is "unknown" the
        # model is broken or the prompt is misaligned.
        non_unknown = [c for c in results if c.signal_grade != "unknown"]
        assert non_unknown, (
            "every classification came back unknown — model is failing to "
            "produce schema-valid JSON; investigate prompt and model output"
        )
    finally:
        await classifier.aclose()
