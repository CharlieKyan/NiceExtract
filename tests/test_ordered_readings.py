import csv
import re

import pytest

from niceextract.dataset_ordered_readings import _figure_context, _listed_names, _listed_property, _ranked_pairs
from niceextract.dataset import query_dataset
from niceextract.dataset_io import export_observations
from niceextract.dataset_research import _proof


def pairs(source, labels, numbers):
    records = []
    for label, number in zip(labels, numbers, strict=True):
        match = re.search(re.escape(number), source)
        records.append((match.start(), match.end(), {
            "field": "strength", "entity": label, "property_name": "strength", "target_match": "supported"}))
    return _ranked_pairs(source, records, 0, "MPa")


def test_parenthetical_readings_belong_to_their_immediate_objects():
    source = "Strength increases in the order Mix A (12 MPa) < Mix B (17 MPa)."
    assert pairs(source, ["Mix A", "Mix B"], ["12", "17"])
    assert not pairs(source, ["Mix B", "Mix A"], ["12", "17"])
    assert not pairs(source.replace("17 MPa", "17 kPa"), ["Mix A", "Mix B"], ["12", "17"])
    assert not pairs(source.replace("Mix B", "Mix C (14 MPa) < Mix B"), ["Mix A", "Mix B"], ["12", "17"])
    assert not pairs(source.replace("Strength increases", "Strength is uniform but density increases"),
                     ["Mix A", "Mix B"], ["12", "17"])
    assert not pairs(source.replace("Mix B", "MixA"), ["MixA", "Mix A"], ["12", "17"])


@pytest.mark.parametrize("names", [["P0", "P1", "P2"], ["Sheet A", "Sheet B"]])
def test_all_indexed_or_explicit_names_must_govern_this_predicate(names):
    printed = "Px (x = 0–2)" if names[0] == "P0" else "Sheet A and Sheet B"
    assert _listed_names(f"The widths of {printed} were", names)
    assert not _listed_names(f"{printed} were used but widths of other objects were", names)
    assert not _listed_names(f"The widths of Other, {printed} were", names)


def test_gapped_or_reversed_indices_are_not_expandable():
    header = "The signals of Ax (x=2-4) were"
    assert _listed_names(header, ["A2","A3","A4"])
    assert not _listed_names(header, ["A4","A3","A2"])
    assert not _listed_names(header, ["A2","A4"])


def test_an_ordered_property_keeps_the_verified_qualifier_across_math_typography():
    group = [(0, 1, {"target_match": "supported", "property_name": "X-axis strength"})]
    assert _listed_property("sheet.strength", "$X$ -axis strength", group) == "X-axis strength"
    assert not _listed_property("sheet.strength", "$Y$ -axis strength", group)
    assert not _listed_property("sheet.strength", "X-axis strength loss", group)
    assert not _listed_property("sheet.width", "X-axis strength", group)
    for quantity in ("error in X-axis strength", "change in strength", "strength loss"):
        group = [(0, 1, {"target_match": "supported", "property_name": quantity})]
        assert not _listed_property("sheet.strength", quantity, group)
    group = [(0, 1, {"target_match": "supported", "property_name": "strength"})]
    assert not _listed_property("sheet.strength", "error in strength", group)
    group = [(0, 1, {"target_match": "supported", "property_name": "error"})]
    assert _listed_property("sheet.error", "error", group) == "error"
    assert not _listed_names("The Y-axis strengths of P1 and P2 were", ["P1", "P2"], "X-axis strength")


def test_earlier_comparison_does_not_name_the_reported_property():
    header = "Unlike their flexural strengths, compressive strengths of P1 and P2 were"
    assert not _listed_names(header, ["P1","P2"], "flexural strength")
    assert _listed_names(header, ["P1","P2"], "compressive strength")


def test_figure_context_preserves_the_original_intro_in_this_paragraph():
    text = "Fig. 2 shows strength in humid air. Strength increases in the order X (1 MPa) < Y (2 MPa)."
    assert _figure_context(text,text.index("Strength increases"),"strength")["quote"] == "Fig. 2 shows strength in humid air."
    assert _figure_context(text,text.index("Strength increases"),"density") is None
    assert _figure_context(text.replace(". Strength", ".\nStrength"),text.index("Strength increases"),"strength") is None


def test_ordered_reading_exports_only_its_grounded_conditions(tmp_path):
    source = "Strength increases in the order Mix A (12 MPa) < Mix B (17 MPa)."
    reading = {"id": "A", "label": "Mix A", "direct_id": "A", "direct_label": "Mix A", "scope": None,
               "route": "ordered_statement", "condition_quote": source, "notes": [],
               "evidence": [{"start": 0, "end": len(source), "quote": source}]}
    obs = {"observation_id": "measurement", "entity": "Mix A", "field": "strength", "value": "12",
           "unit": "MPa", "research_subject": reading, "row_ids": ["row"], "direct": {}, "target": {},
           "conditions": "under an underwater vacuum"}
    data = {"source_sha256": "synthetic", "schema": ["name", "strength"], "observations": [obs],
            "research_projection": {}, "lineage": {"rows": []}}
    row, proof = _proof(data, "name", obs, reading)
    data["rows"] = [row]
    data["lineage"]["rows"].append(proof)
    view, = query_dataset(data, "Mix A", field="strength")
    csv_file = export_observations(data, tmp_path / "readings.csv", "Mix A", field="strength")
    with csv_file.open(encoding="utf-8-sig", newline="") as stream:
        exported, = csv.DictReader(stream)
    assert proof["context"] == [source]
    assert view["conditions"] == exported["conditions"] == source
    assert view["model_conditions"] == obs["conditions"] == "under an underwater vacuum"
