"""Windows-event extraction from JSON-over-syslog payloads (v0.9.0).

Covers the two source-format shapes Harbinger recognises:
  - NXLog ``to_json()`` (top-level EventID/Channel/SourceName/EventData)
  - Winlogbeat / Elastic Common Schema dot-notation (event.code, winlog.channel, ...)

Plus the negative cases: non-Windows JSON, no JSON, malformed JSON, partial
signatures (must have EventID OR Channel to qualify as Windows).
"""

from __future__ import annotations

import json

from harbinger.parser import parse
from harbinger.windows import WindowsEvent, try_extract


# --- NXLog format ---------------------------------------------------------


NXLOG_SECURITY_4624 = json.dumps({
    "EventTime": "2026-10-11 22:14:15",
    "Hostname": "dc01.corp.local",
    "Keywords": "Audit Success",
    "EventType": "AUDIT_SUCCESS",
    "SeverityValue": 2,
    "Severity": "INFO",
    "EventID": 4624,
    "SourceName": "Microsoft-Windows-Security-Auditing",
    "ProviderGuid": "{54849625-5478-4994-A5BA-3E3B0328C30D}",
    "Task": "Logon",
    "Channel": "Security",
    "Domain": "NT AUTHORITY",
    "AccountName": "SYSTEM",
    "Message": "An account was successfully logged on.",
    "EventData": {
        "SubjectUserSid": "S-1-5-18",
        "SubjectUserName": "SYSTEM",
        "TargetUserName": "svc-backup",
        "LogonType": "3",
        "IpAddress": "10.0.0.42",
    },
})


def test_nxlog_security_event_extracts_fields():
    we = try_extract(NXLOG_SECURITY_4624)
    assert we is not None
    assert we.event_id == 4624
    assert we.channel == "Security"
    assert we.provider == "Microsoft-Windows-Security-Auditing"
    assert we.task == "Logon"
    assert we.level == "INFO"
    assert we.event_data is not None
    assert we.event_data["TargetUserName"] == "svc-backup"
    assert we.event_data["IpAddress"] == "10.0.0.42"


def test_nxlog_via_full_syslog_parse():
    """End-to-end: the parser populates SyslogEvent.windows from an NXLog line."""
    line = f"<14>Oct 11 22:14:15 dc01.corp.local nxlog: {NXLOG_SECURITY_4624}"
    ev = parse(line)
    assert ev.rfc == "3164"
    assert ev.windows is not None
    assert ev.windows.event_id == 4624
    assert ev.windows.channel == "Security"


def test_nxlog_sysmon_process_create():
    payload = json.dumps({
        "EventID": 1,
        "Channel": "Microsoft-Windows-Sysmon/Operational",
        "SourceName": "Microsoft-Windows-Sysmon",
        "Task": "Process Create (rule: ProcessCreate)",
        "Severity": "INFO",
        "EventData": {
            "Image": "C:\\\\Windows\\\\System32\\\\cmd.exe",
            "CommandLine": "cmd.exe /c whoami",
            "ParentImage": "C:\\\\Windows\\\\explorer.exe",
        },
    })
    we = try_extract(payload)
    assert we is not None
    assert we.event_id == 1
    assert "Sysmon" in we.channel
    assert we.event_data["Image"].endswith("cmd.exe")


def test_nxlog_eventid_as_string():
    """NXLog occasionally serialises EventID as a string. Accept it."""
    payload = json.dumps({"EventID": "4624", "Channel": "Security"})
    we = try_extract(payload)
    assert we is not None
    assert we.event_id == 4624


# --- Winlogbeat / ECS dot-notation -----------------------------------------


def test_winlogbeat_ecs_dot_notation():
    payload = json.dumps({
        "@timestamp": "2026-10-11T22:14:15.000Z",
        "event": {
            "code": "4624",
            "provider": "Microsoft-Windows-Security-Auditing",
        },
        "winlog": {
            "channel": "Security",
            "task": "Logon",
            "event_data": {
                "TargetUserName": "svc-backup",
                "LogonType": "3",
            },
        },
        "log": {"level": "information"},
    })
    we = try_extract(payload)
    assert we is not None
    assert we.event_id == 4624
    assert we.channel == "Security"
    assert we.provider == "Microsoft-Windows-Security-Auditing"
    assert we.level == "information"
    assert we.task == "Logon"
    assert we.event_data["TargetUserName"] == "svc-backup"


