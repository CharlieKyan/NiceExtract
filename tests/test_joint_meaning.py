"""Synthetic, independent expectations for the scope of a cited relationship."""

import pytest

from niceextract.joint_config import validate_rules
from niceextract.joint_delivery import deliver
from niceextract.joint_reader import read_document


def _run(text, fields, readings, experiment=None):
    table = validate_rules({
        "id": "t", "name": "Observations", "fields": {"name": "object", **fields},
        "subject": "name", "instructions": "One row per object and event.",
        "shared": list(fields), "units": list(fields),
    })

    def ask(stage, prompt):
        if stage == "roster":
            return {"subjects": [], "experiments": [experiment] if experiment else []}
        return {"readings": [{"table": "t", "fit": "supported", **r} for r in readings]}

    snapshot = read_document(text, [table], ask, max_model_calls=2, max_analysis_calls=0, pass_calls=0)
    assert not snapshot["errors"]
    _, data = deliver(text, snapshot, table)
    return data


def _shared(*quotes, label="Run X", condition="Run X used 300 K.", value="300", unit="K"):
    # Deliberately supply the same names even when the document disagrees.
    experiment = {"id": "e", "label": label, "members": ["AX", "BX"], "quotes": [*quotes, condition]}
    item = {"field": "duration" if unit == "days" else "temperature", "value": value, "unit": unit,
            "experiment": "e", "kind": "shared", "use": "setting", "quotes": [condition]}
    return _run("\n\n".join((*quotes, condition)), {item["field"]: item["field"]}, [item], experiment)


@pytest.mark.parametrize("statement", [
    "AX and BX participated in Run X.",
    "AX and BX took part in Run X.",
    "Run X involved AX and BX.",
    "AX and BX were tested in Run X rather than Run Y.",
])
def test_equivalent_membership_retains_both_citations(statement):
    data = _shared(statement)
    assert [(r["name"], r["temperature"]) for r in data["rows"]] == [("AX", "300"), ("BX", "300")]
    for row in data["lineage"]["rows"]:
        assert row["grades"]["temperature"] == "A"
        proof = row["research_subjects"]["r1"]["evidence"]
        assert {r["quote"] for r in proof} == {statement, "Run X used 300 K."}


@pytest.mark.parametrize("statement", [
    "Shops AX and BX participated in Audit X.",
    "Shops AX and BX took part in Audit X.",
])
def test_same_structure_different_task(statement):
    data = _shared(statement, label="Audit X", value="30", unit="days",
                   condition="All participants in Audit X had a reporting window of 30 days.")
    assert [(r["name"], r["duration"]) for r in data["rows"]] == [("AX", "30"), ("BX", "30")]


@pytest.mark.parametrize("statement", [
    "AX and BX were tested in Run Y rather than Run X.",
    "AX and BX were tested in Run Y instead of Run X.",
    "AX and BX were tested in Run Y and CX was tested in Run X.",
    "No devices AX or BX were tested in Run X.",
    "AX and BX were tested outside Run X.",
    "AX and BX did not participate in Run X.",
    "AX and BX were tested after Run X.",
    "AX and BX were prepared for Run X.",
    "AX and BX were mentioned in Run X.",
    "Run X rejected AX and BX.",
    "AX and BX were discussed in Run X.",
    "Run X catalogued AX and BX.",
    "AX and BX were pictured in Run X.",
    "Run X involved a discussion of AX and BX.",
    "AX and BX noted that CX was tested in Run X.",
    "AX and BX were tested. Run X was described elsewhere.",
    "AX and BX. Run X.",
    "AX, BX, Run X.",
    "AX and BX may have participated in Run X.",
])
def test_a_model_roster_is_not_evidence(statement):
    data = _shared(statement)
    assert [(r["name"], r["temperature"]) for r in data["rows"]] == [(None, "300")]
    assert data["lineage"]["rows"][0]["record_level"] == "experiment"
    assert len(data["observations"]) == 1


def test_explicit_contradiction_is_member_specific():
    data = _shared("AX and BX were tested in Run X.", "BX actually participated in Run Y rather than Run X.")
    assert [(r["name"], r["temperature"]) for r in data["rows"]] == [("AX", "300")]


