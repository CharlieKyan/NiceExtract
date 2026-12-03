import pytest

from attestextract import extract
from attestextract.backends import ReplayBackend
from attestextract.dataset_formal import project_formal_rows
from attestextract.jev_evidence_review import review_evidence_rows
from test_formal_value_occurrence import record
from test_owner_reading_policy import ChooseOwner


def extract_with_citation(source, claimed_condition):
    reading = {**record("conversion", "Unit B", "80", "%", source, claimed_condition),
               "name_handling": "as_reported", "row_relation": None}
    task = {"columns": {"unit_name": "Unit name", "conversion": "Conversion"},
            "row_definition": "One row per unit."}
    return extract(source, task, backend=ReplayBackend([{"records": [reading]}]), backend_identity="wide-citation-test",
                   observation_protocol="source-v2", progress="quiet").dataset


@pytest.mark.parametrize("separator", [". ", "; ", ", "])
@pytest.mark.parametrize("condition_after_value", [False, True])
def test_broad_quote_recovery_preserves_the_correct_occasion(separator, condition_after_value):
    if condition_after_value:
        first = "Unit B had conversion of 71 % at 260 K"
        second = "Unit B had conversion of 80 % at 310 K"
    else:
        first = "Unit B at 260 K had conversion of 71 %"
        second = "Unit B at 310 K had conversion of 80 %"
    source = first + separator + second + "."
    data = extract_with_citation(source, "260 K")
    original, recovered = data["observations"]
    assert original["formal_status"] == "pending" and original["citation_status"] == "unverified"
    assert original["source_evidence"][0]["quote"] == source
    assert recovered["conditions"] == "310 K" and recovered["discovered_from"] == original["observation_id"]
    proof, = recovered["citation_evidence"]
    assert proof["quote"].strip() == second + "." and source[proof["start"]:proof["end"]] == proof["quote"]
    report = review_evidence_rows(data, source, subject_label_field="unit_name", engine=ChooseOwner("Unit B"),
                                  axes=["direct_owner", "row_subject"])
    final = project_formal_rows(data, source, subject_label_field="unit_name", decisions=report["decisions"])
    assert [o["conditions"] for o in final["observations"] if o["row_ids"]] == ["310 K"]


def test_a_single_result_reported_at_both_conditions_keeps_its_evidence():
    source = "Unit B had conversion of 80 % at both 260 K and 310 K."
    data = extract_with_citation(source, "260 K")
    obs, = data["observations"]
    assert obs["formal_status"] == "included" and obs["citation_status"] == "located"


def test_no_new_reading_from_a_subordinate_clause():
    source = "If Unit B at 260 K had conversion of 71 %, Unit B at 310 K had conversion of 80 %."
    data = extract_with_citation(source, "260 K")
    obs, = data["observations"]
    assert not obs["row_ids"] and obs["citation_status"] == "unverified"
