"""Harbinger CLI — Typer-based entry point.

v0.1 ships ``run`` (start the observe-mode pipeline), ``report``
(render a profile report from accumulated state), and ``version``.

The CLI surface is part of the v0.1.x stability contract — see
``docs/schema.md`` for the commands, flags, and defaults that will
not change across patch releases.
"""

from __future__ import annotations

import asyncio
import logging
import socket
import sys
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import typer

from . import __version__, fx, pricing
from .accumulator import Accumulator
from .classifier import Classifier
from .config import Config, load_config
from .parser import parse
from .pipeline import ensure_database_dir, run_pipeline
from .reporter import parse_duration, render, write_report

app = typer.Typer(
    help="Harbinger — Microsoft Sentinel log pre-classifier (observe-only).",
    no_args_is_help=True,
    add_completion=False,
)


def _configure_logging(level: str = "INFO") -> None:
    """Configure stderr logging and silence httpx request-level noise.

    httpx emits an INFO-level log line per HTTP request. The classifier
    fires one Ollama call per classified event, so under sustained load
    this dwarfs Harbinger's own log volume (and, on a journal-forwarded
    box, becomes a runaway feedback signal for the classifier itself).
    Capping httpx to WARNING preserves transport-level failure visibility
    while suppressing the per-request chatter.
    """
    logging.basicConfig(
        level=level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)


@app.command()
def run(
    config: Path = typer.Option(
        Path("config/harbinger.yaml"),
        "--config",
        "-c",
        help="Path to YAML config file. Defaults are used if the file is missing.",
    ),
    log_level: str = typer.Option(
        "INFO",
        "--log-level",
        "-l",
        help="Log level: DEBUG, INFO, WARNING, ERROR.",
    ),
    echo_events: bool = typer.Option(
        False,
        "--echo-events",
        help="Echo each parsed event as JSON to stdout (debug). Off by default.",
    ),
    heartbeat_seconds: float = typer.Option(
        30.0,
        "--heartbeat",
        help="Seconds between pipeline heartbeats on stderr.",
    ),
    workers: int = typer.Option(
        2,
        "--workers",
        "-w",
        help="Number of concurrent classifier worker tasks.",
    ),
) -> None:
    """Start the observe-mode pipeline: listener → classifier → accumulator.

    By default, only periodic heartbeat metrics are emitted (to stderr).
    Use ``--echo-events`` to additionally print each parsed event as JSON
    to stdout — useful for debugging, but be aware that observed traffic
    may contain secrets or PII; do not redirect stdout to a shared log
    destination without accepting that consequence.
    """
    _configure_logging(log_level)
    cfg = load_config(config)
    ensure_database_dir(cfg.accumulator.database)
    try:
        asyncio.run(_run_pipeline(cfg, echo_events, heartbeat_seconds, workers))
    except KeyboardInterrupt:
        sys.stderr.write("\nShutting down.\n")


async def _run_pipeline(
    cfg: Config,
    echo_events: bool,
    heartbeat_seconds: float,
    workers: int,
) -> None:
    classifier = Classifier(
        endpoint=cfg.classifier.endpoint,
        model=cfg.classifier.model,
        timeout_seconds=cfg.classifier.timeout_seconds,
        cache_size=cfg.classifier.cache_size,
        confidence_floor=cfg.classifier.confidence_floor,
        max_body_chars=cfg.classifier.max_body_chars,
    )
    accumulator = Accumulator(
        database=cfg.accumulator.database,
        window_seconds=cfg.accumulator.window_seconds,
        max_disk_percent=cfg.accumulator.max_disk_percent,
        min_size_bytes=cfg.accumulator.min_size_bytes,
        max_size_bytes=cfg.accumulator.max_size_bytes,
        retention_check_interval=cfg.accumulator.retention_check_interval,
    )
    try:
        if cfg.classifier.preflight:
            sys.stderr.write(
                "Classifier preflight: warming model (8-25s on cold start)...\n"
            )
            await classifier.preflight()
        metrics = await run_pipeline(
            cfg,
            classifier,
            accumulator,
            echo_events=echo_events,
            heartbeat_seconds=heartbeat_seconds,
            worker_count=workers,
        )
        sys.stderr.write(
            f"Final pipeline state: "
            f"received={metrics.events_received} "
            f"classified={metrics.events_classified} "
            f"recorded={metrics.events_recorded}\n"
        )
    finally:
        await classifier.aclose()
        accumulator.close()