@pytest.mark.parametrize("separator", [" and ", ", ", ", and "])
@pytest.mark.parametrize("left,right", [
    ("AX was tested in Run X", "BX was tested in Run Y"),
    ("BX took part in Run Y", "AX took part in Run X"),
])
def test_coordinated_assertions_do_not_share_members(separator, left, right):
    data = _shared(left + separator + right + ".")
    assert [(r["name"], r["temperature"]) for r in data["rows"]] == [("AX", "300")]


@pytest.mark.parametrize("separator", [" and ", ", ", ", and "])
@pytest.mark.parametrize("left,right", [
    ("Run X used 250 K", "Run Y used 300 K"),
    ("Run Y used 300 K", "Run X used 250 K"),
])
def test_each_shared_setting_needs_its_own_occasion(separator, left, right):
    conditions = left + separator + right + "."
    members = "AX and BX were tested in Run X."
    wrong = _shared(members, condition=conditions)
    assert [(r["name"], r["temperature"]) for r in wrong["rows"]] == [(None, "300")]
    assert wrong["lineage"]["rows"][0]["occasion_label"] is None
    correct = _shared(members, condition=conditions, value="250")
    assert [(r["name"], r["temperature"]) for r in correct["rows"]] == [("AX", "250"), ("BX", "250")]
    assert correct["observations"][0]["citation_evidence"][0]["quote"] == conditions


@pytest.mark.parametrize("conditions", [
    "Run X used 250 K, Run Y 300 K.",
    "Run X was at 250 K and Run Y at 300 K.",
    "Run X and Run Y used 250 K and 300 K, respectively.",
])
def test_ambiguous_parallel_conditions_are_retained_without_redistribution(conditions):
    data = _shared("AX and BX were tested in Run X.", condition=conditions)
    assert [(r["name"], r["temperature"]) for r in data["rows"]] == [(None, "300")]
    assert data["lineage"]["rows"][0]["occasion_label"] is None


def test_distinct_setting_units_are_not_treated_as_competing():
    data = _shared("AX and BX were tested in Run X.", condition="Run X used 300 K and 2 MPa.")
    assert [(r["name"], r["temperature"]) for r in data["rows"]] == [("AX", "300"), ("BX", "300")]


@pytest.mark.parametrize("condition", [
    "Run X discussed AX and BX at 300 K.",
    "Run X considered 300 K.",
    "All participants in Run X might have used 300 K.",
])
def test_a_confirmed_roster_cannot_turn_a_proposal_into_a_shared_setting(condition):
    data = _shared("AX and BX were tested in Run X.", condition=condition)
    assert [(r["name"], r["temperature"]) for r in data["rows"]] == [(None, "300")]
    assert data["lineage"]["rows"][0]["occasion_label"] is None


@pytest.mark.parametrize("separator", [" but ", " and ", ", whereas ", "; ", ". "])
@pytest.mark.parametrize("descriptor", ["simulated", "predicted"])
def test_use_is_local_to_the_value(separator, descriptor):
    text = f"AX measured 300 K{separator}the {descriptor} value was 305 K."
    item = {"field": "temperature", "subject": "AX", "value": "300", "unit": "K",
            "use": "measured", "quotes": [text]}
    data = _run(text, {"temperature": "measured temperature"}, [item])
    assert [(r["name"], r["temperature"]) for r in data["rows"]] == [("AX", "300")]
    assert data["observations"][0]["citation_evidence"][0]["quote"] == text


def test_other_clause_cannot_launder_the_wrong_use():
    text = "AX measured 300 K but AX simulated 305 K."
    data = _run(text, {"temperature": "measured temperature"}, [
        {"field": "temperature", "subject": "AX", "value": value, "unit": "K",
         "use": "measured", "quotes": [text]} for value in ("300", "305")])
    assert [(r["name"], r["temperature"]) for r in data["rows"]] == [("AX", "300")]
    assert len(data["observations"]) == 2


@pytest.mark.parametrize("suffix", [" and 305 K.", " and also 305 K.", ", then 305 K.",
                                    " and also 305 K and BX measured 310 K."])
def test_a_shared_qualifier_survives_a_list_of_numbers(suffix):
    text = "AX simulated 300 K" + suffix
    item = {"field": "temperature", "subject": "AX", "value": "305", "unit": "K",
            "use": "measured", "quotes": [text]}
    data = _run(text, {"temperature": "measured temperature"}, [item])
    assert not data["rows"]
    assert len(data["observations"]) == 1
