import json

import pytest

from attestextract.dataset_formal import project_formal_rows
from attestextract.jev_evidence_review import review_evidence_rows
from test_explanation_filing import reading, view


class ChooseOwner:
    identity = "synthetic-owner-policy"

    def __init__(self, name):
        self.name = name

    def predict(self, request):
        state = json.loads(request["state"])
        assert "entity" not in state["reading"] and "conditions" not in state["reading"]
        options = request["questions"]["disposition"]["criteria"]
        choice = next((key for key, label in options.items() if label == self.name), "uncertain")
        return {"model": "Intern-Decision-4B", "answers": {"disposition": {"type": "choice",
                "choice": choice, "confidence": 1, "probabilities": {k: int(k == choice) for k in options}}}}


def extract_reading(text):
    return view([reading(entity="Unit A", quote=text)], text, row_subject=None)


@pytest.mark.parametrize("choice,expected", [("Unit A", "Unit A"), ("Unit B", "Unit B"), ("uncertain", None)])
def test_independent_owner_choice_drives_the_row_and_keeps_first_extraction(choice, expected):
    text = "Unit A and Unit B were tested. The latter reached 60 °C."
    dataset = extract_reading(text)
    dataset["lineage"]["objects"].append({"object_id": "b", "name": "Unit B", "is_table_subject": True})
    off = project_formal_rows(dataset, text, subject_label_field="name")
    assert not off["rows"] and off["observations"][0]["formal_reason"] == "direct_owner_unresolved"
    report = review_evidence_rows(off, text, subject_label_field="name", engine=ChooseOwner(choice),
                                  axes=["direct_owner", "row_subject"])
    decision, = report["decisions"]
    assert decision["axis"] == "direct_owner" and report["scored"] == 1
    result = project_formal_rows(off, text, subject_label_field="name", decisions=[decision])
    assert result["observations"][0]["direct"]["label"] == "Unit A"
    if expected:
        assert result["rows"] == [{"name": expected, "temperature": "60"}]
        assert result["lineage"]["rows"][0]["cell_routes"]["temperature"]["route"] == "jev_decision"
    else:
        assert not result["rows"]
        # An abstention may carry stale UI metadata; it still cannot authorize a binding.
        stale = {**decision, "target_id": "b", "label": "Unit B"}
        assert not project_formal_rows(off, text, subject_label_field="name", decisions=[stale])["rows"]


def test_plain_reading_skips_owner_model_while_an_intervening_object_requires_review():
    for text, explicit in [("Unit A reached 60 °C.", True),
                           ("Unit A heated the surrounding oil to 60 °C.", False)]:
        data = project_formal_rows(extract_reading(text), text, subject_label_field="name")
        assert bool(data["rows"]) == explicit
        queue = review_evidence_rows(data, text, subject_label_field="name", axes=["direct_owner", "row_subject"])
        assert bool(queue["queued"]) != explicit


def test_unrepresented_antecedent_and_same_name_different_scope_remain_pending():
    text = "Unit A and Unit B were tested. The latter reached 60 °C."
    data = project_formal_rows(extract_reading(text), text, subject_label_field="name")
    report = review_evidence_rows(data, text, subject_label_field="name", axes=["direct_owner"], engine=ChooseOwner("Unit A"))
    assert not data["rows"] and not report["scored"] and "missing_reference_alternative" in report["items"][0]["guards"]
    text = "Unit A reached 60 °C."
    data = extract_reading(text)
    obs, = data["observations"]
    obs["direct"]["scope"] = "north"
    data["lineage"]["objects"].append({"object_id": "south-a", "name": "Unit A", "scope": "south", "is_table_subject": True})
    projected = project_formal_rows(data, text, subject_label_field="name")
    report = review_evidence_rows(projected, text, subject_label_field="name", axes=["direct_owner"])
    assert not projected["rows"] and "unwitnessed_scope" in report["items"][0]["guards"]


def test_local_clause_with_named_owner_does_not_borrow_the_neighboring_result():
    text = "Two units were tested; Unit A reached 60 °C; Unit B reached 41 °C."
    data = extract_reading(text)
    data["lineage"]["objects"].append({"object_id": "b", "name": "Unit B", "is_table_subject": True})
    projected = project_formal_rows(data, text, subject_label_field="name")
    assert projected["rows"] == [{"name": "Unit A", "temperature": "60"}]
    report = review_evidence_rows(projected, text, subject_label_field="name", axes=["direct_owner", "row_subject"])
    assert report["queued"] == 0
