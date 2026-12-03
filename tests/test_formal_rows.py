from copy import deepcopy

import pytest

from attestextract.dataset_formal import pre_formal_dataset, project_formal_rows
from test_explanation_filing import FIELDS, MEASUREMENT, filing, reading, view


def project(dataset, source=MEASUREMENT, **options):
    return project_formal_rows(dataset, source, subject_label_field="name", **options)


def test_sample_measurement_keeps_both_objects_and_frozen_evidence():
    original = view([reading(relation=filing())])
    unchanged = deepcopy(original)
    formal = project(original)
    assert formal["rows"] == [{"name": "motor M4", "temperature": "60"}]
    item, = formal["observations"]
    proof, = formal["lineage"]["rows"]
    assert (item["formal_status"], item["direct"]["label"], item["row_ids"]) == (
        "included", "Bearing B7", [proof["row_id"]])
    assert proof["cell_annotations"]["name"][0]["direct_label"] == "Bearing B7"
    assert proof["cell_annotations"]["temperature"][0]["evidence"][0]["quote"] == MEASUREMENT
    assert proof["cell_routes"]["temperature"]["route"] == "source_link"
    assert formal["annotation_columns"]["temperature"]["route"]
    assert project(formal) == formal
    assert pre_formal_dataset(formal) == original == unchanged
    with pytest.raises(ValueError, match="source"):
        project(original, MEASUREMENT + " ")


def test_ambiguous_reading_is_available_once_in_detail():
    text = "Bearing B7 reached 60 °C. Records list motor M4 and motor M9 as possible owners."
    relation = {"alternatives": [filing(name, text) for name in ("motor M4", "motor M9")]}
    raw = view([{**reading(quote=text, relation=relation), "name_handling": "uncertain"}], text)
    formal = project(raw, text)
    assert not formal["rows"]
    observation, = formal["observations"]
    assert observation["formal_status"] == "pending" and observation["value"] == "60"
    assert [obj["label"] for obj in observation["filing_subjects"]] == ["motor M4", "motor M9"]
    assert observation["row_ids"] == []


def test_name_and_context_cannot_create_rows_but_text_property_can():
    text = "Component Q is made of steel."
    base = {"values": {"entity": "Component Q", "value": "steel", "unit": None, "conditions": None},
            "quotes": {"entity": text, "value": text, "unit": "", "conditions": ""},
            "statement_basis": "reported", "reported_use": "unspecified", "source_property": "material",
            "value_role": "description", "property_scope": "object", "record_type": "material"}
    fields = {"name": "Name of a component", "material": "Its material"}
    raw = view([base], text, row_subject=None, fields=fields)
    assert project(raw, text)["rows"] == [{"name": "Component Q", "material": "steel"}]
    context = project(raw, text, context_fields=["material"])
    assert not context["rows"] and context["observations"][0]["formal_status"] == "context"
    only_name = view([{**base, "record_type": "name", "source_property": "name",
                       "values": {**base["values"], "value": "Component Q"}}], text, row_subject=None, fields=fields)
    names = project(only_name, text)
    assert not names["rows"]
    mention, = names["formal_projection"]["subject_mentions"]
    assert mention["label"] == "Component Q" and mention["evidence"][0]["quote"] == text


def test_repeated_measurements_are_separate_and_group_statistic_cannot_be_distributed():
    raw = view([reading(relation=filing())])
    obs = raw["observations"][0]
    repeat = deepcopy(obs)
    repeat.update(observation_id="second", conditions="2 h")
    raw["observations"].append(repeat)
    formal = project(raw)
    assert len(formal["rows"]) == 2
    assert formal["lineage"]["rows"][1]["context"] == ["2 h"]
    raw["observations"][1]["purpose"] = "aggregate"
    formal = project(raw)
    assert len(formal["rows"]) == 1
    assert formal["observations"][1]["formal_status"] == "group_only"


def test_source_link_does_not_entitle_a_different_property_or_an_aggregate():
    raw = view([reading(relation=filing(application="excluded"))],
               fields={**FIELDS, "temperature": "Mean temperature of the entire motor"})
    data = project(raw)
    assert not data["rows"] and data["observations"][0]["formal_status"] == "excluded"


def _occasion_fixture():
    text = "Unit Q is steel. Unit Q reached 12 at north. Unit Q reached 20 at south. Unit Q had 8 at north."
    fields = {"name": "The unit name", "material": "Material", "depth": "Depth", "ratio": "Ratio"}
    records = []
    for field, value, clause, occasion in (
            ("material", "steel", "Unit Q is steel.", None),
            ("depth", "12", "Unit Q reached 12 at north.", "north"),
            ("depth", "20", "Unit Q reached 20 at south.", "south"),
            ("ratio", "8", "Unit Q had 8 at north.", "north")):
        records.append({"record_type": field,
                        "values": {"entity": "Unit Q", "value": value, "unit": None, "conditions": occasion},
                        "quotes": {"entity": clause, "value": clause, "unit": "", "conditions": clause if occasion else ""},
                        "statement_basis": "reported", "reported_use": "unspecified", "source_property": field,
                        "value_role": "description" if field == "material" else "quantity",
                        "property_scope": "object" if field == "material" else "occasion"})
    data = view(records, text, row_subject=None, fields=fields)
    data["lineage"]["objects"] = [{"object_id": "registered-Q", "name": "Unit Q", "is_table_subject": True}]
    for obs in data["observations"]:
        for end in [obs["direct"], obs["target"], *obs["filing_subjects"]]:
            end["id"] = "registered-Q"
    return data, text