@app.command()
def report(
    config: Path = typer.Option(
        Path("config/harbinger.yaml"),
        "--config",
        "-c",
        help="Path to YAML config file. Defaults are used if the file is missing.",
    ),
    since: str = typer.Option(
        "1h",
        "--since",
        "-s",
        help="Report period (e.g. 30m, 2h, 1d, 1w).",
    ),
    output_dir: Path = typer.Option(
        Path("./reports"),
        "--output-dir",
        "-o",
        help="Directory to write profile.json + profile.md (timestamped subdir created).",
    ),
) -> None:
    """Render a profile report from accumulator state over the last ``--since`` period."""
    _configure_logging()
    cfg = load_config(config)
    pricing.configure(
        cache_path=cfg.pricing.cache_path,
        ttl_seconds=cfg.pricing.ttl_seconds,
        offline=cfg.pricing.offline,
        region=cfg.pricing.region,
        currency=cfg.pricing.currency,
        currency_conversions=cfg.pricing.currency_conversions,
    )
    fx.configure(
        cache_path=cfg.pricing.fx_cache_path,
        ttl_seconds=cfg.pricing.fx_ttl_seconds,
        offline=cfg.pricing.fx_offline,
        base=cfg.pricing.fx_base,
        api_url=cfg.pricing.fx_api_url,
    )
    duration = parse_duration(since)
    end = datetime.now(timezone.utc)
    start = end - duration

    acc = Accumulator(
        database=cfg.accumulator.database,
        window_seconds=cfg.accumulator.window_seconds,
    )
    try:
        profile = render(acc, start, end)
    finally:
        acc.close()

    target = output_dir / end.strftime("%Y%m%dT%H%M%SZ")
    paths = write_report(profile, target)
    typer.echo(f"Wrote profile report ({profile.total_events} events across "
               f"{profile.total_sources} source/log_type pairs):")
    typer.echo(f"  JSON:     {paths['json']}")
    typer.echo(f"  Markdown: {paths['markdown']}")


@app.command()
def replay(
    file: Path = typer.Argument(
        ...,
        help="Syslog capture file — one event per line.",
        exists=True,
        readable=True,
    ),
    config: Path = typer.Option(
        Path("config/harbinger.yaml"),
        "--config",
        "-c",
        help="Path to YAML config file. Defaults are used if the file is missing.",
    ),
    log_level: str = typer.Option(
        "INFO",
        "--log-level",
        "-l",
        help="Log level: DEBUG, INFO, WARNING, ERROR.",
    ),
) -> None:
    """Replay a syslog capture file through the pipeline (no network listener).

    Useful for offline testing, reproducible benchmarks, and re-running the
    same data after code changes. Each line is parsed, classified, and
    recorded in the accumulator exactly as it would be from a live listener.
    """
    _configure_logging(log_level)
    cfg = load_config(config)
    ensure_database_dir(cfg.accumulator.database)
    asyncio.run(_replay_file(cfg, file))


