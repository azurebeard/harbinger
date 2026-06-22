"""EVTX replay tests — Windows Event XML parsing (no real .evtx file required).

The XML parsing (``xml_to_syslog_event``) is unit-tested directly with
canonical Windows Event XML strings drawn from real Security / Sysmon /
Defender events. Generating valid binary .evtx files programmatically is
impractical (the format is complex and python-evtx is a reader, not a
writer); end-to-end .evtx replay is left to operator validation per
``docs/windows-events.md``.

A CLI integration smoke test exercises the missing-dependency path
(operator invokes ``replay-evtx`` without ``python-evtx`` installed)
by monkey-patching the lazy importer.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from harbinger import evtx_replay
from harbinger.evtx_replay import xml_to_syslog_event


# --- Helpers --------------------------------------------------------------


def _evtx_xml(system_inner: str, event_data_inner: str = "") -> str:
    """Wrap System + EventData fragments in the standard Windows Event envelope."""
    event_data_block = f"<EventData>{event_data_inner}</EventData>" if event_data_inner else ""
    return (
        '<Event xmlns="http://schemas.microsoft.com/win/2004/08/events/event">'
        f"<System>{system_inner}</System>"
        f"{event_data_block}"
        "</Event>"
    )


# --- Canonical Windows event shapes ---------------------------------------


def test_security_4624_logon_extracts_all_windows_fields():
    """Successful logon — the densest-signal Security event."""
    xml = _evtx_xml(
        system_inner=(
            '<Provider Name="Microsoft-Windows-Security-Auditing" '
            'Guid="{54849625-5478-4994-A5BA-3E3B0328C30D}"/>'
            "<EventID>4624</EventID>"
            "<Version>2</Version>"
            "<Level>0</Level>"
            "<Task>12544</Task>"
            "<Channel>Security</Channel>"
            "<Computer>dc01.corp.local</Computer>"
            "<EventRecordID>12345</EventRecordID>"
        ),
        event_data_inner=(
            '<Data Name="TargetUserName">svc-backup</Data>'
            '<Data Name="LogonType">3</Data>'
            '<Data Name="IpAddress">10.0.0.42</Data>'
        ),
    )
    ev = xml_to_syslog_event(xml)
    assert ev.rfc == "evtx"
    assert ev.hostname == "dc01.corp.local"
    assert ev.app_name == "Microsoft-Windows-Security-Auditing"
    assert ev.msg_id == "4624"
    assert ev.windows is not None
    assert ev.windows.event_id == 4624
    assert ev.windows.channel == "Security"
    assert ev.windows.provider == "Microsoft-Windows-Security-Auditing"
    assert ev.windows.task == "12544"
    assert ev.windows.level == "LogAlways"
    assert ev.windows.event_data == {
        "TargetUserName": "svc-backup",
        "LogonType": "3",
        "IpAddress": "10.0.0.42",
    }


def test_sysmon_1_process_create():
    """Sysmon process create — high-signal endpoint telemetry."""
    xml = _evtx_xml(
        system_inner=(
            '<Provider Name="Microsoft-Windows-Sysmon"/>'
            "<EventID>1</EventID>"
            "<Level>4</Level>"
            "<Channel>Microsoft-Windows-Sysmon/Operational</Channel>"
            "<Computer>workstation-42</Computer>"
        ),
        event_data_inner=(
            '<Data Name="Image">C:\\Windows\\System32\\cmd.exe</Data>'
            '<Data Name="CommandLine">cmd.exe /c whoami</Data>'
            '<Data Name="ParentImage">C:\\Windows\\explorer.exe</Data>'
        ),
    )
    ev = xml_to_syslog_event(xml)
    assert ev.windows.event_id == 1
    assert "Sysmon" in ev.windows.channel
    assert ev.windows.event_data["CommandLine"] == "cmd.exe /c whoami"
    # Level 4 → Information → syslog "informational"
    assert ev.severity == "informational"


def test_defender_1116_malware_detected():
    """Defender malware detection — high-signal threat."""
    xml = _evtx_xml(
        system_inner=(
            '<Provider Name="Microsoft-Windows-Windows Defender"/>'
            "<EventID>1116</EventID>"
            "<Level>3</Level>"  # Warning → syslog warning
            "<Channel>Microsoft-Windows-Windows Defender/Operational</Channel>"
            "<Computer>endpoint01</Computer>"
        ),
        event_data_inner=(
            '<Data Name="ThreatName">Trojan:Win32/Wacatac.B!ml</Data>'
            '<Data Name="ProcessName">C:\\temp\\suspect.exe</Data>'
        ),
    )
    ev = xml_to_syslog_event(xml)
    assert ev.windows.event_id == 1116
    assert "Defender" in ev.windows.channel
    assert ev.severity == "warning"
    assert "Trojan" in ev.windows.event_data["ThreatName"]


def test_critical_level_maps_to_syslog_critical():
    xml = _evtx_xml('<EventID>41</EventID><Level>1</Level><Channel>System</Channel>')
    ev = xml_to_syslog_event(xml)
    assert ev.severity == "critical"
    assert ev.windows.level == "Critical"


def test_error_level_maps_to_syslog_error():
    xml = _evtx_xml('<EventID>1000</EventID><Level>2</Level><Channel>Application</Channel>')
    ev = xml_to_syslog_event(xml)
    assert ev.severity == "error"
    assert ev.windows.level == "Error"


def test_verbose_level_maps_to_syslog_debug():
    xml = _evtx_xml('<EventID>9999</EventID><Level>5</Level><Channel>Application</Channel>')
    ev = xml_to_syslog_event(xml)
    assert ev.severity == "debug"
    assert ev.windows.level == "Verbose"


# --- Edge cases -----------------------------------------------------------


def test_anonymous_event_data_gets_numbered_keys():
    """Some events use <Data>value</Data> without a Name attribute (legacy events)."""
    xml = _evtx_xml(
        system_inner='<EventID>528</EventID><Channel>Security</Channel>',
        event_data_inner=(
            "<Data>first</Data>"
            "<Data>second</Data>"
            "<Data>third</Data>"
        ),
    )
    ev = xml_to_syslog_event(xml)
    assert ev.windows.event_data == {"Data1": "first", "Data2": "second", "Data3": "third"}


def test_mixed_named_and_anonymous_event_data():
    xml = _evtx_xml(
        system_inner='<EventID>1</EventID><Channel>System</Channel>',
        event_data_inner=(
            '<Data Name="Named">named-value</Data>'
            "<Data>anon-value</Data>"
        ),
    )
    ev = xml_to_syslog_event(xml)
    assert ev.windows.event_data == {"Named": "named-value", "Data1": "anon-value"}


def test_missing_event_data_block():
    """A record with no <EventData> block — common for many System events."""
    xml = _evtx_xml('<EventID>6005</EventID><Channel>System</Channel>')
    ev = xml_to_syslog_event(xml)
    assert ev.windows.event_id == 6005
    assert ev.windows.event_data is None


def test_missing_provider_name_attribute():
    """Some test/forensic exports omit the Provider Name."""
    xml = _evtx_xml('<Provider/><EventID>1</EventID><Channel>Application</Channel>')
    ev = xml_to_syslog_event(xml)
    assert ev.windows.provider is None
    assert ev.windows.event_id == 1


def test_invalid_event_id_falls_back_to_none():
    """Non-numeric EventID (corrupt export) leaves event_id as None."""
    xml = _evtx_xml('<EventID>not-a-number</EventID><Channel>Security</Channel>')
    ev = xml_to_syslog_event(xml)
    assert ev.windows.event_id is None
    assert ev.windows.channel == "Security"
    # msg_id mirrors event_id; both gone.
    assert ev.msg_id is None


def test_malformed_xml_yields_unknown_format_flag():
    """Corrupt XML doesn't crash — yields a SyslogEvent flagged unknown_format."""
    ev = xml_to_syslog_event("<Event not really xml")
    assert ev.rfc == "unknown"
    assert "unknown_format" in ev.flags
    assert ev.windows is None


