"""Offline legacy projection tests with an independently specified synthetic archive."""

from copy import deepcopy
from hashlib import sha256

import pytest

from niceextract.legacy_delivery import regrade


def _span(source, quote):
    start = source.index(quote)
    return {"start": start, "end": start + len(quote), "quote": quote}


def _archive(source, obs, *, displayed=False):
    row = {"unit": obs.get("entity"), "output": obs["value"], "component": None}
    proof = {"row_id": "r", "observations": ["o"], "subject_label": obs.get("entity"),
             "cells": {"unit": ["o"], "output": ["o"]}, "record_level": "subject"}
    return {"source_sha256": sha256(source.encode()).hexdigest(), "schema": list(row),
            "identity_fields": ["unit"], "subject_label_field": "unit",
            "lineage": {"rows": [proof] if displayed else []}, "rows": [row] if displayed else [],
            "observations": [{"observation_id": "o", "field": "output", "delivery": "detail",
                              "row_ids": ["r"] if displayed else [], **obs}]}


def _grid(note="Read at 8 h. X and Y represent blue and green, respectively.", marker="a"):
    source = ('<table><tr><td rowspan="2">Device</td><td colspan="2">Output (%)a</td></tr>'
              '<tr><td>X</td><td>Y</td></tr><tr><td>Unit P</td><td>12.4</td><td>30</td></tr>'
              '<tr><td>Unit Q</td><td>13.1</td><td>21</td></tr></table>\n\n'
              f'<sup>{marker}</sup>{note}')
    def cell(r, c, q):
        return {**_span(source, q), "ref": f"table-0001-r{r:04}-c{c:04}"}
    value, owner = cell(2, 1, "12.4"), cell(2, 0, "Unit P")
    label, prop = cell(1, 1, "X"), cell(0, 1, "Output (%)a")
    note_ref = {**_span(source, "X and Y represent blue and green, respectively"), "ref": "neighbor_after"}
    evidence = [{"fields": [k], "span": {"start": r["start"], "end": r["end"]},
                 "ref": r["ref"], "quote": r["quote"]} for k, r in
                [("entity", owner), ("value", value), ("unit", prop), ("conditions", label), ("conditions", note_ref)]]
    path = {"owner": owner, "value": value, "headers": [label, prop], "scope": "individual",
            "axis": "row", "qualifier_gap": "qualifier_scope_unconfirmed"}
    return source, _archive(source, {
        "source_kind": "table", "source_evidence": evidence, "value": "12.4", "unit": "%",
        "entity": "Unit P", "target": {"label": "Unit P"}, "direct": {"label": "Unit P"},
        "statement_basis": "reported", "target_match": "unknown", "field_type_status": "compatible",
        "formal_reason": "value_evidence_missing", "table_context": path, "citation_status": "unverified",
        "source_property": "Output (%)a", "conditions": "X (blue) at 8 h"})


_RULES = {"partners": {"output": "component"}, "header_partners": ["output"], "units": ["output"]}


def test_repair_local_note_and_preserve_file_evidence():
    source, old = _grid()
    before = deepcopy(old)
    result = regrade(old, source, _RULES)
    assert old == before
    assert result["rows"] == [{"unit": "Unit P", "output": "12.4", "component": "blue"}]
    proof, = result["lineage"]["rows"]
    assert proof["grades"] == {"output": "B", "component": "B"}
    reading, component = result["observations"]
    assert component["derived_from"] == reading["observation_id"]
    assert reading["original_table_context"] == old["observations"][0]["table_context"]
    assert reading["source_evidence"] == old["observations"][0]["source_evidence"]
    refs = component["citation_evidence"]
    assert all(source[ref["start"]:ref["end"]] == ref["quote"] for ref in refs)
    assert any("Read at 8 h" in ref["quote"] for ref in refs)
    assert any("blue" == ref["quote"] for ref in refs)


@pytest.mark.parametrize("case", ["other note", "scope", "unread", "wrong owner", "wrong unit", "withhold", "wrong use"])
def test_local_repair_never_overrides_evidence_boundaries(case):
    note = ("Read only for Unit Q. " if case == "scope" else "") + "X and Y represent blue and green, respectively."
    source, old = _grid(note, "b" if case == "other note" else "a")
    if case == "unread":
        old["unread_ranges"] = [_span(source, "represent")]
    if case == "wrong owner":
        old["observations"][0]["entity"] = "Unit Q"
    if case == "wrong unit":
        old["observations"][0]["unit"] = "m"
    if case == "withhold":
        old["subject_organization"] = {"decisions": [{"observation_ids": ["o"], "action": "withhold"}]}
    if case == "wrong use":
        old["observations"][0]["field_excluded"] = True
    new = regrade(old, source, _RULES)
    assert new["rows"] == []
    assert new["observations"][0]["grade"] == "C"


def test_supported_setting_remains_unnamed_and_local_to_its_sentence():
    source = "Device A was installed. The test was conducted at 50 V."
    ref = _span(source, "The test was conducted at 50 V.")
    data = _archive(source, {
        "source_kind": "prose", "value": "50", "unit": "V", "entity": None, "field_type_status": "compatible",
        "citation_evidence": [ref], "citation_status": "located", "measurement_use": "unspecified",
        "formal_reason": "withheld", "filing_suppressed": True, "fit": {"status": "supported"},
        "target_match": "supported", "source_evidence": [{"fields": ["value"], "span": ref, "quote": ref["quote"]}]})
    assert regrade(data, source, {})["rows"] == []
    result = regrade(data, source, {"shared": ["output"]})
    assert result["rows"] == [{"unit": None, "output": "50", "component": None}]
    proof, = result["lineage"]["rows"]
    assert proof["record_level"] == "experiment"
    assert proof["grades"] == {"output": "B"}
    assert proof["cell_routes"]["output"]["evidence"] == [ref]


