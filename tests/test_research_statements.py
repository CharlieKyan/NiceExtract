import json

from attestextract.dataset_statement_review import checked_statements, supported_statement
from attestextract.jev_review import _research_challenges


def check(source, **change):
    fields = {"temperature": "Temperature of the panel", "mass": "Mass of the panel"}
    pack = {"fields": fields, "sentences": [{"sentence": 1, "start": 0, "end": len(source),
                                             "quote": source, "already_extracted": []}]}
    finding = {"field": "temperature", "sentence": 1, "entity": "Panel A", "value": "decreased",
               "source_property": "temperature", **change}
    readings = checked_statements(source, pack, json.dumps({"findings": [finding]}))
    return [r for r in readings if supported_statement(r["field"], fields[r["field"]], r["entity"], r["value"],
                                                       r["source_property"], source, r["conditions"], [])]


def test_independent_claims_keep_their_owner_property_and_polarity():
    source = "Panel A temperature increased while Panel B temperature decreased."
    assert not check(source)
    assert not check(source, entity="Panel B", field="mass")
    assert check(source, entity="Panel B")[0]["value"] == "decreased"
    source = "Panel A temperature did not increase compared to the control."
    assert check(source, value="increase")[0]["value"] == "not increase"
    source = "Panel A temperature risk increased compared to the control."
    assert not check(source, value="risk increased")


def test_reading_keeps_its_own_preceding_condition_verbatim():
    source = "At 30 K, Panel A temperature decreased; at 10 K, Panel B temperature increased."
    item, = check(source, conditions="30 Kelvin")
    assert item["conditions"] == "At 30 K"
    assert item["quote"] == source and "Panel B" not in item["conditions"]


def test_explicit_causal_chain_retains_its_condition_without_crossing_another_arm():
    source = "As load increased, current rose in turn, therefore Panel A temperature decreased."
    item, = check(source, conditions="As load increased")
    assert item["conditions"] == "As load increased" and not item.get("condition_uncertain")
    separate = source.replace("in turn,", "in turn;")
    item, = check(separate, conditions="As load increased")
    assert item["conditions"] is None and item["condition_uncertain"]


def test_excluded_description_and_independent_component_fields_must_share_actual_source():
    from attestextract.dataset_research_fit import compound_field_conflicts

    first = "Rotor A mass is low and torque is high."
    second = "Rotor B mass is low and torque is high."
    source = first + " " + second

    def observed(oid, field, value, quote, *, prop=None, excluded=False):
        start = source.index(quote)
        return {"observation_id": oid, "field": field, "value": value, "source_kind": "prose",
                "value_role": "description", "source_property": prop, "citation_status": "located",
                "fit": {"status": "contradicted" if excluded else "supported"}, "field_excluded": excluded,
                "source_evidence": [{"fields": ["value"], "quote": quote,
                                     "span": {"start": start, "end": start + len(quote)}}]}

    target = observed("a", "material", "mass is low and torque is high", first)
    rejected = observed("b", "material", "Rotor B mass is low and torque is high", second, excluded=True)
    mass = observed("c", "mass", "low", second, prop="mass")
    torque = observed("d", "torque", "high", second, prop="torque")
    assert set(compound_field_conflicts(source, [target, rejected, mass, torque])) == {"a"}
    assert not compound_field_conflicts(source, [target, mass, torque])
    assert not compound_field_conflicts(source, [target, rejected, mass, {**torque, "source_evidence": target["source_evidence"]}])


def test_person_selected_by_review_cannot_promote_an_empty_result_cell():
    data = {"observations": [
        {"observation_id": "a", "row_ids": [], "formal_status": "pending"},
        {"observation_id": "b", "row_ids": ["r"], "research_subject": {"label": "Rotor", "direct_label": "P1"}}]}
    new_cell = {"observation_id": "a", "axis": "direct_owner", "choice": "bind", "label": "P2", "job_id": "1"}
    agrees = {**new_cell, "observation_id": "b", "label": "P1", "job_id": "2"}
    disputes = {**agrees, "choice": "outside", "job_id": "3"}
    assert _research_challenges(data, [new_cell, agrees, disputes]) == [disputes]


def test_parent_name_is_independently_mentioned_in_this_passage():
    from attestextract.dataset_research import _local_named_parent

    source = "Unit X was selected. Unit X bearing stiffness was 12."
    identity = {"start": 0, "end": 6, "quote": "Unit X"}
    offset = source.index("Unit X bearing")
    reading = {"start": offset, "end": len(source), "quote": source[offset:]}
    names = [("Unit X", "X", identity)]
    assert _local_named_parent(source, "Unit X bearing", [reading], names) == ("Unit X", "X", identity)
    assert not _local_named_parent(source, "Unit XZ", [reading], names)
    assert not _local_named_parent(source, "Unit X bearing", [reading], [])