def test_empty_string_yields_unknown_format():
    ev = xml_to_syslog_event("")
    assert ev.rfc == "unknown"
    assert "unknown_format" in ev.flags


# --- iter_events dependency-loading -------------------------------------


def test_require_evtx_raises_helpful_error_when_missing(monkeypatch):
    """If python-evtx is not installed, surface install instructions, not ImportError."""
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "Evtx.Evtx":
            raise ImportError("no module named Evtx")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)

    # Re-importing the symbol via the module's lazy path is what the CLI does.
    with pytest.raises(RuntimeError, match='harbinger\\[evtx\\]'):
        evtx_replay._require_evtx()


def test_iter_events_with_no_python_evtx_raises_runtime_error(monkeypatch, tmp_path):
    """iter_events surfaces the dependency-missing error before opening anything."""
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "Evtx.Evtx":
            raise ImportError("no module named Evtx")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)

    # File doesn't need to exist — the dependency check fails before we open it.
    with pytest.raises(RuntimeError, match='harbinger\\[evtx\\]'):
        list(evtx_replay.iter_events(tmp_path / "missing.evtx"))


# --- bytes accounting + classifier integration ----------------------------


def test_byte_count_uses_xml_length():
    """raw is the full XML string; accumulator's byte counting is honest."""
    xml = _evtx_xml('<EventID>4624</EventID><Channel>Security</Channel>')
    ev = xml_to_syslog_event(xml)
    assert ev.raw == xml
    # message mirrors raw so reports can render the full XML if sampled
    assert ev.message == xml


def test_classifier_receives_windows_summary_for_evtx_event():
    """build_messages substitutes the compact Windows summary — proves end-to-end wiring."""
    from harbinger.prompts import build_messages

    xml = _evtx_xml(
        system_inner=(
            '<Provider Name="Microsoft-Windows-Security-Auditing"/>'
            '<EventID>4624</EventID><Channel>Security</Channel><Task>12544</Task>'
        ),
        event_data_inner='<Data Name="TargetUserName">svc-backup</Data>',
    )
    ev = xml_to_syslog_event(xml)
    messages = build_messages(ev)
    user_turn = messages[-1]["content"]
    assert user_turn.startswith("Windows event")
    assert "id=4624" in user_turn
    assert "channel=Security" in user_turn
    # The XML blob is NOT in the prompt.
    assert "<Event" not in user_turn
