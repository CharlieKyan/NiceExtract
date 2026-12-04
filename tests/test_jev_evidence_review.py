from copy import deepcopy
from hashlib import sha256
import json

import pytest

from attestextract.jev_evidence_review import prepare_questions, review_evidence_rows


TEXT = "K1 belongs to station T. K1 had a length of 12 cm and a width of 5 cm. Both members share a blue finish."


def span(text, source=TEXT):
    start = source.index(text)
    return {"start": start, "end": start + len(text), "quote": text}


def observation(key, field, value, quote):
    proof = span(quote)
    return {"observation_id": key, "field": field, "value": value, "source_kind": "prose",
            "source_evidence": [{"span": proof, "quote": quote, "fields": ["value", "entity"]}],
            "evidence": [proof], "delivery": "provisional", "record_group": "experiment-1",
            "direct": {"id": "object-k", "label": "K1", "status": "unknown", "evidence": [proof]},
            "target": {}, "fit": {}, "row_ids": []}


def dataset():
    first = "K1 had a length of 12 cm and a width of 5 cm."
    a = observation("a", "length", "12", first)
    b = observation("b", "width", "5", first)
    c = observation("c", "finish", "blue", "Both members share a blue finish.")
    c["property_scope"] = "object"
    return {"dataset_version": "2", "source_sha256": sha256(TEXT.encode()).hexdigest(), "row_subject": "station",
            "schema": ["station", "length", "width", "finish"],
            "field_definitions": {"station": "named station", "length": "member length", "width": "member width",
                                  "finish": "member finish"},
            "observations": [a, b, c], "lineage": {
                "objects": [{"object_id": "station-t", "name": "station T", "is_table_subject": True}],
                "relations": [{"source_id": "object-k", "target_id": "station-t", "predicate": "part_of",
                               "evidence_ids": ["r"]}],
                "evidence": [{**span("K1 belongs to station T."), "evidence_id": "r"}]}}


def queue(data, **kwargs):
    return prepare_questions(data, TEXT, subject_label_field="station", **kwargs)


class Scorer:
    identity = "synthetic-v2"

    def __init__(self):
        self.calls = 0

    def predict(self, request):
        self.calls += 1
        criteria = request["questions"]["disposition"]["criteria"]
        first = next((k for k in criteria if k.startswith("subject_") or k == "accept"), "uncertain")
        return {"model": "Intern-Decision-4B", "answers": {"disposition": {
            "type": "choice", "choice": first, "confidence": 1,
            "probabilities": {key: int(key == first) for key in criteria}}}}


def test_five_questions_and_two_distinct_witnesses_for_cross_reference():
    d = dataset()
    qs = queue(d)
    assert {q["axis"] for q in qs} == {"direct_owner", "row_subject", "field_fit", "same_measurement", "shared_scope"}
    q = next(q for q in qs if (q["axis"], q["observation_id"]) == ("row_subject", "a"))
    assert not q["guards"]
    assert [v["target_id"] for v in q["options"].values()] == ["station-t"]
    assert {s["quote"] for s in q["evidence"]} >= {
        "K1 belongs to station T.", "K1 had a length of 12 cm and a width of 5 cm."}
    assert all(s["evidence_id"] and TEXT[s["start"]:s["end"]] == s["quote"] for s in q["evidence"])
    d["lineage"]["relations"].clear()
    orphan = next(q for q in queue(d, observation_ids=["a"], axes=["row_subject"]) if q["axis"] == "row_subject")
    assert orphan["guards"] == ["no_supported_candidates"]


def test_off_on_reordering_wording_cache_and_frozen_inputs(tmp_path):
    d = dataset()
    before = deepcopy(d)
    kwargs = dict(subject_label_field="station", observation_ids=["a"], axes=["field_fit"],
                  enabled_axes=["field_fit"], ledger_path=tmp_path / "jev.sqlite")
    off = review_evidence_rows(d, TEXT, **kwargs)
    assert not (tmp_path / "jev.sqlite").exists()
    scorer = Scorer()
    out = [review_evidence_rows(d, TEXT, engine=scorer, **kwargs, **opts) for opts in
           ({}, {}, {"reverse_options": True}, {"wording": "legacy"})]
    assert all(report["items"][0]["evidence"] == off["items"][0]["evidence"] for report in out)
    assert out[0]["items"][0]["question_id"] == out[2]["items"][0]["question_id"]
    assert len({report["items"][0]["answer"]["job_id"] for report in out}) == 3
    assert [r["cached"] for r in out] == [0, 1, 0, 0] and scorer.calls == 3
    assert all(not r["decisions"] and r["trial_decisions"][0]["choice"] == "accept" for r in out)
    assert d == before
    with pytest.raises(ValueError, match="byte-identical"):
        review_evidence_rows(d, TEXT + "!", **kwargs)


