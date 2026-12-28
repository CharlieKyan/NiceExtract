"""Audit enumeration order must not assign a reading to someone else's evidence."""

import pytest

from niceextract import first_read, first_read_audit
from niceextract.errors import ConfigurationError
from niceextract.frozen_reading import freeze_reading
from test_compare_evidence import Mock, reading
from test_panel_scope import SIDE, TASK, Reader, record, reference


TEXT = "Node A recorded 8 W and 12 V."
METRICS = {"columns": ["power", "voltage"], "prompt_description": "Report each node's power and voltage."}


def read_prose():
    return first_read(TEXT, METRICS, backend=Mock({"records": [
        reading("power", "8", TEXT, subject="Node A", unit="W"),
        reading("voltage", "12", TEXT, subject="Node A", unit="V"),
    ]}))


def read_table():
    left = record(reference(1, 0, "BY"), reference(1, 1, "12"), reference(0, 1, "cm"))
    right = record(reference(1, 2, "AX"), reference(1, 3, "24"), reference(0, 3, "mm"))
    right["record_id"] = "other"
    return first_read(SIDE, TASK, backend=Reader([left, right]))


def change_enumeration(monkeypatch, change):
    # Apply the same change when producing the audit and when checking its digest.
    original = first_read_audit._records

    def records(*args):
        return change(list(original(*args)))

    monkeypatch.setattr(first_read_audit, "_records", records)


@pytest.mark.parametrize("text, task, read, expected", [
    (TEXT, METRICS, read_prose, [("power", "Node A", "8", "8"), ("voltage", "Node A", "12", "12")]),
    (SIDE, TASK, read_table, [("length", "BY", "12", "12"), ("length", "AX", "24", "24")]),
], ids=["shared_sentence", "adjacent_table_panels"])
def test_reordered_audit_keeps_field_value_location_and_frozen_digest(monkeypatch, text, task, read, expected):
    baseline = freeze_reading(text, task, read(), restore=True)
    change_enumeration(monkeypatch, reversed)
    result = freeze_reading(text, task, read(), restore=True)
    assert [(f["field"], f["subject"], f["value"], text[f["start"]:f["end"]]) for f in result["facts"]] == expected
    assert result == baseline


@pytest.mark.parametrize("change", [
    lambda rows: rows[:1],
    lambda rows: [rows[0], rows[0]],
    lambda rows: [{**rows[0], "id": "unrelated"}, rows[1]],
    lambda rows: [{**rows[0], "type": "voltage"}, rows[1]],
    lambda rows: [{**rows[0], "origin": ["chunk-9999"]}, rows[1]],
    lambda rows: [{**rows[0], "candidate_sha256": rows[1]["candidate_sha256"]}, rows[1]],
], ids=["missing", "duplicate", "wrong_id", "wrong_type", "wrong_origin", "wrong_digest"])
def test_inconsistent_prose_identity_fails_closed(monkeypatch, change):
    change_enumeration(monkeypatch, change)
    prior = read_prose()
    with pytest.raises(ConfigurationError):
        freeze_reading(TEXT, METRICS, prior)


def test_table_id_alone_cannot_bind_another_cells_record(monkeypatch):
    def swap_ids(rows):
        left, right = rows
        return [{**left, "id": right["id"]}, {**right, "id": left["id"]}]

    change_enumeration(monkeypatch, swap_ids)
    prior = read_table()
    with pytest.raises(ConfigurationError):
        freeze_reading(SIDE, TASK, prior)


def test_reordering_a_saved_audit_still_breaks_its_digest():
    prior = read_prose()
    prior["audit"]["records"].reverse()
    with pytest.raises(ConfigurationError):
        freeze_reading(TEXT, METRICS, prior)
