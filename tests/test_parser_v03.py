"""v0.3 parser tests — typed structured data + anomaly flags."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from harbinger.parser import parse


# --- structured data parsing -----------------------------------------------


def test_multiple_sd_elements_parse_into_separate_keys():
    line = (
        '<165>1 2026-05-06T10:00:00Z host01 app - - '
        '[meta@1 a="1" b="2"][origin@2 ip="10.0.0.1"] some message'
    )
    e = parse(line)
    assert e.structured_data == {
        "meta@1": {"a": "1", "b": "2"},
        "origin@2": {"ip": "10.0.0.1"},
    }
    assert "malformed_structured_data" not in e.flags


def test_sd_param_with_escaped_quote_and_bracket():
    # RFC 5424 §6.3.3 escape sequences \\ \] \"
    line = (
        '<165>1 2026-05-06T10:00:00Z host app - - '
        r'[t@1 path="C:\\logs" note="say \"hi\" today" tag="brace\]close"] msg'
    )
    e = parse(line)
    assert e.structured_data == {
        "t@1": {
            "path": "C:\\logs",
            "note": 'say "hi" today',
            "tag": "brace]close",
        }
    }


def test_sd_unterminated_block_flags_malformed():
    # Opens '[' but never closes; should flag and not produce SD output.
    line = '<165>1 2026-05-06T10:00:00Z host app - - [unterminated key="value" oh no'
    e = parse(line)
    assert e.rfc == "5424"
    assert e.structured_data is None
    assert "malformed_structured_data" in e.flags


def test_sd_empty_brackets_flags_malformed():
    # `[]` parses syntactically but has no SD-ID; treat as malformed.
    line = "<165>1 2026-05-06T10:00:00Z host app - - [] body"
    e = parse(line)
    assert e.rfc == "5424"
    assert e.structured_data is None
    assert "malformed_structured_data" in e.flags
    assert e.message == "body"


def test_sd_nilvalue_yields_none():
    line = "<34>1 2026-05-06T10:11:12Z host01 sshd 1234 - - some message"
    e = parse(line)
    assert e.structured_data is None
    assert "malformed_structured_data" not in e.flags


# --- anomaly flags ---------------------------------------------------------


def test_missing_priority_flag():
    e = parse("just some random line without priority")
    assert "missing_priority" in e.flags
    assert e.rfc == "unknown"


def test_unknown_format_flag_when_pri_present_but_neither_rfc_matches():
    e = parse("<13>arbitrary text that has a pri but no timestamp/host/anything")
    assert e.pri == 13
    assert "unknown_format" in e.flags
    assert "missing_priority" not in e.flags


def test_future_timestamp_flag():
    future = datetime.now(timezone.utc) + timedelta(hours=24)
    line = f"<34>1 {future.strftime('%Y-%m-%dT%H:%M:%SZ')} host app - - - hello"
    e = parse(line)
    assert e.rfc == "5424"
    assert "future_timestamp" in e.flags


def test_present_timestamp_does_not_flag_future():
    now = datetime.now(timezone.utc)
    line = f"<34>1 {now.strftime('%Y-%m-%dT%H:%M:%SZ')} host app - - - hello"
    e = parse(line)
    assert e.rfc == "5424"
    assert "future_timestamp" not in e.flags


def test_rfc3164_does_not_flag_future_timestamp():
    """RFC 3164 has no year, so the parser guesses — never flag future on it."""
    # In the second half of a calendar year, "Jan 1" guessed-year is in the
    # past; in the first half, "Dec 31" is in the future. Either way the
    # guess is unreliable, so future_timestamp should never fire.
    line = "<34>Dec 31 23:59:59 host01 sshd: late notice"
    e = parse(line)
    assert "future_timestamp" not in e.flags


def test_oversized_message_flag():
    big = "x" * 9000  # > 8 KiB threshold
    line = f"<34>1 2026-05-06T10:00:00Z host app - - {big}"
    e = parse(line)
    assert "oversized_message" in e.flags


def test_normal_message_does_not_flag_oversized():
    line = "<34>Oct 11 22:14:15 host01 sshd: Failed password"
    e = parse(line)
    assert "oversized_message" not in e.flags


def test_clean_event_has_empty_flags():
    line = "<34>Oct 11 22:14:15 host01 sshd: Failed password"
    e = parse(line)
    assert e.flags == []


def test_flags_default_factory_is_independent_per_event():
    # Defensive: regression guard against a shared default mutable.
    e1 = parse("garbage 1")
    e2 = parse("garbage 2")
    e1.flags.append("touched")
    assert "touched" not in e2.flags