def test_shared_property_retains_one_observation_and_unproven_occasions_stay_separate():
    data, text = _occasion_fixture()
    formal = project(data, text)
    assert {(r["depth"], r["ratio"], r["material"]) for r in formal["rows"]} == {
        ("12", None, "steel"), ("20", None, "steel"), (None, "8", "steel")}
    material = next(o for o in formal["observations"] if o["field"] == "material")
    assert len(material["row_ids"]) == 3
    assert all(p["cells"]["material"] == [material["observation_id"]] for p in formal["lineage"]["rows"])


def test_pair_evidence_can_join_the_specific_readings_but_conflicting_conditions_cannot():
    data, text = _occasion_fixture()
    by_value = {o["value"]: o for o in data["observations"]}
    first, second, ratio = [by_value[v] for v in ("12", "20", "8")]
    def receipt(other):
        return {"source_sha256": data["source_sha256"], "observation_id": ratio["observation_id"],
                "axis": "same_measurement", "choice": "same", "other_observation_id": other["observation_id"],
                "job_id": "synthetic", "evidence": [*ratio["citation_evidence"], *other["citation_evidence"]]}
    joined = project(data, text, decisions=[receipt(first)])
    assert [(r["depth"], r["ratio"]) for r in joined["rows"]] == [("12", "8"), ("20", None)]
    proof = next(p for p in joined["lineage"]["rows"] if "ratio" in p["cells"])
    assert {proof["cell_routes"][f]["route"] for f in ("depth", "ratio")} == {"jev_decision"}
    assert proof["cell_routes"]["ratio"]["job_ids"] == ["synthetic"]
    split = project(data, text, decisions=[receipt(second)])
    assert len(split["rows"]) == 3
    with pytest.raises(ValueError, match="source spans"):
        project(data, text, decisions=[{**receipt(first), "evidence": [{"start": 0, "end": 7, "quote": "unknown"}]}])


def test_auxiliary_column_requires_a_unique_record_and_cannot_invite_another_result():
    data, text = _occasion_fixture()
    # Same structural source row established by the upstream table reader.
    for obs in data["observations"]:
        if obs["value"] in {"8", "12"}:
            obs["record_group"] = "record-north"
    d = project(data, text, context_fields=["ratio"])
    assert {(r["depth"], r["ratio"]) for r in d["rows"]} == {("12", "8"), ("20", None)}
    context = next(o for o in d["observations"] if o["field"] == "ratio")
    assert context["formal_status"] == "context" and len(context["row_ids"]) == 1


def test_duplicate_of_same_source_measurement_stays_in_detail():
    raw = view([reading(relation=filing())])
    clone = deepcopy(raw["observations"][0])
    clone["observation_id"] = "duplicate"
    raw["observations"].append(clone)
    d = project(raw)
    assert len(d["rows"]) == 1
    original, duplicate = d["observations"]
    assert duplicate["formal_duplicate_of"] == original["observation_id"]
    assert duplicate["formal_status"] == "duplicate" and not duplicate["row_ids"]


def test_wrong_value_cell_and_damaged_table_sources_cannot_be_admitted():
    raw, text = _occasion_fixture()
    obs = next(o for o in raw["observations"] if o["value"] == "12")
    def span(word):
        n = text.index(word)
        return {"start": n, "end": n + len(word), "quote": word}
    obs.update(source_kind="table", table_context={"owner": span("Unit Q"), "headers": [span("north")],
                                                 "value": span("20"), "scope": "individual"})
    formal = project(raw, text)
    assert next(o for o in formal["observations"] if o["value"] == "12")["formal_reason"] == "incomplete_cell_path"
    raw["table_fallbacks"] = [{"start": 0, "end": len(text)}]
    blocked = project(raw, text)
    assert not blocked["rows"]
    assert all(o["formal_reason"] == "damaged_table_evidence" for o in blocked["observations"])


def test_registry_name_without_a_local_source_reference_is_not_a_subject():
    raw, text = _occasion_fixture()
    obs = next(o for o in raw["observations"] if o["value"] == "steel")
    raw["lineage"]["objects"].append({"object_id": "wrong", "name": "Unit J", "is_table_subject": True})
    for end in [obs["direct"], obs["target"], *obs["filing_subjects"]]:
        end.update(id="wrong", label="Unit J")
    formal = project(raw, text)
    assert all(row["material"] is None for row in formal["rows"])
    assert next(o for o in formal["observations"] if o["value"] == "steel")["formal_status"] == "pending"


def test_conditional_filing_requires_the_scored_direct_choice_and_audits_both_receipts():
    raw = view([reading(relation=filing())])
    obs, = raw["observations"]
    direct, target = obs["direct"], obs["target"]
    direct["status"] = "unknown"
    obs.update(filing_subjects=[], filing_target_missing=True)
    common = {"choice": "bind", "source_sha256": raw["source_sha256"], "observation_id": obs["observation_id"],
              "evidence": obs["citation_evidence"]}
    who = {**common, "axis": "direct_owner", "job_id": "direct-job", "target_id": direct["id"], "label": direct["label"]}
    where = {**common, "axis": "row_subject", "job_id": "filing-job", "target_id": target["id"], "label": target["label"],
             "requires_direct_id": direct["id"], "requires_direct_job_id": "direct-job"}
    assert not project(raw, decisions=[who, {**where, "requires_direct_job_id": "other-job"}])["rows"]
    admitted = project(raw, decisions=[who, where])
    assert admitted["rows"] == [{"name": "motor M4", "temperature": "60"}]
    proof, = admitted["lineage"]["rows"]
    assert proof["cell_routes"]["temperature"]["job_ids"] == ["direct-job", "filing-job"]
    from attestextract import query_dataset
    item, = query_dataset(admitted, "motor M4")
    assert item["query_scope"] == "associated" and item["query_path"][0]["evidence"]
    assert query_dataset(admitted, "Bearing B7", self_only=True)