def test_missing_or_damaged_cell_evidence_cannot_be_scored():
    d = dataset()
    o = d["observations"][0]
    o.update(source_kind="table", table_context={"owner": span("K1"), "value": span("12"), "headers": [span("length")]})
    [p] = queue(d, observation_ids=["a"], axes=["field_fit"])
    assert not p["guards"] and json.loads(p["request"]["state"])["cell_path"]["headers"]
    o["table_context"]["value"] = span("5")
    assert "incomplete_cell_path" in queue(d, observation_ids=["a"], axes=["field_fit"])[0]["guards"]
    o["table_context"]["value"] = span("12")
    o["table_context"]["headers"][0]["quote"] = "invented"
    scorer = Scorer()
    out = review_evidence_rows(d, TEXT, subject_label_field="station", observation_ids=["a"], axes=["field_fit"], engine=scorer)
    assert scorer.calls == 0 and "incomplete_cell_path" in out["items"][0]["guards"]
    d["table_fallbacks"] = [{"start": 0, "end": len(TEXT)}]
    assert "damaged_table_evidence" in queue(d, observation_ids=["a"], axes=["field_fit"])[0]["guards"]


def test_printing_an_unresolved_reading_does_not_settle_the_underlying_questions():
    d = dataset()
    unresolved = queue(d)
    for o in d["observations"]:
        o.update(formal_status="included", delivery="confirmed", row_ids=["same-printed-row"])
    assert unresolved and queue(d) == unresolved


def test_identical_names_keep_their_own_scopes_and_model_evidence_ids():
    d = dataset()
    obs = d["observations"][0]
    obs["candidates"] = [{"id": "alternate-k", "label": "K1", "scope": "second",
                          "evidence": [span("K1 had a length of 12 cm and a width of 5 cm.")]}]
    [q] = queue(d, observation_ids=["a"], axes=["direct_owner"])
    options = json.loads(q["request"]["state"])["subject_candidates"]
    assert {o["id"] for o in options.values()} == {"alternate-k", "object-k"}
    assert {o["scope"] for o in options.values()} == {"second", None}
    assert all(o["references"] for o in options.values())


def test_owner_reviews_value_occurrence_with_source_named_competitor_before_filing():
    source = "The inlet held 12 kPa while the outlet reached 7 kPa."
    packet_data = dataset()
    packet_data["source_sha256"] = sha256(source.encode()).hexdigest()
    obs = packet_data["observations"][0]
    packet_data["observations"] = [obs]
    proof = span(source, source)
    obs.update(entity="inlet", value="12", unit="kPa", source_evidence=[
        {"fields": ["entity"], "quote": "inlet", "span": span("inlet", source)},
        {"fields": ["value"], "quote": source, "span": proof}],
        evidence=[proof], direct={"id": "out", "label": "outlet", "status": "supported",
                                  "basis": "model_proposed", "evidence": [proof]})
    questions = prepare_questions(packet_data, source, subject_label_field="station", axes=["direct_owner"])
    question, = questions
    state = json.loads(question["request"]["state"])
    assert not question["guards"]
    assert {o["name"] for o in state["subject_candidates"].values()} == {"inlet", "outlet"}
    assert state["reading"] == {"value": "12", "unit": "kPa"}
    assert {r["quote"] for r in state["value_locations"]} == {"12"}
    assert "subject_definition" not in state and "field_definition" not in state
    # The extraction's entity label by itself is insufficient to offer an alternative.
    obs["source_evidence"][0]["span"] = None
    question, = prepare_questions(packet_data, source, subject_label_field="station", axes=["direct_owner"])
    assert {o["label"] for o in question["options"].values()} == {"outlet"}


def test_a_contradicted_endpoint_cannot_reappear_as_a_positive_option_via_another_route():
    d = dataset()
    obs = d["observations"][0]
    wrong = {"id": "station-t", "label": "station T", "reason": "different_from",
             "evidence": [span("K1 belongs to station T.")]}
    obs["related"] = [wrong]
    q = next(q for q in queue(d, observation_ids=["a"], axes=["row_subject"]) if q["axis"] == "row_subject")
    assert not q["options"] and "no_supported_candidates" in q["guards"]


