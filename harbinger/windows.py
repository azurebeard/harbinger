"""Windows event semantics on top of syslog.

NXLog and Winlogbeat (and similar Windows-side forwarders) emit Windows
events into the existing syslog transport with the original event fields
preserved as a JSON object embedded in the message body. This module
detects that pattern and extracts the Windows-specific fields into a
``WindowsEvent`` struct that decorates the parsed ``SyslogEvent``.

v0.9.0 recognises two source-format shapes:

  - NXLog's ``to_json()`` output (the default of ``om_udp`` /
    ``om_tcp`` modules combined with ``$raw_event = to_json();``):
    keys include ``EventID``, ``Channel``, ``SourceName``, ``Task``,
    ``Severity``, ``EventData`` (a nested dict).

  - Winlogbeat / Elastic Common Schema dot-notation:
    ``event.code``, ``winlog.channel``, ``event.provider``,
    ``log.level``, ``winlog.event_data.*``.

The classifier sees a WindowsEvent-decorated SyslogEvent in its prompt
context (when present). The reporter aggregates per-source breakdowns
of event_id / channel / provider into the v0.4 schema.

Detection is best-effort and silent on failure — non-Windows syslog
keeps working exactly as it did in v0.8.x.
"""

from __future__ import annotations

import json
from dataclasses import dataclass


@dataclass
class WindowsEvent:
    """Windows event fields extracted from a JSON-over-syslog payload.

    All fields are optional — different forwarders surface different
    subsets. ``event_id`` and ``channel`` are the canonical signature:
    a record without either is not treated as a Windows event.
    """

    event_id: int | None
    channel: str | None
    provider: str | None
    level: str | None
    task: str | None
    # EventData / winlog.event_data flattened to a string→string map.
    # Values that aren't strings in the source (numbers, nested dicts)
    # are coerced to JSON-string form so downstream consumers (reporter,
    # classifier prompt) always see strings.
    event_data: dict[str, str] | None


def try_extract(message: str) -> WindowsEvent | None:
    """If ``message`` contains a JSON object with Windows-event keys, return a WindowsEvent.

    Returns ``None`` when no JSON is present, the JSON doesn't parse,
    the JSON isn't an object, or it doesn't carry the Windows-event
    signature (``EventID`` or ``Channel``). Silent on all failure
    modes — Phase-1 contract is "Windows support is observe-only and
    free for non-Windows traffic."
    """
    if not message or "{" not in message:
        return None
    candidate = _find_json_object(message)
    if candidate is None:
        return None
    try:
        obj = json.loads(candidate)
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(obj, dict):
        return None
    return _from_json_dict(obj)


# --- internals --------------------------------------------------------------


def _find_json_object(message: str) -> str | None:
    """Locate the first balanced ``{...}`` JSON-object substring.

    Walks character-by-character tracking brace depth, respecting
    double-quoted strings and backslash escapes per JSON syntax. No
    regex (avoids catastrophic backtracking on adversarial input).
    Bounded by ``len(message)`` — O(n) on the message length.
    """
    start = message.find("{")
    if start == -1:
        return None
    depth = 0
    in_string = False
    escape = False
    for i in range(start, len(message)):
        c = message[i]
        if escape:
            escape = False
            continue
        if c == "\\":
            escape = True
            continue
        if c == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return message[start : i + 1]
    return None


def _from_json_dict(obj: dict) -> WindowsEvent | None:
    """Build a WindowsEvent from a parsed JSON dict, recognising NXLog or Winlogbeat keys.

    Returns ``None`` if the dict lacks both ``EventID`` and ``Channel``
    (and their Winlogbeat equivalents) — that's the signature we use
    to confirm "this is a Windows event," distinguishing from generic
    JSON-in-syslog (e.g. an application's structured log).
    """
    event_id = _pick_int(obj, "EventID", "event.code")
    channel = _pick_str(obj, "Channel", "winlog.channel")
    if event_id is None and channel is None:
        return None

    provider = _pick_str(obj, "SourceName", "ProviderName", "event.provider")
    level = _pick_str(obj, "Severity", "Keywords", "log.level")
    task = _pick_str(obj, "Task", "winlog.task")
    event_data = _extract_event_data(obj)

    return WindowsEvent(
        event_id=event_id,
        channel=channel,
        provider=provider,
        level=level,
        task=task,
        event_data=event_data,
    )


def _walk(obj: object, key: str) -> object:
    """Walk dot-notation: ``"a.b.c"`` → ``obj["a"]["b"]["c"]``. None on any miss.

    Used to flatten Winlogbeat / ECS dotted paths (``event.code``,
    ``winlog.channel``) into a single dict lookup interface.
    """
    cur = obj
    for part in key.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
        if cur is None:
            return None
    return cur


def _pick_int(obj: dict, *keys: str) -> int | None:
    """Return the first int value found under ``keys``, or None.

    Accepts native ints and numeric strings (NXLog sometimes serialises
    EventID as ``"4624"``). Rejects bools — ``True`` is ``int`` in
    Python and would otherwise sneak through as 1.
    """
    for key in keys:
        value = _walk(obj, key)
        if isinstance(value, bool):
            continue
        if isinstance(value, int):
            return value
        if isinstance(value, str) and value.strip().lstrip("-").isdigit():
            return int(value.strip())
    return None


def _pick_str(obj: dict, *keys: str) -> str | None:
    """Return the first non-empty string value found under ``keys``, or None."""
    for key in keys:
        value = _walk(obj, key)
        if isinstance(value, str) and value:
            return value
    return None


def _extract_event_data(obj: dict) -> dict[str, str] | None:
    """Pull EventData / winlog.event_data and coerce all values to strings.

    NXLog stores it as ``EventData: {key: value}`` at the top level.
    Winlogbeat stores it as ``winlog.event_data.{key: value}``. Both
    are flattened to a string→string map for downstream consumption.
    Non-string values are JSON-serialised so the downstream sees a
    string consistently; if even that fails we fall back to ``str()``.
    """
    raw: dict | None = None
    candidate = obj.get("EventData")
    if isinstance(candidate, dict):
        raw = candidate
    else:
        winlog = obj.get("winlog")
        if isinstance(winlog, dict):
            wlog_data = winlog.get("event_data")
            if isinstance(wlog_data, dict):
                raw = wlog_data
    if not raw:
        return None
    out: dict[str, str] = {}
    for k, v in raw.items():
        if not isinstance(k, str):
            continue
        if isinstance(v, str):
            out[k] = v
        else:
            try:
                out[k] = json.dumps(v, default=str)
            except (TypeError, ValueError):
                out[k] = str(v)
    return out or None
