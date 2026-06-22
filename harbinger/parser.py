"""RFC 3164 and RFC 5424 syslog parser.

Both RFCs encode priority as ``<PRI>`` where ``PRI = facility * 8 + severity``.
RFC 3164 (BSD syslog) follows ``<PRI>TIMESTAMP HOSTNAME TAG: MESSAGE``;
RFC 5424 follows ``<PRI>VERSION TIMESTAMP HOSTNAME APP-NAME PROCID MSGID SD MSG``.

v0.3 changes:

  - ``structured_data`` is now a typed ``dict[str, dict[str, str]]`` mapping
    SD-ID to a key/value parameter map. The previous ``str`` form was a raw
    pass-through; consumers that wanted any of the values had to re-parse it.
  - ``flags`` accumulates parser-side anomaly markers
    (``missing_priority``, ``unknown_format``, ``future_timestamp``,
    ``oversized_message``, ``malformed_structured_data``). Surfaced on the
    event for downstream filtering; not yet aggregated in the profile report.

Parsing is best-effort: malformed input falls through to ``rfc="unknown"``
with the original line preserved in ``message`` so nothing is silently dropped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .windows import WindowsEvent, try_extract as try_extract_windows

SEVERITY: dict[int, str] = {
    0: "emergency",
    1: "alert",
    2: "critical",
    3: "error",
    4: "warning",
    5: "notice",
    6: "informational",
    7: "debug",
}

FACILITY: dict[int, str] = {
    0: "kern",
    1: "user",
    2: "mail",
    3: "daemon",
    4: "auth",
    5: "syslog",
    6: "lpr",
    7: "news",
    8: "uucp",
    9: "cron",
    10: "authpriv",
    11: "ftp",
    12: "ntp",
    13: "audit",
    14: "console",
    15: "solaris-cron",
    16: "local0",
    17: "local1",
    18: "local2",
    19: "local3",
    20: "local4",
    21: "local5",
    22: "local6",
    23: "local7",
}


@dataclass
class SyslogEvent:
    raw: str
    rfc: str  # "3164" | "5424" | "unknown"
    pri: int | None
    facility: str | None
    severity: str | None
    timestamp: datetime | None
    hostname: str | None
    app_name: str | None
    proc_id: str | None
    msg_id: str | None
    structured_data: dict[str, dict[str, str]] | None
    message: str
    flags: list[str] = field(default_factory=list)
    # v0.9.0: Windows event semantics extracted from JSON-over-syslog
    # payloads emitted by NXLog, Winlogbeat, and compatible Windows-side
    # forwarders. ``None`` for non-Windows traffic — the existing v0.8.x
    # behaviour is unchanged for every event whose message body doesn't
    # contain a JSON object with Windows-event keys.
    windows: WindowsEvent | None = None


# Threshold for the "future_timestamp" flag — clock skew of more than five
# minutes is the canonical Kerberos / TLS / sane-system bound.
_FUTURE_TS_TOLERANCE = timedelta(minutes=5)

# Threshold for the "oversized_message" flag. RFC 5424 §6.1 requires
# transports to support up to 480 bytes and recommends 2048; 8 KiB is the
# de-facto practical ceiling we flag above.
_OVERSIZED_MSG_BYTES = 8192


_PRI_RE = re.compile(r"^<(\d{1,3})>")

# RFC 5424: <PRI>VERSION SP TIMESTAMP SP HOSTNAME SP APP-NAME SP PROCID SP MSGID SP SD [SP MSG]
# We capture up to MSGID with the regex, then parse SD + MSG manually so
# the escape-aware logic in _split_sd_and_msg can handle ``\]`` inside
# PARAM-VALUE per RFC 5424 §6.3.3.
_RFC5424_RE = re.compile(
    r"^<(?P<pri>\d{1,3})>(?P<version>\d+)\s+"
    r"(?P<ts>\S+)\s+"
    r"(?P<host>\S+)\s+"
    r"(?P<app>\S+)\s+"
    r"(?P<procid>\S+)\s+"
    r"(?P<msgid>\S+)\s+"
    r"(?P<rest>.*)$"
)

# RFC 3164: <PRI>TIMESTAMP SP HOSTNAME SP MSG
# TIMESTAMP is "Mmm DD HH:MM:SS" (day may be space-padded).
_RFC3164_RE = re.compile(
    r"^<(?P<pri>\d{1,3})>"
    r"(?P<ts>[A-Z][a-z]{2}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2})\s+"
    r"(?P<host>\S+)\s+"
    r"(?P<msg>.*)$"
)

# RFC 3164 §4.1.3 TAG extraction. The TAG is up to 32 alphanumeric characters
# (we allow the common extensions `_./-` seen on real systems), optionally
# followed by `[PID]`, terminated by `:` and a separator. Anything else leaves
# both fields as None. v0.6.4: previously the entire MSG was passed through
# with no TAG extraction, so `app_name` was always None for RFC 3164 events,
# which broke the listener-level `drop_programnames` filter for non-5424
# traffic and forced the classifier cache to coalesce all programs from one
# host into the same bucket.
_RFC3164_TAG_RE = re.compile(
    r"^(?P<tag>[A-Za-z0-9][A-Za-z0-9_./-]{0,31})"
    r"(?:\[(?P<pid>[^\]\s]{1,32})\])?"
    r":(?:\s|$)"
)


def parse(line: str) -> SyslogEvent:
    """Parse a single syslog line and return a SyslogEvent.

    Never raises on malformed input — falls through to ``rfc="unknown"``.
    Anomaly markers populate ``event.flags`` (see module docstring).
    """
    raw = line.rstrip("\r\n")
    flags: list[str] = []

    pri_match = _PRI_RE.match(raw)
    if not pri_match:
        flags.append("missing_priority")
        message = raw
        if len(message.encode("utf-8")) > _OVERSIZED_MSG_BYTES:
            flags.append("oversized_message")
        return SyslogEvent(
            raw=raw,
            rfc="unknown",
            pri=None,
            facility=None,
            severity=None,
            timestamp=None,
            hostname=None,
            app_name=None,
            proc_id=None,
            msg_id=None,
            structured_data=None,
            message=message,
            flags=flags,
        )

    pri = int(pri_match.group(1))
    facility = FACILITY.get(pri >> 3)
    severity = SEVERITY.get(pri & 0x07)

    m5 = _RFC5424_RE.match(raw)
    if m5:
        timestamp = _parse_5424_ts(m5["ts"])
        sd: dict[str, dict[str, str]] | None
        rest = m5["rest"] or ""
        if rest.startswith("-"):
            sd = None
            message = rest[1:].lstrip()
        elif rest.startswith("["):
            sd_text, message_after_sd = _split_sd_and_msg(rest)
            if sd_text is None:
                # Unterminated SD-ELEMENT — flag and treat the whole rest as message.
                sd = None
                flags.append("malformed_structured_data")
                message = rest
            else:
                sd = _parse_structured_data(sd_text)
                if sd is None:
                    flags.append("malformed_structured_data")
                message = message_after_sd
        else:
            # No SD-ELEMENT, no nilvalue — well-formed senders shouldn't do
            # this. Treat the whole rest as the message and don't flag.
            sd = None
            message = rest
        _flag_timestamp(timestamp, flags, rfc="5424")
        _flag_oversized(message, flags)
        return SyslogEvent(
            raw=raw,
            rfc="5424",
            pri=pri,
            facility=facility,
            severity=severity,
            timestamp=timestamp,
            hostname=_nilable(m5["host"]),
            app_name=_nilable(m5["app"]),
            proc_id=_nilable(m5["procid"]),
            msg_id=_nilable(m5["msgid"]),
            structured_data=sd,
            message=message,
            flags=flags,
            windows=try_extract_windows(message),
        )

    m3 = _RFC3164_RE.match(raw)
    if m3:
        timestamp = _parse_3164_ts(m3["ts"])
        message = m3["msg"]
        app_name, proc_id = _split_3164_tag(message)
        _flag_timestamp(timestamp, flags, rfc="3164")
        _flag_oversized(message, flags)
        return SyslogEvent(
            raw=raw,
            rfc="3164",
            pri=pri,
            facility=facility,
            severity=severity,
            timestamp=timestamp,
            hostname=m3["host"],
            app_name=app_name,
            proc_id=proc_id,
            msg_id=None,
            structured_data=None,
            message=message,
            flags=flags,
            windows=try_extract_windows(message),
        )

    flags.append("unknown_format")
    message = raw[pri_match.end() :]
    _flag_oversized(message, flags)
    return SyslogEvent(
        raw=raw,
        rfc="unknown",
        pri=pri,
        facility=facility,
        severity=severity,
        timestamp=None,
        hostname=None,
        app_name=None,
        proc_id=None,
        msg_id=None,
        structured_data=None,
        message=message,
        flags=flags,
    )


def _flag_timestamp(ts: datetime | None, flags: list[str], *, rfc: str) -> None:
    if ts is None:
        return
    # RFC 3164 timestamps lack a year, so we guess the current one. That
    # produces spurious "future" readings in the second half of the year
    # for events from earlier in the year, and vice versa. Only flag
    # future_timestamp on RFC 5424 events where the timestamp is fully
    # specified.
    if rfc != "5424":
        return
    now = datetime.now(timezone.utc)
    if ts > now + _FUTURE_TS_TOLERANCE:
        flags.append("future_timestamp")


def _flag_oversized(message: str, flags: list[str]) -> None:
    if len(message.encode("utf-8")) > _OVERSIZED_MSG_BYTES:
        flags.append("oversized_message")


def _parse_structured_data(sd_text: str) -> dict[str, dict[str, str]] | None:
    """Parse RFC 5424 STRUCTURED-DATA into ``{sdid: {key: value}}``.

    Returns ``None`` for unparseable input so the caller can flag it. Tolerates
    the canonical ``\\"`` ``\\]`` ``\\\\`` escapes inside PARAM-VALUE per §6.3.3.
    """
    blocks = _split_sd_blocks(sd_text)
    if not blocks:
        return None
    out: dict[str, dict[str, str]] = {}
    for block in blocks:
        sdid, params = _parse_sd_block(block)
        if sdid is None:
            continue
        out[sdid] = params
    return out or None


def _split_sd_and_msg(rest: str) -> tuple[str | None, str]:
    """Find the end of one or more ``[...]`` SD-ELEMENTs and split off the MSG.

    Returns ``(sd_text, msg)`` or ``(None, "")`` if the SD section is
    unterminated. ``sd_text`` includes all the brackets concatenated;
    callers feed it back through :func:`_parse_structured_data`.
    """
    if not rest.startswith("["):
        return None, rest
    n = len(rest)
    end = 0  # exclusive index where the last SD-ELEMENT closed
    i = 0
    while i < n:
        if rest[i] != "[":
            break
        # Walk to the matching ']' respecting quotes and backslash-escapes.
        j = i + 1
        in_quotes = False
        closed = False
        while j < n:
            c = rest[j]
            if c == "\\" and j + 1 < n:
                j += 2
                continue
            if c == '"':
                in_quotes = not in_quotes
                j += 1
                continue
            if c == "]" and not in_quotes:
                closed = True
                end = j + 1
                i = j + 1
                break
            j += 1
        if not closed:
            return None, ""
    sd_text = rest[:end]
    msg = rest[end:].lstrip()
    return sd_text, msg


def _split_sd_blocks(sd: str) -> list[str]:
    """Split ``[a key=...][b key=...]`` into the inner block strings."""
    blocks: list[str] = []
    i = 0
    n = len(sd)
    while i < n:
        if sd[i] != "[":
            i += 1
            continue
        j = i + 1
        in_quotes = False
        closed = False
        while j < n:
            c = sd[j]
            if c == "\\" and j + 1 < n:
                j += 2
                continue
            if c == '"':
                in_quotes = not in_quotes
                j += 1
                continue
            if c == "]" and not in_quotes:
                blocks.append(sd[i + 1 : j])
                i = j + 1
                closed = True
                break
            j += 1
        if not closed:
            return blocks  # unterminated SD-ELEMENT — give up rather than guess
    return blocks


_SD_PARAM_RE = re.compile(r'([A-Za-z_][\w\-.]*)="((?:[^"\\]|\\.)*)"')


def _parse_sd_block(block: str) -> tuple[str | None, dict[str, str]]:
    m = re.match(r"\s*(\S+)", block)
    if not m:
        return None, {}
    sdid = m.group(1)
    params: dict[str, str] = {}
    for pm in _SD_PARAM_RE.finditer(block, m.end()):
        key = pm.group(1)
        value = pm.group(2)
        # RFC 5424 §6.3.3: escape sequences \\, \], \"
        value = value.replace('\\"', '"').replace("\\]", "]").replace("\\\\", "\\")
        params[key] = value
    return sdid, params


def _nilable(value: str) -> str | None:
    return None if value == "-" else value


def _split_3164_tag(message: str) -> tuple[str | None, str | None]:
    """Extract the RFC 3164 TAG (and optional PID) from the start of a message.

    Returns ``(tag, pid)``. The original ``message`` is unchanged — callers
    keep it as-is so the field continues to contain the full ``TAG[PID]: ...``
    text per the existing v0.1–v0.6 contract. Returns ``(None, None)`` when
    no recognisable tag is present (e.g. kernel messages without a TAG, or
    senders that omit the colon).
    """
    m = _RFC3164_TAG_RE.match(message)
    if not m:
        return None, None
    return m["tag"], m["pid"]


def _parse_5424_ts(value: str) -> datetime | None:
    if value == "-":
        return None
    try:
        # fromisoformat in 3.11+ accepts trailing 'Z' but normalising is cheap insurance.
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _parse_3164_ts(value: str) -> datetime | None:
    # RFC 3164 omits the year. Assume current UTC year — close enough for profiling
    # over a short capture window. Around year boundaries this is best-effort.
    try:
        now = datetime.now(timezone.utc)
        compact = re.sub(r"\s+", " ", value).strip()
        parsed = datetime.strptime(f"{now.year} {compact}", "%Y %b %d %H:%M:%S")
        return parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        return None