def test_winlogbeat_via_full_syslog_parse():
    payload = json.dumps({
        "event": {"code": 1116, "provider": "Microsoft-Windows-Windows Defender"},
        "winlog": {"channel": "Microsoft-Windows-Windows Defender/Operational"},
    })
    line = f"<14>Oct 11 22:14:15 endpoint01 winlogbeat: {payload}"
    ev = parse(line)
    assert ev.windows is not None
    assert ev.windows.event_id == 1116
    assert "Defender" in ev.windows.channel


# --- Partial-signature / detection edge cases -----------------------------


def test_event_id_alone_qualifies():
    """EventID present without Channel still treated as Windows event."""
    payload = json.dumps({"EventID": 1, "SourceName": "Microsoft-Windows-Sysmon"})
    we = try_extract(payload)
    assert we is not None
    assert we.event_id == 1
    assert we.channel is None


def test_channel_alone_qualifies():
    """Channel present without EventID still treated as Windows event."""
    payload = json.dumps({"Channel": "Application", "Message": "some app log"})
    we = try_extract(payload)
    assert we is not None
    assert we.channel == "Application"
    assert we.event_id is None


# --- Negative cases -------------------------------------------------------


def test_no_json_returns_none():
    assert try_extract("plain syslog text with no json") is None


def test_empty_message_returns_none():
    assert try_extract("") is None


def test_malformed_json_returns_none():
    """Unbalanced braces / partial JSON yields None silently."""
    assert try_extract("{not really json") is None
    assert try_extract('{"EventID": 4624') is None  # missing closing brace


def test_json_without_windows_signature_returns_none():
    """JSON in syslog but no EventID/Channel keys → not a Windows event."""
    payload = json.dumps({"app": "myservice", "level": "info", "msg": "something"})
    assert try_extract(payload) is None


def test_non_object_json_returns_none():
    """A bare array or scalar JSON doesn't qualify."""
    assert try_extract("[1, 2, 3]") is None
    assert try_extract('"just a string"') is None


def test_eventid_must_be_integer_or_numeric_string():
    """Non-numeric strings, bools, or floats are rejected as EventID."""
    # Bool should be rejected — bool is int in Python, but a True EventID is nonsensical.
    payload = json.dumps({"EventID": True, "Channel": "Security"})
    we = try_extract(payload)
    assert we is not None  # Channel still qualifies as a Windows event
    assert we.event_id is None  # but the bool didn't sneak through

    # Non-numeric string rejected.
    payload = json.dumps({"EventID": "not-a-number", "Channel": "Security"})
    we = try_extract(payload)
    assert we.event_id is None


def test_event_data_coerces_nested_values_to_strings():
    """Non-string EventData values get JSON-serialised so downstream sees strings."""
    payload = json.dumps({
        "EventID": 4624,
        "Channel": "Security",
        "EventData": {
            "LogonType": 3,
            "Nested": {"a": "b"},
            "Flag": True,
        },
    })
    we = try_extract(payload)
    assert we.event_data["LogonType"] == "3"
    assert we.event_data["Nested"] == '{"a": "b"}'
    assert we.event_data["Flag"] == "true"


def test_extra_text_around_json_still_extracts():
    """JSON wrapped in surrounding text (e.g. NXLog `nxlog: {json}`) still parses."""
    payload = (
        'nxlog[1234]: '
        + json.dumps({"EventID": 4624, "Channel": "Security"})
        + ' trailing noise'
    )
    we = try_extract(payload)
    assert we is not None
    assert we.event_id == 4624


def test_brace_inside_string_does_not_confuse_extractor():
    """An embedded literal '}' inside a quoted EventData string must not close the JSON early."""
    payload = json.dumps({
        "EventID": 4624,
        "Channel": "Security",
        "EventData": {
            "CommandLine": "powershell -c \"Get-Item {0}\"",
        },
    })
    we = try_extract(payload)
    assert we is not None
    assert "{0}" in we.event_data["CommandLine"]


# --- WindowsEvent dataclass smoke ----------------------------------------


