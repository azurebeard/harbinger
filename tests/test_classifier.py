"""Classifier tests — happy path, validation, failure modes, cache behaviour.

Uses ``httpx.MockTransport`` so no real Ollama server is required.
"""

from __future__ import annotations

import json

import httpx
import pytest

from harbinger.classifier import Classification, Classifier
from harbinger.parser import parse


def _ollama_chat_response(content: str | dict) -> httpx.Response:
    """Build a fake Ollama ``/api/chat`` body wrapping the given content."""
    body_str = content if isinstance(content, str) else json.dumps(content)
    return httpx.Response(
        200,
        json={
            "model": "phi4-mini",
            "message": {"role": "assistant", "content": body_str},
            "done": True,
        },
    )


def _make_classifier(handler) -> Classifier:
    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport, timeout=2.0)
    return Classifier(client=client)


_SAMPLE_LINE = "<34>Oct 11 22:14:15 host01 sshd: Failed password for root"


@pytest.mark.asyncio
async def test_happy_path_returns_classification():
    def handler(_):
        return _ollama_chat_response({
            "log_type": "ssh-auth",
            "signal_grade": "high",
            "tier_recommendation": "analytics",
            "confidence": 0.92,
        })

    clf = _make_classifier(handler)
    try:
        result = await clf.classify(parse(_SAMPLE_LINE))
        assert isinstance(result, Classification)
        assert result.log_type == "ssh-auth"
        assert result.signal_grade == "high"
        assert result.tier_recommendation == "analytics"
        assert result.confidence == pytest.approx(0.92)
    finally:
        await clf.aclose()


@pytest.mark.asyncio
async def test_malformed_json_falls_back_to_unknown():
    def handler(_):
        return _ollama_chat_response("not actually json {{{")

    clf = _make_classifier(handler)
    try:
        result = await clf.classify(parse(_SAMPLE_LINE))
        assert result.signal_grade == "unknown"
        assert result.tier_recommendation == "unknown"
        assert result.confidence == 0.0
    finally:
        await clf.aclose()


@pytest.mark.asyncio
async def test_invalid_signal_grade_falls_back_to_unknown():
    def handler(_):
        return _ollama_chat_response({
            "log_type": "ssh-auth",
            "signal_grade": "very-high",  # not in the allowed set
            "tier_recommendation": "analytics",
            "confidence": 0.9,
        })

    clf = _make_classifier(handler)
    try:
        result = await clf.classify(parse(_SAMPLE_LINE))
        assert result.signal_grade == "unknown"
    finally:
        await clf.aclose()


@pytest.mark.asyncio
async def test_invalid_tier_falls_back_to_unknown():
    def handler(_):
        return _ollama_chat_response({
            "log_type": "ssh-auth",
            "signal_grade": "high",
            "tier_recommendation": "premium",  # not in the allowed set
            "confidence": 0.9,
        })

    clf = _make_classifier(handler)
    try:
        result = await clf.classify(parse(_SAMPLE_LINE))
        assert result.signal_grade == "unknown"
    finally:
        await clf.aclose()


@pytest.mark.asyncio
async def test_confidence_out_of_range_falls_back_to_unknown():
    def handler(_):
        return _ollama_chat_response({
            "log_type": "ssh-auth",
            "signal_grade": "high",
            "tier_recommendation": "analytics",
            "confidence": 1.5,  # out of [0, 1]
        })

    clf = _make_classifier(handler)
    try:
        result = await clf.classify(parse(_SAMPLE_LINE))
        assert result.signal_grade == "unknown"
    finally:
        await clf.aclose()


@pytest.mark.asyncio
async def test_missing_log_type_falls_back_to_unknown():
    def handler(_):
        return _ollama_chat_response({
            "signal_grade": "high",
            "tier_recommendation": "analytics",
            "confidence": 0.9,
        })

    clf = _make_classifier(handler)
    try:
        result = await clf.classify(parse(_SAMPLE_LINE))
        assert result.signal_grade == "unknown"
    finally:
        await clf.aclose()


@pytest.mark.asyncio
async def test_http_error_falls_back_to_unknown():
    def handler(_):
        return httpx.Response(503, text="model not loaded")

    clf = _make_classifier(handler)
    try:
        result = await clf.classify(parse(_SAMPLE_LINE))
        assert result.signal_grade == "unknown"
    finally:
        await clf.aclose()