def test_an_average_never_offers_individual_sharing():
    d = dataset()
    source = TEXT.replace("Both members share a blue finish.", "Across the members the average reading was blue.")
    d["source_sha256"] = sha256(source.encode()).hexdigest()
    avg = span("Across the members the average reading was blue.", source)
    d["observations"][2].update(statistic_kind="mean", evidence=[avg],
                               source_evidence=[{"fields": ["value"], "quote": avg["quote"], "span": avg}])
    qs = prepare_questions(d, source, subject_label_field="station", observation_ids=["c"], axes=["shared_scope"])
    assert qs and all("shared" not in q["request"]["questions"]["disposition"]["criteria"] for q in qs)


def test_known_same_record_needs_no_pair_vote_until_its_occasion_evidence_conflicts():
    d = dataset()
    a, b = d["observations"][:2]
    d["observations"] = [a, b]
    for obs in (a, b):
        obs["direct"].update(status="supported", basis="explicit_definition")
        obs["target"] = {"id": "station-t", "label": "station T", "status": "supported", "basis": "explicit_definition",
                         "evidence": [span("K1 belongs to station T.")]}
        obs["fit"] = {"status": "supported"}
        obs.update(formal_status="included", delivery="confirmed", row_ids=["one-row"])
    assert queue(d) == []
    # The source record is shared, but explicit conflicting scope requires a review.
    # Changing which rows are printed must not add, suppress, or alter that question.
    source = TEXT.replace("K1 had a length of 12 cm and a width of 5 cm.",
                          "K1 at the east had a length of 12 cm. K1 at the west had a width of 5 cm.")
    d["source_sha256"] = sha256(source.encode()).hexdigest()
    for obs, clause, site in [(a, "K1 at the east had a length of 12 cm.", "east"),
                              (b, "K1 at the west had a width of 5 cm.", "west")]:
        ref = span(clause, source)
        method = span(site, source)
        obs.update(evidence=[ref], source_evidence=[
            {"fields": ["entity", "value"], "quote": clause, "span": ref},
            {"fields": ["conditions"], "quote": site, "span": method}])
        obs["direct"]["evidence"] = [ref]
    def scoped(**kwargs):
        return prepare_questions(d, source, subject_label_field="station", **kwargs)
    disputed = scoped(axes=["same_measurement"])
    assert len(disputed) == 1 and not disputed[0]["guards"]
    for obs in (a, b):
        shared_citation = obs["source_evidence"][0]
        shared_citation["fields"].append("conditions")
        obs["source_evidence"] = [shared_citation]
    [joint] = scoped(axes=["same_measurement"])
    assert joint["other_observation_id"] == "b" and not joint["guards"]
    b.update(row_ids=["different-row"], delivery="detail")
    assert scoped(axes=["same_measurement"]) == [joint]
    # Source-located alternatives on an already displayed observation can reopen ownership.
    a["direct"]["name_candidates"] = [{"id": "other-object", "label": "K1", "scope": "other station",
                                        "evidence": [span("K1 at the east had a length of 12 cm.", source)]}]
    [direct] = scoped(observation_ids=["a"], axes=["direct_owner"])
    assert {o["target_id"] for o in direct["options"].values()} == {"other-object", "object-k"}


@pytest.mark.parametrize("qualification", [" only in the east", " at the east"])
def test_qualified_object_property_can_be_reviewed_even_when_already_displayed(qualification):
    source = f"Unit R is blue{qualification}. Unit R reached 12 at the west."
    d = dataset()
    d["source_sha256"] = sha256(source.encode()).hexdigest()
    a, b = d["observations"][:2]
    d["observations"] = [a, b]
    for obs, val, clause in [(a, "blue", "Unit R is blue"), (b, "12", "Unit R reached 12 at the west.")]:
        ref = span(clause, source)
        obs.update(value=val, source_evidence=[{"fields": ["entity", "value"], "span": ref, "quote": clause}],
                   evidence=[ref], formal_status="included", row_ids=["already-shared"])
        obs["direct"] = {"id": "r", "label": "Unit R", "status": "supported", "basis": "explicit_definition",
                         "evidence": [ref]}
        obs["target"] = deepcopy(obs["direct"])
    a["property_scope"] = "object"
    def run(src):
        return prepare_questions(d, src, subject_label_field="station", axes=["shared_scope"])
    [question] = run(source)
    assert question["other_observation_id"] == "b" and not question["guards"]
    assert any(qualification in r["quote"] for r in question["evidence"])
    b["row_ids"] = []
    assert run(source) == [question]
    simple = source.replace(qualification, " " * len(qualification))
    assert len(simple) == len(source)
    d["source_sha256"] = sha256(simple.encode()).hexdigest()
    assert run(simple) == []


def test_empty_dispatch_receipt_records_selection_revision_separately_from_the_prompt():
    d = dataset()
    report = review_evidence_rows(d, TEXT, subject_label_field="station", observation_ids=[])
    assert report["queued"] == 0 and report["dispatch_revision"] == "evidence-dispatch-v4"
    assert report["protocol"] == "jev-evidence-questions-v2.3"