def test_windows_event_dataclass_construction():
    """Direct construction is a documented public surface."""
    we = WindowsEvent(
        event_id=4625,
        channel="Security",
        provider="Microsoft-Windows-Security-Auditing",
        level="Audit Failure",
        task="Logon",
        event_data={"TargetUserName": "admin"},
    )
    assert we.event_id == 4625
    assert we.event_data["TargetUserName"] == "admin"


def test_non_windows_event_keeps_windows_field_none():
    """SyslogEvent.windows defaults to None for non-Windows traffic — v0.8.x compat."""
    ev = parse("<34>Oct 11 22:14:15 host01 sshd[42]: Failed password for root")
    assert ev.windows is None


# --- Integration: accumulator + reporter -----------------------------------

from datetime import datetime, timezone

from harbinger.accumulator import Accumulator
from harbinger.classifier import Classification
from harbinger.reporter import render


def _ssh_classification() -> Classification:
    return Classification("ssh-auth", "high", "analytics", 0.9)


def _windows_classification() -> Classification:
    return Classification("windows-security-logon", "medium", "analytics", 0.92)


def _nxlog_line(event_id: int, channel: str, provider: str, *, host: str = "dc01") -> str:
    payload = json.dumps({
        "EventID": event_id,
        "Channel": channel,
        "SourceName": provider,
        "EventData": {"User": "svc-backup"},
    })
    return f"<14>Oct 11 22:14:15 {host} nxlog: {payload}"


def test_accumulator_records_windows_histograms():
    """Windows events bump the event_id / channel / provider histograms in the WindowRow."""
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        for _ in range(3):
            ev = parse(_nxlog_line(4624, "Security", "Microsoft-Windows-Security-Auditing"))
            acc.record(ev, _windows_classification())
        acc.record(
            parse(_nxlog_line(4625, "Security", "Microsoft-Windows-Security-Auditing")),
            _windows_classification(),
        )

        rows = list(acc.query_period(1700000000 - 60, 1700000000 + 60))
        assert len(rows) == 1
        row = rows[0]
        assert row.event_count == 4
        assert row.event_id_histogram == {"4624": 3, "4625": 1}
        assert row.channel_histogram == {"Security": 4}
        assert row.provider_histogram == {"Microsoft-Windows-Security-Auditing": 4}
    finally:
        acc.close()


def test_accumulator_leaves_histograms_empty_for_non_windows_events():
    """A pure Linux syslog stream produces empty Windows histograms — no regression."""
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        for _ in range(5):
            acc.record(
                parse("<34>Oct 11 22:14:15 host01 sshd: Failed password for root"),
                _ssh_classification(),
            )
        rows = list(acc.query_period(1700000000 - 60, 1700000000 + 60))
        assert len(rows) == 1
        assert rows[0].event_id_histogram == {}
        assert rows[0].channel_histogram == {}
        assert rows[0].provider_histogram == {}
    finally:
        acc.close()


def test_reporter_populates_windows_breakdown_for_windows_rows():
    """The WindowsBreakdown sub-struct is set when a (source, log_type) row saw Windows events."""
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        for _ in range(5):
            acc.record(
                parse(_nxlog_line(4624, "Security", "Microsoft-Windows-Security-Auditing")),
                _windows_classification(),
            )
        for _ in range(2):
            acc.record(
                parse(_nxlog_line(4625, "Security", "Microsoft-Windows-Security-Auditing")),
                _windows_classification(),
            )
        report = render(
            acc,
            datetime.fromtimestamp(1700000000 - 60, tz=timezone.utc),
            datetime.fromtimestamp(1700000000 + 60, tz=timezone.utc),
        )
        assert len(report.sources) == 1
        s = report.sources[0]
        assert s.windows is not None
        assert s.windows.top_event_ids == {"4624": 5, "4625": 2}
        assert s.windows.channels == {"Security": 7}
        assert s.windows.providers == {"Microsoft-Windows-Security-Auditing": 7}
    finally:
        acc.close()


def test_reporter_omits_windows_breakdown_for_non_windows_rows():
    """Pure Linux rows have windows=None — keeps profile.json tight."""
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        for _ in range(3):
            acc.record(
                parse("<34>Oct 11 22:14:15 host01 sshd: failed"),
                _ssh_classification(),
            )
        report = render(
            acc,
            datetime.fromtimestamp(1700000000 - 60, tz=timezone.utc),
            datetime.fromtimestamp(1700000000 + 60, tz=timezone.utc),
        )
        assert len(report.sources) == 1
        assert report.sources[0].windows is None
    finally:
        acc.close()


