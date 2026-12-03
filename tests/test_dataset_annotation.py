"""The compact file mirrors published rows and preserves their measurement meanings."""

import json

import pytest

from attestextract.dataset_io import dataset_annotation, save_dataset


def test_separate_trials_keep_only_the_delivered_fields_and_qualifiers():
    columns = ["probe", "current", "operating", "notes"]
    rows = [{"probe": "甲", "current": 0, "operating": False, "notes": " "},
            {"probe": "甲", "current": "3–8", "operating": None}]
    zero = {"observation_id": "a", "field": "current", "value": 0, "unit": "mA",
            "conditions": "north", "statistic_kind": "value", "measurement_use": "measured"}
    data = {"schema": columns, "rows": rows, "subject_label_field": "probe",
            "observations": [zero, {**zero, "observation_id": "b"},
                             {"observation_id": "c", "field": "current", "value": "3–8", "unit": "mA",
                              "conditions": "south", "formal_subject": {"direct_label": "P2"}},
                             {"field": "notes", "observation_id": "pending", "value": "unassigned"}],
            "lineage": {"rows": [{"subject_label": "甲", "scope": "line A, designed for 100 mA", "cells": {"current": ["a", "b"]}},
                                 {"cells": {"current": ["c"]}}]}}
    output = dataset_annotation(data, document="example.md")
    assert output["document"] == "example.md"
    assert output["subject_field"] == "probe"
    assert output["records"] == [
        {"entity": "甲", "fields": {
            "current": [{"value": 0, "unit": "mA", "conditions": "north"}],
            "operating": [{"value": False}]}},
        {"entity": "甲", "fields": {"current": [
            {"value": "3–8", "unit": "mA", "conditions": "south", "direct_entity": "P2"}]}}]


@pytest.mark.parametrize(("scopes", "ids", "expected"), [
    (["north", "south", "table-0003-r0002-c0000"], ["a", "b", "c"], ["north", "south", None]),
    (["north", None], ["a", "b"], ["north", None]),
    (["designed for 100 mA", None], ["a", "mention-observation-1"], [None, None])])
def test_same_name_scopes_distinguish_registered_objects_without_showing_bare_mentions(scopes, ids, expected):
    data = {"schema": ["length"], "rows": [{"length": 1}] * len(scopes), "observations": [],
            "lineage": {"objects": [{"object_id": "a"}, {"object_id": "b"}],
                        "rows": [{"subject_label": "A", "scope": s, "subject_id": oid}
                                 for s, oid in zip(scopes, ids, strict=True)]}}
    assert [r.get("scope") for r in dataset_annotation(data)["records"]] == expected


def test_bound_uses_the_published_spelling_and_keeps_measurement_use():
    obs = {"observation_id": "a", "field": "length", "value": "4", "unit": "cm",
           "measurement_use": "classification_threshold", "numeric_shape": "bound", "numeric_unit": "cm",
           "numeric_value": {"upper_bound": "4", "bound_operator": "<"}, "citation_status": "located"}
    data = {"schema": ["specimen", "length"], "subject_label_field": "specimen", "observations": [obs],
            "rows": [{"specimen": "S1", "length": "4"}], "status_column": "status",
            "formal_projection": {"protocol": "formal-v1"},
            "lineage": {"rows": [{"cells": {"length": ["a"]}}]}}
    assert dataset_annotation(data)["records"][0]["fields"]["length"] == [
        {"value": "<4 cm", "unit": "cm", "use": "分类阈值"}]


def test_legacy_combined_statistic_keeps_each_value_with_its_condition():
    data = {"schema": ["mass"], "rows": [{"mass": "2–8（范围）；5（平均）"}],
            "observations": [{"observation_id": "a", "field": "mass", "value": "2–8", "unit": "kg",
                              "statistic_kind": "range", "conditions": "range of trials"},
                             {"observation_id": "b", "field": "mass", "value": "5", "unit": "kg",
                              "statistic_kind": "avg", "conditions": "mean of trials"}],
            "lineage": {"rows": [{"subject_label": "A or B", "status": "待核",
                                  "cells": {"mass": ["a", "b"]}}]}}
    row, = dataset_annotation(data)["records"]
    assert row == {"entity": "A or B", "status": "待核", "fields": {"mass": [
        {"value": "2–8", "unit": "kg", "conditions": "range of trials", "statistic": "范围"},
        {"value": "5", "unit": "kg", "conditions": "mean of trials", "statistic": "平均"}]}}


@pytest.mark.parametrize(("state", "expected"), [
    ({"extraction_status": "partial"}, {"extraction_status": "partial"}),
    ({"extraction_status": "failed"}, {"extraction_status": "failed"}),
    ({"jev_review": {"errors": 2}}, {"review_status": "partial"})])
def test_partial_snapshots_are_identified_even_with_no_rows(tmp_path, state, expected):
    directory = save_dataset({"schema": [], "observations": [], "lineage": {"rows": []}, "rows": [],
                              "document_id": "frozen-id", **state}, tmp_path / "bundle")
    assert not (directory / "annotation.json").exists()
    assert json.loads((directory / "annotation.partial.json").read_bytes()) == {
        "document": "frozen-id", "verification": "未人工核实", **expected, "records": []}