async def _replay_file(cfg: Config, file: Path) -> None:
    classifier = Classifier(
        endpoint=cfg.classifier.endpoint,
        model=cfg.classifier.model,
        timeout_seconds=cfg.classifier.timeout_seconds,
        cache_size=cfg.classifier.cache_size,
        confidence_floor=cfg.classifier.confidence_floor,
        max_body_chars=cfg.classifier.max_body_chars,
    )
    accumulator = Accumulator(
        database=cfg.accumulator.database,
        window_seconds=cfg.accumulator.window_seconds,
        max_disk_percent=cfg.accumulator.max_disk_percent,
        min_size_bytes=cfg.accumulator.min_size_bytes,
        max_size_bytes=cfg.accumulator.max_size_bytes,
        retention_check_interval=cfg.accumulator.retention_check_interval,
    )
    started = time.monotonic()
    parsed_count = 0
    try:
        with file.open("r", encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                stripped = raw.rstrip("\r\n")
                # Skip blank or whitespace-only lines — they convey no
                # observation and would otherwise inflate event counts.
                if not stripped.strip():
                    continue
                event = parse(stripped)
                if event.hostname is None:
                    event = replace(event, hostname="replay")
                classification = await classifier.classify(event)
                accumulator.record(event, classification)
                parsed_count += 1
    finally:
        await classifier.aclose()
        accumulator.close()
    elapsed = time.monotonic() - started
    sys.stderr.write(
        f"Replay complete: {parsed_count} events in {elapsed:.2f}s "
        f"({parsed_count / elapsed:.0f} events/sec)\n"
    )


# Synthetic syslog templates used by `harbinger smoketest`. v0.6.1: hosts
# are drawn from a small pool of realistic names rather than ``host{seq}``
# so the resulting profile report aggregates into a readable handful of
# rows instead of one row per event. Per-event IPs and seq are still
# varied so the classifier cache exercises both the miss and hit paths.
_SMOKETEST_HOSTS = ["web01", "db01", "fw01", "mailrelay", "build01"]

_SMOKETEST_LINES = [
    "<34>Oct 11 22:14:15 {host} sshd[{seq}]: Failed password for root from 198.51.100.{ip} port 22 ssh2",
    "<13>Oct 11 22:14:15 {host} cron[{seq}]: (root) CMD (run-parts /etc/cron.hourly)",
    "<86>Oct 11 22:14:15 {host} sudo[{seq}]: ben : TTY=pts/0 ; PWD=/home/ben ; COMMAND=/usr/bin/apt-get update",
    "<6>Oct 11 22:14:15 {host} kernel: TCP: SYN flood on port 80",
    "<14>Oct 11 22:14:15 {host} iptables[{seq}]: IN=eth0 OUT= SRC=198.51.100.{ip} DST=10.0.0.5 PROTO=TCP DPT=22 SYN",
    "<14>Oct 11 22:14:15 {host} apt[{seq}]: Get:1 http://archive.ubuntu.com jammy InRelease [270 kB]",
    "<38>Oct 11 22:14:15 {host} sshd[{seq}]: Accepted publickey for ben from 192.0.2.{ip} port 51234 ssh2",
]


@app.command()
def smoketest(
    target: str = typer.Option(
        "127.0.0.1:1514",
        "--target",
        "-t",
        help="Listener address as host:port.",
    ),
    count: int = typer.Option(
        100,
        "--count",
        "-n",
        help="Number of synthetic events to send.",
    ),
    delay_ms: int = typer.Option(
        10,
        "--delay-ms",
        help="Delay between events in milliseconds. 0 = burst as fast as possible.",
    ),
) -> None:
    """Send synthetic syslog events to a running Harbinger listener.

    Validates the install end-to-end without needing real syslog traffic.
    Uses a built-in template set covering ssh-auth, cron, sudo, kernel,
    firewall, and package-mgmt categories so the resulting profile report
    has something interesting to look at.
    """
    if ":" not in target:
        typer.echo(f"Error: --target must be host:port, got {target!r}", err=True)
        raise typer.Exit(code=2)
    host, port_str = target.rsplit(":", 1)
    try:
        port = int(port_str)
    except ValueError as exc:
        typer.echo(f"Error: invalid port in {target!r}: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    if count < 1:
        typer.echo("Error: --count must be >= 1", err=True)
        raise typer.Exit(code=2)
    if delay_ms < 0:
        typer.echo("Error: --delay-ms must be >= 0", err=True)
        raise typer.Exit(code=2)

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    started = time.monotonic()
    try:
        for i in range(count):
            template = _SMOKETEST_LINES[i % len(_SMOKETEST_LINES)]
            # Rotate through the host pool so the report aggregates into
            # a small number of (source, log_type) rows rather than one
            # row per event. IPs vary by seq so the classifier cache
            # still has misses to handle.
            hostname = _SMOKETEST_HOSTS[i % len(_SMOKETEST_HOSTS)]
            line = template.format(host=hostname, seq=i, ip=(i % 250)) + "\n"
            sock.sendto(line.encode("utf-8"), (host, port))
            if delay_ms > 0:
                time.sleep(delay_ms / 1000)
    finally:
        sock.close()
    elapsed = time.monotonic() - started
    typer.echo(
        f"Sent {count} events to {target} in {elapsed:.2f}s "
        f"({count / elapsed:.0f} events/sec)."
    )
    typer.echo("Render a report with:  harbinger report --since 5m")


@app.command(name="refresh-pricing")
def refresh_pricing(
    config: Path = typer.Option(
        Path("config/harbinger.yaml"),
        "--config",
        "-c",
        help="Path to YAML config file. Defaults are used if the file is missing.",
    ),
) -> None:
    """Force a fresh fetch of Microsoft Sentinel rates from the Azure Retail Prices API.

    Writes the result to the cache path (default ``data/pricing-cache.json``).
    Subsequent ``harbinger report`` invocations within the configured TTL
    will use the cached rates without re-hitting the API.
    """
    _configure_logging()
    cfg = load_config(config)
    pricing.reset()
    pricing.configure(
        cache_path=cfg.pricing.cache_path,
        ttl_seconds=cfg.pricing.ttl_seconds,
        offline=False,  # explicit refresh bypasses offline mode
        region=cfg.pricing.region,
        currency=cfg.pricing.currency,
        currency_conversions=cfg.pricing.currency_conversions,
    )
    pricing.load_rates(force_refresh=True)
    typer.echo(
        f"Pricing refreshed (region={pricing.REGION}, currency={pricing.CURRENCY}, "
        f"as_of={pricing.AS_OF}):"
    )
    factor = pricing.conversion_factor()
    typer.echo(f"  analytics: ${pricing.ANALYTICS_USD_PER_GB:.4f} USD / GB"
               + (f"  →  {pricing.CURRENCY} {pricing.ANALYTICS_USD_PER_GB * factor:.4f}" if factor != 1.0 else ""))
    typer.echo(f"  basic    : ${pricing.BASIC_USD_PER_GB:.4f} USD / GB"
               + (f"  →  {pricing.CURRENCY} {pricing.BASIC_USD_PER_GB * factor:.4f}" if factor != 1.0 else ""))
    typer.echo(f"  auxiliary: ${pricing.AUXILIARY_USD_PER_GB:.4f} USD / GB"
               + (f"  →  {pricing.CURRENCY} {pricing.AUXILIARY_USD_PER_GB * factor:.4f}" if factor != 1.0 else ""))


@app.command(name="replay-evtx")
def replay_evtx(
    file: Path = typer.Argument(
        ...,
        help="Windows Event Log file (.evtx) — historic ingestion for analysis.",
        exists=True,
        readable=True,
    ),
    config: Path = typer.Option(
        Path("config/harbinger.yaml"),
        "--config",
        "-c",
        help="Path to YAML config file. Defaults are used if the file is missing.",
    ),
    log_level: str = typer.Option(
        "INFO",
        "--log-level",
        "-l",
        help="Log level: DEBUG, INFO, WARNING, ERROR.",
    ),
) -> None:
    """Replay a Windows Event Log (.evtx) file through the pipeline.

    Requires the optional ``evtx`` extra: ``pip install "harbinger[evtx]"``.

    Each record is parsed from the binary .evtx, decorated with a
    WindowsEvent struct (EventID, Channel, Provider, EventData),
    classified by the local Ollama model, and recorded in the
    accumulator — identical flow to ``harbinger replay <syslog-file>``,
    just sourced from a Windows event file.

    Useful for: profiling historic Windows captures from forensic
    investigations, sizing exercises against archived data, classifier
    tuning against known-good event sets.
    """
    _configure_logging(log_level)
    cfg = load_config(config)
    ensure_database_dir(cfg.accumulator.database)
    asyncio.run(_replay_evtx_file(cfg, file))


async def _replay_evtx_file(cfg: Config, file: Path) -> None:
    from . import evtx_replay

    classifier = Classifier(
        endpoint=cfg.classifier.endpoint,
        model=cfg.classifier.model,
        timeout_seconds=cfg.classifier.timeout_seconds,
        cache_size=cfg.classifier.cache_size,
        confidence_floor=cfg.classifier.confidence_floor,
        max_body_chars=cfg.classifier.max_body_chars,
    )
    accumulator = Accumulator(
        database=cfg.accumulator.database,
        window_seconds=cfg.accumulator.window_seconds,
        max_disk_percent=cfg.accumulator.max_disk_percent,
        min_size_bytes=cfg.accumulator.min_size_bytes,
        max_size_bytes=cfg.accumulator.max_size_bytes,
        retention_check_interval=cfg.accumulator.retention_check_interval,
    )
    started = time.monotonic()
    parsed_count = 0
    try:
        try:
            events_iter = evtx_replay.iter_events(file)
        except RuntimeError as exc:
            typer.echo(f"Error: {exc}", err=True)
            raise typer.Exit(code=1) from exc
        for event in events_iter:
            classification = await classifier.classify(event)
            accumulator.record(event, classification)
            parsed_count += 1
    finally:
        await classifier.aclose()
        accumulator.close()
    elapsed = time.monotonic() - started
    sys.stderr.write(
        f"EVTX replay complete: {parsed_count} records in {elapsed:.2f}s "
        f"({parsed_count / elapsed:.0f} records/sec)\n"
    )


@app.command(name="refresh-fx")
def refresh_fx(
    config: Path = typer.Option(
        Path("config/harbinger.yaml"),
        "--config",
        "-c",
        help="Path to YAML config file. Defaults are used if the file is missing.",
    ),
) -> None:
    """Force a fresh fetch of FX rates from the configured provider.

    Default provider is Frankfurter (https://www.frankfurter.app) — free,
    no API key required, ECB-sourced. The operator's
    ``pricing.currency_conversions`` map in the YAML config always wins;
    this command populates the fallback cache for currencies that the
    operator hasn't explicitly pinned.

    Writes ``data/fx-cache.json`` (path configurable via
    ``pricing.fx_cache_path``). Subsequent ``harbinger report`` invocations
    within ``pricing.fx_ttl_seconds`` reuse the cache without re-hitting
    the API.
    """
    _configure_logging()
    cfg = load_config(config)
    fx.reset()
    fx.configure(
        cache_path=cfg.pricing.fx_cache_path,
        ttl_seconds=cfg.pricing.fx_ttl_seconds,
        offline=False,  # explicit refresh bypasses the offline knob
        base=cfg.pricing.fx_base,
        api_url=cfg.pricing.fx_api_url,
    )
    rates = fx.update_cache()
    if not rates:
        typer.echo(
            "Error: FX refresh returned no rates. Check network connectivity "
            "and that the configured fx_api_url is reachable.",
            err=True,
        )
        raise typer.Exit(code=1)
    typer.echo(f"FX rates refreshed (base={fx.BASE}, as_of={fx.AS_OF}):")
    # Show a sensible default set first (the currencies most operators care about),
    # then the rest sorted alphabetically. Keeps the output scan-able without
    # truncating the long tail of less-common currencies.
    common = ["GBP", "EUR", "JPY", "AUD", "CAD", "CHF"]
    shown: set[str] = set()
    for currency in common:
        if currency in rates:
            typer.echo(f"  {currency}: {rates[currency]:.4f}")
            shown.add(currency)
    others = sorted(c for c in rates if c not in shown)
    if others:
        rest_summary = ", ".join(f"{c}={rates[c]:.4f}" for c in others)
        typer.echo(f"  (+ {len(others)} others: {rest_summary})")


@app.command()
def version() -> None:
    """Print the Harbinger version."""
    typer.echo(__version__)


if __name__ == "__main__":
    app()