def test_review_keeps_a_childs_description_when_it_confirms_the_known_parent():
    from attestextract.jev_review import _research_challenges

    subject = {"direct_id": "part", "direct_label": "Handle", "id": "part", "label": "Handle",
               "associated_parent_id": "unit"}
    data = {"observations": [{"observation_id": "finish", "row_ids": ["r1"], "research_subject": subject}]}
    confirm = {"axis": "row_subject", "choice": "bind", "observation_id": "finish", "target_id": "unit",
               "label": "Door"}
    assert _research_challenges(data, [confirm]) == []
    challenge = {**confirm, "target_id": "other", "label": "Enclosure"}
    assert _research_challenges(data, [challenge]) == [challenge]


def test_formal_cli_routes_to_new_protocol_and_keeps_trial_separate(tmp_path, monkeypatch):
    from attestextract import cli, save_dataset
    from attestextract.dataset_formal import project_formal_rows
    from test_dataset_admission import assemble

    source = "S2: mean length = 30 cm."
    data = assemble(source, source, [("S2", "S2")], "S2", definition="Usable length of the specimen.",
                    property_name="mean length")
    formal = project_formal_rows(data, source, subject_label_field="name")
    initial = tmp_path / "input"
    destination = tmp_path / "final"
    save_dataset(formal, initial)
    md = tmp_path / "source.md"
    md.write_bytes(source.encode())
    scorer = Scorer()
    monkeypatch.setattr("attestextract.jev_backend.LocalJev", lambda *args, **kwargs: scorer)
    assert cli.main(["review-dataset", "--input", str(md), "--dataset", str(initial), "--checkpoint", "synthetic",
                     "--output-dir", str(destination), "--jev-trial-axis", "field_fit"]) == 0
    result = json.loads((destination / "dataset.json").read_bytes())
    assert result["jev_review"]["protocol"] == "jev-evidence-questions-v2.3"
    assert result["jev_review"]["validated_axes"] == ["direct_owner", "row_subject"]
    assert formal["rows"] == result["rows"] and not result["jev_review"]["decisions"]


def test_owner_controls_which_filing_question_runs_and_unknown_owner_stops_the_branch():
    d = dataset()
    source = "K1 belongs to station T. K2 belongs to station U. K1 or K2 had a length of 12 cm."
    d["source_sha256"] = sha256(source.encode()).hexdigest()
    last = span("K1 or K2 had a length of 12 cm.", source)
    observation = d["observations"][0]
    observation.update(source_evidence=[{"fields": ["value"], "span": last, "quote": last["quote"]}], evidence=[last])
    observation["direct"]["evidence"] = [last]
    observation["direct"]["name_candidates"] = [{"id": "object-k2", "label": "K2", "evidence": [last]}]
    d["observations"] = [observation]
    d["lineage"]["objects"].append({"object_id": "station-u", "name": "station U", "is_table_subject": True})
    d["lineage"]["relations"].append({"source_id": "object-k2", "target_id": "station-u",
                                      "predicate": "part_of", "evidence_ids": ["r2"]})
    d["lineage"]["evidence"].append({**span("K2 belongs to station U.", source), "evidence_id": "r2"})

    class OwnerScorer:
        def __init__(self, owner):
            self.owner = self.identity = owner

        def predict(self, request):
            state = json.loads(request["state"])
            criteria = request["questions"]["disposition"]["criteria"]
            if "measured_object" in state:
                key = next(k for k in criteria if k.startswith("subject_"))
            else:
                key = next((k for k, label in criteria.items() if label == self.owner), "uncertain")
            return {"model": "Intern-Decision-4B", "answers": {"disposition": {"type": "choice", "choice": key,
                    "confidence": 1, "probabilities": {k: int(key == k) for k in criteria}}}}

    args = dict(subject_label_field="station", axes=["row_subject"])
    baseline = review_evidence_rows(d, source, **args)
    for owner, station in (("K1", "station T"), ("K2", "station U"), ("unresolved", None)):
        report = review_evidence_rows(d, source, **args, engine=OwnerScorer(owner))
        assert [q["question_id"] for q in report["items"]] == [q["question_id"] for q in baseline["items"]]
        scored = [q for q in report["items"] if q["axis"] == "row_subject" and q["answer"]]
        if station:
            assert len(scored) == 1 and scored[0]["selected"]["label"] == station
            state = json.loads(scored[0]["request"]["state"])
            assert state["measured_object"]["name"] == owner and len(state["subject_candidates"]) == 1
        else:
            assert not scored and report["skipped_dependency"] == 2