def test_only_explicitly_permitted_threshold_is_retained_for_research():
    source = "Unit P cutoff pressure was 11 kPa."
    old = _archive(source, {
        "value": "11", "unit": "kPa", "entity": "Unit P", "statement_basis": "reported",
        "citation_evidence": [_span(source, source)], "source_property": "cutoff pressure",
        "measurement_use": "classification_threshold", "target_match": "unsupported", "field_excluded": True,
        "fit": {"status": "contradicted", "reason": "legacy_field_mismatch"},
        "delivery": "provisional", "research_status": "displayed"}, displayed=True)
    assert not regrade(old, source, {})["rows"]
    rules = {"fields": {"output": "Keep cutoff pressure as classification_threshold."}}
    result = regrade(old, source, rules)
    assert result["lineage"]["rows"][0]["grades"] == {"output": "B"}
    assert "阈值" in result["observations"][0]["grade_reason"]


def test_reject_changed_source_and_repeated_projection():
    source, data = _grid()
    with pytest.raises(ValueError, match="Source"):
        regrade(data, source + " ", _RULES)
    with pytest.raises(ValueError, match="previous projection"):
        regrade(regrade(data, source, _RULES), source, _RULES)


def test_missing_unit_downgrades_only_its_cell():
    source = "Unit P delivered 30 and reached 7 V."
    old = _archive(source, {"value": "30", "delivery": "confirmed", "entity": "Unit P",
                            "citation_evidence": [_span(source, source)]}, displayed=True)
    old["rows"][0]["component"] = "7"
    old["lineage"]["rows"][0]["cells"]["component"] = ["b"]
    old["observations"].append({"observation_id": "b", "value": "7", "field": "component", "entity": "Unit P",
                                "delivery": "confirmed", "unit": "V", "row_ids": ["r"],
                                "citation_evidence": [_span(source, source)]})
    result = regrade(old, source, {"units": ["output", "component"]})
    assert result["lineage"]["rows"][0]["grades"] == {"output": "B", "component": "A"}


def test_field_has_no_automatic_claim_to_a_different_use():
    source = "Unit P had a model setting of 7 V."
    old = _archive(source, {"value": "7", "delivery": "confirmed", "entity": "Unit P", "unit": "V",
                            "measurement_use": "model_input", "citation_evidence": [_span(source, source)]},
                   displayed=True)
    assert not regrade(old, source, {"permitted_uses": {"output": ["measured"]}})["rows"]
    assert regrade(old, source, {"permitted_uses": {"output": ["model"]}})["rows"]
    old["rows"][0]["output"] = "8"
    assert not regrade(old, source, {})["rows"]


def test_unprinted_time_is_not_restored_from_a_real_note():
    source, data = _grid()
    data["observations"][0]["conditions"] = "X (blue) at 45 h"
    assert not regrade(data, source, _RULES)["rows"]


@pytest.mark.parametrize(("description", "shown"), [
    ("Unit P had the highest output among all devices.", True),
    ("Unit P had the highest output.", False),
    ("Unit P had good performance among all devices.", False),
])
def test_ranking_requires_scope_metric_and_direction(description, shown):
    old = _archive(description, {"value": description, "delivery": "provisional", "entity": "Unit P",
                                 "citation_evidence": [_span(description, description)]}, displayed=True)
    result = regrade(old, description, {"comparisons": ["output"]})
    assert bool(result["rows"]) is shown


def test_partner_cannot_survive_a_blocked_metric_or_enter_strict_alone():
    source = "Unit P delivered 30% blue."
    old = _archive(source, {"value": "30", "unit": "%", "delivery": "confirmed", "entity": "Unit P",
                            "citation_evidence": [_span(source, source)]}, displayed=True)
    old["rows"][0]["component"] = "blue"
    old["lineage"]["rows"][0]["cells"]["component"] = ["b"]
    old["observations"].append({"observation_id": "b", "value": "blue", "field": "component", "entity": "Unit P",
                                "delivery": "provisional", "row_ids": ["r"], "citation_evidence": [_span(source, source)]})
    assert regrade(old, source, _RULES)["lineage"]["rows"][0]["grades"] == {"output": "B", "component": "B"}
    old["observations"][0]["field_excluded"] = True
    assert not regrade(old, source, _RULES)["rows"]



@pytest.mark.parametrize("value,unit,grade", [("99", "K", "C"), ("20", "MPa", "C"), ("20", "K", "B")])
def test_archived_confirmation_must_match_actual_value_unit_and_use(value, unit, grade):
    source = "Unit P was tested at 20 K."
    old = _archive(source, {"value": value, "unit": unit, "delivery": "confirmed", "entity": "Unit P",
                            "citation_evidence": [_span(source, source)]}, displayed=True)
    updated = regrade(old, source, {"permitted_uses": {"output": ["measured"]}})
    assert updated["observations"][0]["grade"] == grade


def test_archived_partner_and_query_interface():
    from niceextract.dataset import query_dataset
    text, old = _grid()
    result = regrade(old, text, _RULES)
    items = query_dataset(result, subject="Unit P", include_pending=True, include_descendants=True)
    assert {o["value"] for o in items} == {"blue", "12.4"}



def test_confirmed_text_must_exist_in_the_cited_passage():
    text = "Unit P is red."
    data = _archive(text, {"value": "blue", "delivery": "confirmed", "entity": "Unit P",
                            "citation_evidence": [_span(text, text)]}, displayed=True)
    assert regrade(data, text, {})["rows"] == []
