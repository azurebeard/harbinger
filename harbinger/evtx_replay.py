"""Windows Event Log (.evtx) file replay support.

v0.9.0. Optional feature: ``python-evtx`` is imported lazily so the
runtime pipeline does not depend on it. Operators install via:

    pip install "harbinger[evtx]"

``harbinger replay-evtx <file>`` iterates records from a binary .evtx
file, converts each to a ``SyslogEvent`` (with ``windows`` populated
from the Windows Event XML), and pushes through the same classifier
+ accumulator pipeline used by syslog ingestion. Useful for:

  - Profiling historic Windows event captures from forensic
    investigations.
  - Sizing exercises against archived data without setting up a live
    Windows forwarder.
  - Classifier tuning against known-good event sets.

The parser reads the standard Windows Event XML namespace; both
forensic-tool exports and live ``Windows Event Forwarding`` captures
write this shape.
"""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from pathlib import Path

from .parser import SyslogEvent
from .windows import WindowsEvent

log = logging.getLogger(__name__)


# Windows Event XML namespace per Microsoft schema.
_NS = "{http://schemas.microsoft.com/win/2004/08/events/event}"


# Windows Event Level → syslog severity mapping. Windows uses a small
# numeric scale; we fold it onto the syslog severity set so the existing
# ``severity_histogram`` in the report stays meaningful for mixed
# Linux+Windows deployments.
_LEVEL_TO_SEVERITY = {
    0: "informational",  # LogAlways
    1: "critical",
    2: "error",
    3: "warning",
    4: "informational",
    5: "debug",
}

# Human-readable Windows Level names for the WindowsEvent.level field.
_LEVEL_LABELS = {
    0: "LogAlways",
    1: "Critical",
    2: "Error",
    3: "Warning",
    4: "Information",
    5: "Verbose",
}


def _require_evtx() -> object:
    """Lazy-import python-evtx. Raises RuntimeError with install instructions on miss."""
    try:
        import Evtx.Evtx as _Evtx  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "python-evtx is required for `harbinger replay-evtx`. "
            'Install with: pip install "harbinger[evtx]"'
        ) from exc
    return _Evtx


def iter_events(file_path: Path) -> Iterator[SyslogEvent]:
    """Yield one ``SyslogEvent`` per record in an .evtx file.

    Each record's Windows Event XML is parsed into a ``WindowsEvent``
    that decorates the ``SyslogEvent``. Records whose XML fails to
    parse are still yielded — flagged with ``unknown_format`` — so
    nothing is silently dropped from a capture.
    """
    EvtxModule = _require_evtx()
    with EvtxModule.Evtx(str(file_path)) as evtx:
        for record in evtx.records():
            try:
                xml_str = record.xml()
            except Exception as exc:  # noqa: BLE001 — python-evtx raises a variety here
                log.warning("evtx: failed to extract XML from record: %s", exc)
                continue
            yield xml_to_syslog_event(xml_str)


def xml_to_syslog_event(xml_str: str) -> SyslogEvent:
    """Parse one Windows Event XML record into a SyslogEvent.

    Public for tests. The function is total — malformed XML yields a
    SyslogEvent with ``rfc="unknown"`` and the ``unknown_format`` flag,
    so the replay-evtx pipeline never crashes on a corrupt record.
    """
    try:
        root = ET.fromstring(xml_str)
    except ET.ParseError as exc:
        log.warning("evtx: malformed XML record (%s); recording as unknown", exc)
        return SyslogEvent(
            raw=xml_str,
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
            message=xml_str[:500] if xml_str else "",
            flags=["unknown_format"],
            windows=None,
        )

    system = root.find(f"{_NS}System")
    event_data_el = root.find(f"{_NS}EventData")

    event_id = _child_text_int(system, "EventID")
    channel = _child_text(system, "Channel")
    computer = _child_text(system, "Computer")
    provider = _child_attr(system, "Provider", "Name")
    level_int = _child_text_int(system, "Level")
    task = _child_text(system, "Task")

    severity = (
        _LEVEL_TO_SEVERITY.get(level_int, "informational")
        if level_int is not None
        else "informational"
    )
    level_label = _LEVEL_LABELS.get(level_int) if level_int is not None else None

    # EventData: <Data Name="X">value</Data> elements → {"X": "value"}.
    # Some events use anonymous <Data>...</Data> (no Name attribute) — we
    # number those as "Data1", "Data2" etc. so they're addressable.
    event_data: dict[str, str] = {}
    if event_data_el is not None:
        anon_idx = 1
        for data in event_data_el.findall(f"{_NS}Data"):
            value = data.text or ""
            name = data.attrib.get("Name")
            if name:
                event_data[name] = value
            else:
                event_data[f"Data{anon_idx}"] = value
                anon_idx += 1

    windows = WindowsEvent(
        event_id=event_id,
        channel=channel,
        provider=provider,
        level=level_label,
        task=task,
        event_data=event_data or None,
    )

    return SyslogEvent(
        raw=xml_str,
        rfc="evtx",
        pri=None,
        facility=None,
        severity=severity,
        timestamp=None,
        hostname=computer,
        app_name=provider,
        proc_id=None,
        msg_id=str(event_id) if event_id is not None else None,
        structured_data=None,
        message=xml_str,
        flags=[],
        windows=windows,
    )


# --- helpers ---------------------------------------------------------------


def _child_text(parent: ET.Element | None, child_tag: str) -> str | None:
    if parent is None:
        return None
    el = parent.find(f"{_NS}{child_tag}")
    if el is None or el.text is None:
        return None
    text = el.text.strip()
    return text or None


def _child_text_int(parent: ET.Element | None, child_tag: str) -> int | None:
    val = _child_text(parent, child_tag)
    if val is None:
        return None
    try:
        return int(val)
    except (ValueError, TypeError):
        return None


def _child_attr(
    parent: ET.Element | None, child_tag: str, attr_name: str
) -> str | None:
    if parent is None:
        return None
    el = parent.find(f"{_NS}{child_tag}")
    if el is None:
        return None
    return el.attrib.get(attr_name) or None