@pytest.mark.asyncio
async def test_timeout_falls_back_to_unknown():
    def handler(_):
        raise httpx.TimeoutException("simulated timeout")

    clf = _make_classifier(handler)
    try:
        result = await clf.classify(parse(_SAMPLE_LINE))
        assert result.signal_grade == "unknown"
    finally:
        await clf.aclose()


@pytest.mark.asyncio
async def test_unexpected_response_shape_falls_back_to_unknown():
    # Valid HTTP, valid JSON, but missing the "message.content" path entirely.
    def handler(_):
        return httpx.Response(200, json={"completely": "different shape"})

    clf = _make_classifier(handler)
    try:
        result = await clf.classify(parse(_SAMPLE_LINE))
        assert result.signal_grade == "unknown"
    finally:
        await clf.aclose()


@pytest.mark.asyncio
async def test_cache_hit_skips_http_call():
    call_count = 0

    def handler(_):
        nonlocal call_count
        call_count += 1
        return _ollama_chat_response({
            "log_type": "ssh-auth",
            "signal_grade": "high",
            "tier_recommendation": "analytics",
            "confidence": 0.9,
        })

    clf = _make_classifier(handler)
    try:
        event = parse(_SAMPLE_LINE)
        first = await clf.classify(event)
        second = await clf.classify(event)
        assert first == second
        assert call_count == 1
    finally:
        await clf.aclose()


@pytest.mark.asyncio
async def test_distinct_events_bypass_cache():
    call_count = 0

    def handler(_):
        nonlocal call_count
        call_count += 1
        return _ollama_chat_response({
            "log_type": "test",
            "signal_grade": "low",
            "tier_recommendation": "basic",
            "confidence": 0.5,
        })

    clf = _make_classifier(handler)
    try:
        # Different facility → different cache key.
        await clf.classify(parse("<34>Oct 11 22:14:15 host01 sshd: failed"))
        await clf.classify(parse("<13>Oct 11 22:14:15 host01 cron: tick"))
        assert call_count == 2
    finally:
        await clf.aclose()


def test_classification_unknown_constant():
    u = Classification.unknown()
    assert u.signal_grade == "unknown"
    assert u.tier_recommendation == "unknown"
    assert u.confidence == 0.0


# v0.7.0: confidence floor + body truncation + preflight tests.

def _make_classifier_with_floor(handler, floor: float) -> Classifier:
    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport, timeout=2.0)
    return Classifier(client=client, confidence_floor=floor)


@pytest.mark.asyncio
async def test_confidence_below_floor_downgraded_to_unknown():
    """Valid classification with confidence < floor is downgraded to unknown.

    The original confidence is preserved on the returned Classification so
    downstream metrics (average_confidence in the report) reflect what the
    model said, while the categorical fields reflect that we don't trust it.
    """
    def handler(_):
        return _ollama_chat_response({
            "log_type": "kernel-network",
            "signal_grade": "high",
            "tier_recommendation": "analytics",
            "confidence": 0.45,
        })

    clf = _make_classifier_with_floor(handler, floor=0.6)
    try:
        result = await clf.classify(parse(_SAMPLE_LINE))
        assert result.signal_grade == "unknown"
        assert result.tier_recommendation == "unknown"
        assert result.log_type == "unknown"
        # Original model confidence preserved for tuning visibility.
        assert result.confidence == pytest.approx(0.45)
    finally:
        await clf.aclose()


@pytest.mark.asyncio
async def test_confidence_at_floor_not_downgraded():
    """A confidence value exactly at the floor must pass through unchanged."""
    def handler(_):
        return _ollama_chat_response({
            "log_type": "ssh-auth",
            "signal_grade": "high",
            "tier_recommendation": "analytics",
            "confidence": 0.6,
        })

    clf = _make_classifier_with_floor(handler, floor=0.6)
    try:
        result = await clf.classify(parse(_SAMPLE_LINE))
        assert result.signal_grade == "high"
        assert result.tier_recommendation == "analytics"
        assert result.confidence == pytest.approx(0.6)
    finally:
        await clf.aclose()


