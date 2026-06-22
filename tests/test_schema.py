"""Validate that ``harbinger.reporter`` output conforms to the public JSON Schema.

If the renderer adds, renames, or reshapes a field the schema would catch
the drift here. Either the schema and docs/schema.md need updating, or
the renderer change needs reverting — both are deliberate decisions.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import jsonschema

from harbinger.accumulator import Accumulator
from harbinger.classifier import Classification
from harbinger.parser import parse
from harbinger.reporter import render, to_json
from harbinger.schema import PROFILE_SCHEMA_PATH


def _classify(grade: str = "high", tier: str = "analytics") -> Classification:
    return Classification("ssh-auth", grade, tier, 0.9)


def _seeded_accumulator() -> Accumulator:
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    e1 = parse("<34>Oct 11 22:14:15 host01 sshd: Failed password")
    e2 = parse("<13>Oct 11 22:14:15 host01 cron: tick")
    for _ in range(10):
        acc.record(e1, _classify(grade="high"))
    for _ in range(50):
        acc.record(e2, Classification("cron", "low", "basic", 0.85))
    return acc


def test_profile_json_validates_against_schema():
    schema = json.loads(PROFILE_SCHEMA_PATH.read_text())
    acc = _seeded_accumulator()
    try:
        report = render(
            acc,
            datetime.fromtimestamp(1700000000 - 60, tz=timezone.utc),
            datetime.fromtimestamp(1700000000 + 60, tz=timezone.utc),
        )
        payload = json.loads(to_json(report))
        # validate raises on failure with a precise path
        jsonschema.validate(instance=payload, schema=schema)
    finally:
        acc.close()


def test_empty_report_validates_against_schema():
    schema = json.loads(PROFILE_SCHEMA_PATH.read_text())
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        report = render(
            acc,
            datetime.fromtimestamp(1700000000 - 60, tz=timezone.utc),
            datetime.fromtimestamp(1700000000 + 60, tz=timezone.utc),
        )
        payload = json.loads(to_json(report))
        jsonschema.validate(instance=payload, schema=schema)
    finally:
        acc.close()


def test_unknown_classification_validates_against_schema():
    """Failure-mode classifications still need to produce schema-compliant output."""
    schema = json.loads(PROFILE_SCHEMA_PATH.read_text())
    acc = Accumulator(database=":memory:", clock=lambda: 1700000000)
    try:
        event = parse("<34>Oct 11 22:14:15 host01 sshd: Failed password")
        for _ in range(3):
            acc.record(event, Classification.unknown())
        report = render(
            acc,
            datetime.fromtimestamp(1700000000 - 60, tz=timezone.utc),
            datetime.fromtimestamp(1700000000 + 60, tz=timezone.utc),
        )
        payload = json.loads(to_json(report))
        jsonschema.validate(instance=payload, schema=schema)
    finally:
        acc.close()


def test_schema_fields_match_docs_table():
    """Sanity: every required field at the top level is documented in docs/schema.md.

    Catches the case where someone adds a field to the JSON Schema but
    forgets to update the human-readable doc.
    """
    from pathlib import Path
    schema = json.loads(PROFILE_SCHEMA_PATH.read_text())
    docs_text = (Path(__file__).resolve().parent.parent / "docs" / "schema.md").read_text()

    for field in schema["required"]:
        assert f"`{field}`" in docs_text, f"top-level field {field!r} missing from docs/schema.md"

    source_required = schema["$defs"]["SourceReport"]["required"]
    for field in source_required:
        assert f"`{field}`" in docs_text, f"SourceReport field {field!r} missing from docs/schema.md"
