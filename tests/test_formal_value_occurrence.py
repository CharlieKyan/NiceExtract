from copy import deepcopy

import pytest

from attestextract.dataset_formal import pre_formal_dataset, project_formal_rows
from attestextract import extract
from attestextract.backends import ReplayBackend
from test_explanation_filing import view


def record(field, owner, value, unit, quote, condition=None):
    quotes = dict.fromkeys(("entity", "value", "unit"), quote)
    quotes["conditions"] = quote if condition else ""
    return {"record_type": field, "source_property": field, "statement_basis": "reported", "reported_use": "measured",
            "values": {"entity": owner, "value": value, "unit": unit, "conditions": condition}, "quotes": quotes}


def project(data, source):
    return project_formal_rows(data, source, subject_label_field="name")


def test_formal_cells_and_duplicate_detection_use_original_coordinates_for_a_formatting_variant():
    source = r"Meter P had voltage 20\~60 V."
    model_quote = source.replace(r"\~", "~")
    obj = record("voltage", "Meter P", "20~60", "V", model_quote)
    raw = view([obj], source, fields={"name": "Meter", "voltage": "Voltage"}, row_subject=None)
    repeat = deepcopy(raw["observations"][0])
    repeat["observation_id"] = "repeat"
    raw["observations"].append(repeat)
    formal = project(raw, source)
    assert formal["rows"] == [{"name": "Meter P", "voltage": "20~60"}]
    accepted, duplicate = formal["observations"]
    assert duplicate["formal_duplicate_of"] == accepted["observation_id"]
    route = formal["lineage"]["rows"][0]["cell_routes"]["voltage"]
    assert {"start": 0, "end": len(source), "quote": source} in route["evidence"]
    assert accepted["source_evidence"][0]["quote"] == model_quote
    assert pre_formal_dataset(formal) == raw

    # A second possible position or an altered quotation invalidates the map.
    for obj in raw["observations"]:
        evidence, = obj["source_evidence"]
        evidence["source_matches"].append(deepcopy(evidence["source_matches"][0]))
    assert project(raw, source)["rows"] == []


FIRST = "Unit B was tested at 260 K."
SECOND = "Unit B at 310 K had conversion of 80 %."
FIELD = {"name": "Unit name", "conversion": "Conversion"}


@pytest.mark.parametrize("also_extracted", [False, True])
def test_relocated_value_has_its_own_observation_and_occasion(also_extracted):
    source = FIRST + " " + SECOND
    records = [record("conversion", "Unit B", "80", "%", FIRST, "260 K")]
    if also_extracted:
        records.append(record("conversion", "Unit B", "80", "%", SECOND, "310 K"))
    raw = view(records, source, fields=FIELD, row_subject=None)
    formal = project(raw, source)
    old, recovered = formal["observations"]
    assert old["formal_status"] == "pending" and old["conditions"] == "260 K"
    assert not old["row_ids"]
    assert recovered["observation_id"] != old["observation_id"]
    assert recovered["value"] == "80" and recovered["conditions"] == "310 K"
    assert recovered["citation_evidence"] == [{"start": len(FIRST) + 1, "end": len(source), "quote": SECOND}]
    assert old["citation_status"] == "unverified"
    assert formal["rows"] == [{"name": "Unit B", "conversion": "80"}]
    assert formal["lineage"]["rows"][0]["cells"]["conversion"] == [recovered["observation_id"]]
    assert pre_formal_dataset(formal) == raw
    assert project(formal, source) == formal


@pytest.mark.parametrize("other,definition", [
    ("Unit B at 310 K had selectivity of 80 %.", "Conversion"),
    ("Unit C at 310 K had conversion of 80 %.", "Conversion"),
    ("Unit B had conversion of 80 %.", "Conversion"),
    ("Unit B at 310 K had conversion of 80 ppm.", "Conversion"),
    ("Unit B at 310 K did not have conversion of 80 %.", "Conversion"),
    ("Unit B at 310 K had conversion of 80 %.", "Average conversion"),
])
def test_incomplete_or_different_statement_cannot_create_a_new_fact(other, definition):
    source = FIRST + " " + other
    raw = view([record("conversion", "Unit B", "80", "%", FIRST, "260 K")], source,
               fields={**FIELD, "conversion": definition}, row_subject=None)
    formal = project(raw, source)
    assert len(formal["observations"]) == 1 and not formal["rows"]


def test_actual_value_and_citation_must_be_at_the_same_occurrence_even_when_both_contain_the_number():
    first = "Meter Q had voltage 80 mV."
    second = "Meter Q had voltage 80 V."
    source = first + " " + second
    raw = view([record("voltage", "Meter Q", "80", "V", first)], source,
               fields={"name": "Name", "voltage": "Voltage"}, row_subject=None)
    assert raw["observations"][0]["citation_evidence"][0]["quote"] == second
    obs, = project(raw, source)["observations"]
    assert obs["formal_status"] == "pending" and not obs["row_ids"]


def test_two_value_references_must_identify_the_same_occurrence():
    first, second = "Meter Q measured 80 V.", "Meter Q again measured 80 V."
    source = first + " " + second
    raw = view([record("voltage", "Meter Q", "80", "V", first)], source,
               fields={"name": "Name", "voltage": "Voltage"}, row_subject=None)
    obs, = raw["observations"]
    for quote in ("80 V", second):
        start = source.index(quote)
        coordinates = {"start": start, "end": start + len(quote)}
        obs["source_evidence"].append({"fields": ["value"], "quote": quote, "span": coordinates})
        obs["citation_evidence"].append({**coordinates, "quote": quote})
        projected = project(raw, source)
        assert bool(projected["rows"]) == (quote == "80 V")
    assert projected["observations"][0]["formal_status"] == "pending"


def test_two_stale_condition_claims_do_not_occupy_the_actual_reading():
    source = FIRST + " " + SECOND
    records = [record("conversion", "Unit B", "80", "%", q, "260 K") for q in (FIRST, SECOND)]
    raw = view(records, source, fields=FIELD, row_subject=None)
    formal = project(raw, source)
    assert [(o["conditions"], o["formal_status"]) for o in formal["observations"]] == [
        ("260 K", "pending"), ("260 K", "pending"), ("310 K", "included")]
    assert formal["rows"] == [{"name": "Unit B", "conversion": "80"}]


@pytest.mark.parametrize("handling,rows", [("as_reported", 1), ("uncertain", 0)])
def test_new_occasion_through_user_column_and_row_definition(handling, rows):
    first = "Sample B was tested at 260 K."
    source = first + " Sample B at 310 K had conversion of 80 %."
    obs = {**record("conversion", "Sample B", "80", "%", first, "260 K"),
           "name_handling": handling, "row_relation": None}
    task = {"columns": {"sample_name": "Sample name", "conversion": "Conversion"},
            "row_definition": "One row per sample."}
    formal = extract(source, task=task, backend=ReplayBackend([{"records": [obs]}]), backend_identity="synthetic",
                     observation_protocol="source-v2", progress="quiet").dataset
    assert formal["rows"] == [{"sample_name": "Sample B", "conversion": "80"}] * rows
    assert [o["conditions"] for o in formal["observations"] if o["row_ids"]] == ["310 K"] * rows
