"""Parser tests — RFC 3164 and RFC 5424 cases plus malformed fallthrough."""

from __future__ import annotations

from harbinger.parser import parse


def test_rfc5424_canonical_example():
    # The reference example from RFC 5424 §6.5.
    line = (
        '<165>1 2003-10-11T22:14:15.003Z mymachine.example.com '
        'evntslog - ID47 [exampleSDID@32473 iut="3" eventSource="Application" '
        'eventID="1011"] BOMAn application event log entry...'
    )
    e = parse(line)
    assert e.rfc == "5424"
    assert e.pri == 165
    assert e.facility == "local4"
    assert e.severity == "notice"
    assert e.hostname == "mymachine.example.com"
    assert e.app_name == "evntslog"
    assert e.proc_id is None
    assert e.msg_id == "ID47"
    assert e.structured_data == {
        "exampleSDID@32473": {
            "iut": "3",
            "eventSource": "Application",
            "eventID": "1011",
        }
    }
    assert "application event log entry" in e.message


def test_rfc5424_no_structured_data():
    line = "<34>1 2026-05-06T10:11:12Z host01 sshd 1234 - - failed password"
    e = parse(line)
    assert e.rfc == "5424"
    assert e.facility == "auth"
    assert e.severity == "critical"
    assert e.hostname == "host01"
    assert e.app_name == "sshd"
    assert e.proc_id == "1234"
    assert e.structured_data is None
    assert e.message == "failed password"


def test_rfc3164_basic():
    line = "<34>Oct 11 22:14:15 mymachine su: 'su root' failed for lonvick on /dev/pts/8"
    e = parse(line)
    assert e.rfc == "3164"
    assert e.pri == 34
    assert e.facility == "auth"
    assert e.severity == "critical"
    assert e.hostname == "mymachine"
    assert e.message.startswith("su:")


def test_rfc3164_space_padded_day():
    # Day < 10 may be space-padded.
    line = "<13>Mar  6 09:30:00 host01 cron[2233]: tick"
    e = parse(line)
    assert e.rfc == "3164"
    assert e.hostname == "host01"
    assert "cron" in e.message


def test_no_pri_falls_through():
    line = "just a plain message with no priority"
    e = parse(line)
    assert e.rfc == "unknown"
    assert e.pri is None
    assert e.facility is None
    assert e.severity is None
    assert e.message == line


def test_pri_only_unrecognised_format():
    # Has a PRI but neither 3164 nor 5424 framing.
    line = "<13>this is not a real syslog format"
    e = parse(line)
    assert e.pri == 13
    assert e.facility == "user"
    assert e.severity == "notice"
    # Best-effort: rfc is "unknown" but PRI is recovered.
    assert e.rfc == "unknown"


def test_pri_decoding_boundaries():
    # PRI=0 → kern.emergency, PRI=191 → local7.debug
    e0 = parse("<0>Jan  1 00:00:00 host kernel: panic")
    assert e0.facility == "kern"
    assert e0.severity == "emergency"

    e191 = parse("<191>Jan  1 00:00:00 host app: trace")
    assert e191.facility == "local7"
    assert e191.severity == "debug"


def test_trailing_newline_stripped():
    line = "<34>Oct 11 22:14:15 host01 app: hello\r\n"
    e = parse(line)
    assert not e.raw.endswith("\n")
    assert not e.raw.endswith("\r")


def test_empty_string():
    e = parse("")
    assert e.rfc == "unknown"
    assert e.message == ""


def test_rfc3164_extracts_tag_and_pid():
    """v0.6.4: RFC 3164 TAG and PID are now populated.

    The message field still contains the full ``TAG[PID]: ...`` text — only
    the parsed-out fields are new, so existing consumers reading ``message``
    are unaffected.
    """
    e = parse("<14>Oct 11 22:14:15 host01 sshd[12345]: Failed password for root")
    assert e.rfc == "3164"
    assert e.app_name == "sshd"
    assert e.proc_id == "12345"
    # Message is unchanged from v0.6.3 behaviour — full content preserved.
    assert e.message.startswith("sshd[12345]:")


def test_rfc3164_extracts_tag_without_pid():
    e = parse("<34>Oct 11 22:14:15 mymachine su: 'su root' failed")
    assert e.app_name == "su"
    assert e.proc_id is None


def test_rfc3164_no_tag_falls_back_to_none():
    """Kernel messages and other no-tag senders leave app_name as None."""
    e = parse("<6>Oct 11 22:14:15 host01 plain text with no tag and no colon")
    assert e.rfc == "3164"
    assert e.app_name is None
    assert e.proc_id is None


def test_rfc3164_tag_with_special_chars():
    e = parse("<14>Oct 11 22:14:15 host01 my-app.v2[42]: hello")
    assert e.app_name == "my-app.v2"
    assert e.proc_id == "42"