def test_reporter_truncates_event_ids_to_top_20():
    """Sources with > 20 distinct EventIDs get the top 20 by count (Sysmon-heavy deployments)."""
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        # 30 distinct event IDs, each with frequency = id (so 30 is the most frequent).
        for event_id in range(1, 31):
            for _ in range(event_id):
                acc.record(
                    parse(_nxlog_line(event_id, "Microsoft-Windows-Sysmon/Operational",
                                      "Microsoft-Windows-Sysmon")),
                    _windows_classification(),
                )
        report = render(
            acc,
            datetime.fromtimestamp(1700000000 - 60, tz=timezone.utc),
            datetime.fromtimestamp(1700000000 + 60, tz=timezone.utc),
        )
        s = report.sources[0]
        assert s.windows is not None
        # Top 20 by count → event IDs 11..30 (counts 11..30).
        assert len(s.windows.top_event_ids) == 20
        assert "30" in s.windows.top_event_ids  # highest-count ID included
        assert "1" not in s.windows.top_event_ids  # lowest-count ID truncated out
    finally:
        acc.close()


def test_accumulator_v090_migration_on_v08x_database(tmp_path):
    """A v0.8.x database (no windows columns) gets ALTER'd on Accumulator open."""
    import sqlite3
    db_path = tmp_path / "v08x.sqlite"
    # Build a v0.8.x-shape table by hand: no event_id/channel/provider columns.
    conn = sqlite3.connect(str(db_path), isolation_level=None)
    conn.executescript("""
        CREATE TABLE events_window (
            source TEXT NOT NULL,
            log_type TEXT NOT NULL,
            window_start INTEGER NOT NULL,
            event_count INTEGER NOT NULL DEFAULT 0,
            byte_count INTEGER NOT NULL DEFAULT 0,
            severity_histogram TEXT NOT NULL DEFAULT '{}',
            signal_grade_histogram TEXT NOT NULL DEFAULT '{}',
            tier_histogram TEXT NOT NULL DEFAULT '{}',
            flags_histogram TEXT NOT NULL DEFAULT '{}',
            confidence_sum REAL NOT NULL DEFAULT 0.0,
            first_seen INTEGER NOT NULL,
            last_seen INTEGER NOT NULL,
            sample_message TEXT,
            PRIMARY KEY (source, log_type, window_start)
        );
    """)
    conn.close()

    # Opening with v0.9.0 Accumulator should ALTER TABLE in the migration step,
    # then accept new records that populate the new columns.
    acc = Accumulator(database=str(db_path), clock=lambda: 1700000000)
    try:
        ev = parse(_nxlog_line(4624, "Security", "Microsoft-Windows-Security-Auditing"))
        acc.record(ev, _windows_classification())
        rows = list(acc.query_period(1700000000 - 60, 1700000000 + 60))
        assert len(rows) == 1
        assert rows[0].event_id_histogram == {"4624": 1}
    finally:
        acc.close()


# --- prompts integration ---------------------------------------------------


def test_build_messages_uses_windows_summary_when_present():
    """build_messages substitutes the compact `Windows event | ...` form for the raw JSON."""
    from harbinger.prompts import build_messages
    payload = json.dumps({"EventID": 4624, "Channel": "Security",
                          "EventData": {"User": "svc-backup", "LogonType": "3"}})
    line = f"<14>Oct 11 22:14:15 dc01 nxlog: {payload}"
    event = parse(line)
    messages = build_messages(event)
    user_turn = messages[-1]["content"]
    assert user_turn.startswith("Windows event")
    assert "id=4624" in user_turn
    assert "channel=Security" in user_turn
    # The raw JSON blob is NOT in the prompt — proves summary replaced raw.
    assert payload not in user_turn


def test_build_messages_uses_raw_for_non_windows_events():
    """Non-Windows events still send the raw syslog line — no behaviour change."""
    from harbinger.prompts import build_messages
    line = "<34>Oct 11 22:14:15 host01 sshd: Failed password for root"
    event = parse(line)
    messages = build_messages(event)
    assert messages[-1]["content"] == line