@pytest.mark.asyncio
async def test_confidence_floor_zero_disables_downgrade():
    """Floor of 0.0 preserves v0.6.x behaviour — no downgrades happen."""
    def handler(_):
        return _ollama_chat_response({
            "log_type": "x",
            "signal_grade": "low",
            "tier_recommendation": "basic",
            "confidence": 0.01,
        })

    clf = _make_classifier_with_floor(handler, floor=0.0)
    try:
        result = await clf.classify(parse(_SAMPLE_LINE))
        assert result.signal_grade == "low"
        assert result.confidence == pytest.approx(0.01)
    finally:
        await clf.aclose()


@pytest.mark.asyncio
async def test_max_body_chars_truncates_prompt():
    """Long event bodies are truncated before being sent to the model.

    The original event is preserved in the caller; only the prompt content
    is bounded. We inspect the captured request body to confirm.
    """
    captured_bodies: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        # The event is the LAST user-turn in the messages array — system + 5 few-shots
        # + 1 real user message = 12 entries (sys + 5 user/assist pairs + final user).
        user_turn = payload["messages"][-1]["content"]
        captured_bodies.append(user_turn)
        return _ollama_chat_response({
            "log_type": "x",
            "signal_grade": "low",
            "tier_recommendation": "basic",
            "confidence": 0.9,
        })

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport, timeout=2.0)
    clf = Classifier(client=client, max_body_chars=64)
    try:
        long_message = "<14>Oct 11 22:14:15 host01 ollama[1701]: " + ("x" * 500)
        await clf.classify(parse(long_message))
        assert len(captured_bodies) == 1
        body = captured_bodies[0]
        # Must be truncated and marker-tagged so debugging is obvious.
        assert body.endswith("…[truncated]"), f"missing truncation marker: {body!r}"
        # Length should be 64 + len("…[truncated]"). The "…" is one codepoint.
        assert len(body) == 64 + len("…[truncated]")
    finally:
        await clf.aclose()


@pytest.mark.asyncio
async def test_max_body_chars_zero_disables_truncation():
    """max_body_chars=0 preserves v0.6.x behaviour — full event sent."""
    captured_bodies: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        captured_bodies.append(payload["messages"][-1]["content"])
        return _ollama_chat_response({
            "log_type": "x", "signal_grade": "low",
            "tier_recommendation": "basic", "confidence": 0.9,
        })

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport, timeout=2.0)
    clf = Classifier(client=client, max_body_chars=0)
    try:
        long_message = "<14>Oct 11 22:14:15 host01 ollama: " + ("x" * 500)
        await clf.classify(parse(long_message))
        body = captured_bodies[0]
        assert "[truncated]" not in body
        assert body == long_message
    finally:
        await clf.aclose()


@pytest.mark.asyncio
async def test_preflight_makes_one_classify_call():
    """preflight() exercises one synthetic classification and returns elapsed seconds."""
    call_count = 0

    def handler(_):
        nonlocal call_count
        call_count += 1
        return _ollama_chat_response({
            "log_type": "warmup", "signal_grade": "low",
            "tier_recommendation": "basic", "confidence": 0.9,
        })

    clf = _make_classifier(handler)
    try:
        elapsed = await clf.preflight()
        assert call_count == 1
        assert elapsed is not None
        assert elapsed >= 0.0
    finally:
        await clf.aclose()


@pytest.mark.asyncio
async def test_preflight_failure_does_not_raise():
    """A preflight that fails inside the classifier path must NOT propagate.

    Preflight is best-effort; a broken Ollama endpoint at startup should
    log a warning and let the pipeline continue (the first real event
    will absorb the warm-up cost, matching v0.6.x behaviour).
    """
    def handler(_):
        # Simulate Ollama crash mid-classification.
        raise RuntimeError("simulated Ollama meltdown")

    clf = _make_classifier(handler)
    try:
        result = await clf.preflight()
        # On failure, preflight returns None (logged warning) and does NOT raise.
        assert result is None
    finally:
        await clf.aclose()


@pytest.mark.asyncio
async def test_invalid_confidence_floor_rejected():
    with pytest.raises(ValueError, match="confidence_floor"):
        Classifier(confidence_floor=1.5)
    with pytest.raises(ValueError, match="confidence_floor"):
        Classifier(confidence_floor=-0.1)


@pytest.mark.asyncio
async def test_invalid_max_body_chars_rejected():
    with pytest.raises(ValueError, match="max_body_chars"):
        Classifier(max_body_chars=-1)
