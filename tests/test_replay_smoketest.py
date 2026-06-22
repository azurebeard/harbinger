"""Tests for `harbinger replay` and `harbinger smoketest`."""

from __future__ import annotations

import json
import socket
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from harbinger.cli import _SMOKETEST_LINES, app
from harbinger.parser import parse


runner = CliRunner()


def _ollama_handler(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "model": "stub",
            "message": {
                "role": "assistant",
                "content": json.dumps({
                    "log_type": "ssh-auth",
                    "signal_grade": "high",
                    "tier_recommendation": "analytics",
                    "confidence": 0.9,
                }),
            },
            "done": True,
        },
    )


# --- replay ---------------------------------------------------------------


def test_replay_processes_each_line_into_accumulator(tmp_path: Path, monkeypatch):
    fixture = tmp_path / "capture.log"
    fixture.write_text(
        "<34>Oct 11 22:14:15 host01 sshd: Failed password for alice\n"
        "<34>Oct 11 22:14:16 host01 sshd: Failed password for bob\n"
        "<13>Oct 11 22:14:17 host01 cron[2233]: (root) CMD (foo)\n",
        encoding="utf-8",
    )

    db = tmp_path / "harbinger.sqlite"
    cfg = tmp_path / "harbinger.yaml"
    cfg.write_text(f"accumulator:\n  database: {db}\n", encoding="utf-8")

    # Patch the Classifier constructor used by cli._replay_file to inject our
    # MockTransport client so no real Ollama is required.
    from harbinger import cli as cli_mod
    from harbinger.classifier import Classifier

    real_init = Classifier.__init__

    def fake_init(self, **kwargs):
        kwargs.pop("client", None)
        transport = httpx.MockTransport(_ollama_handler)
        client = httpx.AsyncClient(transport=transport, timeout=2.0)
        real_init(self, client=client, **{k: v for k, v in kwargs.items() if k not in ("endpoint", "model", "timeout_seconds", "cache_size")})

    monkeypatch.setattr(cli_mod, "Classifier", lambda **kw: _classifier_with_stub(**kw))

    result = runner.invoke(app, ["replay", str(fixture), "--config", str(cfg)])
    assert result.exit_code == 0, result.output

    # Database should now have at least one row.
    from harbinger.accumulator import Accumulator
    acc = Accumulator(database=str(db))
    try:
        assert acc.total_events() == 3
    finally:
        acc.close()


def _classifier_with_stub(**kwargs):
    """Build a Classifier whose HTTP client is a MockTransport."""
    from harbinger.classifier import Classifier
    transport = httpx.MockTransport(_ollama_handler)
    client = httpx.AsyncClient(transport=transport, timeout=2.0)
    cache_size = kwargs.get("cache_size", 4096)
    return Classifier(client=client, cache_size=cache_size)


def test_replay_skips_blank_lines(tmp_path: Path, monkeypatch):
    fixture = tmp_path / "capture.log"
    fixture.write_text(
        "<34>Oct 11 22:14:15 host01 sshd: line one\n"
        "\n"
        "   \n"
        "<34>Oct 11 22:14:16 host01 sshd: line two\n",
        encoding="utf-8",
    )
    db = tmp_path / "harbinger.sqlite"
    cfg = tmp_path / "harbinger.yaml"
    cfg.write_text(f"accumulator:\n  database: {db}\n", encoding="utf-8")

    from harbinger import cli as cli_mod
    monkeypatch.setattr(cli_mod, "Classifier", lambda **kw: _classifier_with_stub(**kw))

    result = runner.invoke(app, ["replay", str(fixture), "--config", str(cfg)])
    assert result.exit_code == 0, result.output

    from harbinger.accumulator import Accumulator
    acc = Accumulator(database=str(db))
    try:
        # Two non-blank lines were processed; the whitespace-only and empty
        # lines were skipped.
        assert acc.total_events() == 2
    finally:
        acc.close()


def test_replay_complains_about_missing_file(tmp_path: Path):
    result = runner.invoke(app, ["replay", str(tmp_path / "no-such-file.log")])
    # typer's exists=True path-validator returns non-zero with a useful error.
    assert result.exit_code != 0


# --- smoketest fixture sanity --------------------------------------------


def test_smoketest_lines_all_parse_with_known_facility():
    """Every smoketest template must yield a parseable event with a recognised facility.

    Catches typos in the templates that would silently send garbage.
    """
    seen_facilities: set[str] = set()
    seen_log_type_hints: set[str] = set()
    for template in _SMOKETEST_LINES:
        line = template.format(seq=42, host="testhost", ip=42)
        e = parse(line)
        assert e.rfc in {"3164", "5424"}, f"template did not parse cleanly: {line}"
        assert e.facility, f"facility unrecognised: {line}"
        seen_facilities.add(e.facility)
        # Record a hint of what each line looks like so failures point at
        # the bad template.
        seen_log_type_hints.add(e.message[:30])

    # We deliberately cover several facility classes so the resulting
    # profile report has variety. Sanity-check the spread.
    assert len(seen_facilities) >= 3, f"smoketest set too narrow: {seen_facilities}"


def test_smoketest_seq_substitution_makes_events_distinct():
    template = _SMOKETEST_LINES[0]
    a = template.format(seq=1, host="h", ip=1)
    b = template.format(seq=2, host="h", ip=2)
    assert a != b, "smoketest template must vary by seq so the cache doesn't collapse runs"


# --- smoketest CLI end-to-end --------------------------------------------


def _free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_smoketest_cli_sends_to_listener():
    """smoketest sends UDP datagrams to the configured target."""
    port = _free_udp_port()
    # Bind a quick-and-dirty socket to receive what smoketest sends.
    receiver = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    receiver.bind(("127.0.0.1", port))
    receiver.settimeout(1.0)
    try:
        result = runner.invoke(
            app,
            [
                "smoketest",
                "--target",
                f"127.0.0.1:{port}",
                "--count",
                "5",
                "--delay-ms",
                "0",
            ],
        )
        assert result.exit_code == 0, result.output

        seen = []
        for _ in range(5):
            try:
                data, _ = receiver.recvfrom(4096)
                seen.append(data.decode("utf-8", errors="replace").rstrip("\n"))
            except socket.timeout:
                break

        assert len(seen) == 5
        for line in seen:
            ev = parse(line)
            assert ev.rfc in {"3164", "5424"}
    finally:
        receiver.close()


def test_smoketest_rejects_invalid_target():
    result = runner.invoke(app, ["smoketest", "--target", "not-a-target", "--count", "1"])
    assert result.exit_code != 0
    assert "host:port" in result.output


def test_smoketest_rejects_negative_count():
    result = runner.invoke(app, ["smoketest", "--count", "0"])
    assert result.exit_code != 0
