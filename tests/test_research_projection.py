from copy import deepcopy

import pytest

from niceextract import extract
from niceextract.backends import ReplayBackend
from niceextract.dataset_formal import pre_formal_dataset, project_formal_rows
from niceextract.dataset_research import project_research_rows
from test_explanation_filing import filing, reading, view
from test_formal_value_occurrence import record


def project(data, source):
    return project_research_rows(data, source, subject_label_field="name")


def test_scoped_simulation_preserves_source_input_and_formal_replay():
    result = "Unit B peak voltage reached 17 V."
    setting = "Unit B supplied voltage was set to 5 V."
    measured = "Unit B peak voltage reached 15 V."
    source = f"## 1 Parameter study\nAll cases were simulated.\n## 1.1 Results\n{result} {setting}\n## 2 Field work\n{measured}"
    readings = [record("voltage", "Unit B", n, "V", quote)
                for n, quote in [("17", result), ("5", setting), ("15", measured)]]
    readings[1]["reported_use"] = "model_input"
    backend = ReplayBackend([{"records": []}, {"records": readings[:2]}, {"records": readings[2:]}])
    raw = extract(source, field_list={"name": "Unit", "voltage": "Voltage"}, prompt_description="Keep voltage readings.",
                  observation_protocol="source-v2", backend=backend,
                  dataset_options={"subject_label_field": "name"}, table_mode="text").dataset
    data = project(raw, source)
    observations = {o["value"]: o for o in data["observations"]}
    result_obs = observations["17"]
    assert (result_obs["reported_use"], result_obs["measurement_use"]) == ("measured", "model_output")
    assert "All cases were simulated." in [s["quote"].strip() for s in result_obs["research_use_evidence"]]
    assert observations["5"]["measurement_use"] == "model_input"
    assert observations["15"]["measurement_use"] == "measured"
    for proof in result_obs["research_use_evidence"]:
        assert source[proof["start"]:proof["end"]] == proof["quote"]
    assert project(data, source) == data
    assert pre_formal_dataset(data) == raw
    assert project_formal_rows(data, source, subject_label_field="name") == project_formal_rows(
        raw, source, subject_label_field="name")
    with pytest.raises(ValueError):
        project(data, source + "X")


def test_ambiguous_parent_yields_a_single_reading_with_source_bearing_and_candidates():
    assertion = "Bearing B7 temperature reached 60 °C."
    source = assertion + " Records list motor M4 and motor M9 as possible owners."
    relation = {"alternatives": [filing(name, source) for name in ("motor M4", "motor M9")]}
    raw = view([{**reading(quote=source, relation=relation), "name_handling": "uncertain"}], source)
    data = project(raw, source)
    assert data["rows"] == [{"name": "Bearing B7", "temperature": "60"}]
    obs, = data["observations"]
    assert obs["research_subject"]["alternatives"] == ["motor M4", "motor M9"]
    assert obs["research_subject"]["basis"] == "unknown"
    assert obs["formal_status"] == "pending"


def test_substring_and_unrelated_parent_mention_do_not_reassign_a_reading():
    from niceextract.dataset_research import _parent

    first = "Coated plate P reached 60 °C."
    second = "The untreated plate P was stored separately."
    source = first + " " + second
    refs = [{"start": source.index(q), "end": source.index(q) + len(q), "quote": q} for q in (first, second)]
    obs = {"target": {"label": "plate P", "status": "supported", "reason": "sample_of",
                      "relation_evidence": refs}, "field": "temperature"}
    assert _parent(obs, "Coated plate P", source, refs[:1]) == ("Coated plate P", None, [], refs[:1])


@pytest.mark.parametrize('variant', ['Panel M-7', 'Panel M(2)', 'Panel M [Lot 7]', 'Panel M - 7', 'Panel M /7',
                                     'Panel M 7', 'Panel M Blue', 'Panel M bearing', "Panel M's replacement", "Panel M's competitor"])
def test_variant_name_and_condition_stay_on_the_variant_in_main_table_and_query(variant):
    from niceextract import query_dataset

    first = "Panel M was tested in air."
    second = f"{variant} used helium at 80 K."
    source = f"{first} {second}"
    records = [record("name", "Panel M", "Panel M", None, first),
               record("name", variant, variant, None, second),
               record("gas", variant, "helium", None, second, "80 K")]
    raw = view(records, source, fields={"name": "Panel name", "gas": "Reported gas"}, row_subject=None)
    data = project(raw, source)
    assert data["rows"] == [{"name": variant, "gas": "helium"}]
    found, = query_dataset(data, variant, field="gas", self_only=True)
    assert (found["value"], found["conditions"]) == ("helium", "80 K")
    assert not query_dataset(data, "Panel M", field="gas", self_only=True)


@pytest.mark.parametrize('variant', ['Panel M-7', 'Panel M /7', 'Panel M(2)', 'Panel M [Lot 7]'])
def test_short_model_label_cannot_stand_for_an_unlisted_variant(variant):
    first = "Panel M was tested in air."
    second = f"{variant} used helium at 80 K."
    source = f"{first} {second}"
    records = [record("name", "Panel M", "Panel M", None, first),
               record("gas", "Panel M", "helium", None, second, "80 K")]
    data = project(view(records, source, fields={"name": "Panel name", "gas": "Reported gas"}, row_subject=None), source)
    assert not any(row.get('gas') == 'helium' and row['name'] == 'Panel M' for row in data['rows'])


def test_filing_a_numeric_reading_requires_applicability_and_distinct_names():
    from niceextract.dataset_research import _parent

    source = "Panel/P2 was installed at P23. Disc D was machined from block B."
    first, second = source.split(". ", 1)
    def parent(direct, label, text, application):
        start = source.index(text)
        ref = {"start": start, "end": start + len(text), "quote": text}
        obs = {"field": "rate", "numeric_value": {"value": "30"}, "target": {
            "label": label, "status": "supported", "reason": "sample_of", "field_applicability": application,
            "relation_evidence": [ref]}}
        return _parent(obs, direct, source, [ref])[0]

    assert parent("Panel/P2", "P2", first, "included") == "Panel/P2"
    assert parent("Disc D", "block B", second, "unknown") == "Disc D"
    assert parent("Disc D", "block B", second, "included") == "block B"


@pytest.mark.parametrize(("sentence", "value", "expected"), [
    ("Unit B voltage was approximately 17 V.", "17", {"qualifier": "approximately"}),
    ("Unit B voltage was less than 17 V.", "17", {"bound_operator": "<"}),
    ("About 5 V was supplied; Unit B voltage reached 17 V.", "17", {}),
])
def test_export_keeps_the_qualifier_of_this_value(sentence, value, expected):
    from niceextract.dataset_io import dataset_annotation

    item = record("voltage", "Unit B", value, "V", sentence)
    dataset = view([item], sentence, fields={"name": "Unit", "voltage": "Voltage"}, row_subject=None)
    exported = dataset_annotation(project(dataset, sentence))["records"][0]["fields"]["voltage"][0]
    assert {k: exported[k] for k in ("qualifier", "bound_operator") if k in exported} == expected


def test_explicit_measurements_only_moves_model_input_to_its_owners_note():
    src = "Unit A voltage was set to 8 V."
    item = {**record("voltage", "Unit A", "8", "V", src), "reported_use": "model_input"}
    raw = view([item], src, fields={"name": "Unit", "voltage": "Voltage, measured values only"}, row_subject=None)
    data = project(raw, src)
    row, = data["rows"]
    assert row == {"name": "Unit A", "voltage": None}
    note, = data["lineage"]["rows"][0]["research_notes"]
    assert (note["source_property"], note["value"], note["unit"], note["evidence"][0]["quote"]) == ("voltage", "8", "V", src)


def test_dimensionless_ratio_of_two_directional_quantities_cannot_fill_quantity_column():
    src = "Panel P had longitudinal stiffness/transverse stiffness of 0.7."
    item = {**record("stiffness", "Panel P", "0.7", None, src),
            "source_property": "longitudinal stiffness/transverse stiffness", "reported_use": "model_input"}
    raw = view([item], src, fields={"name": "Panel", "stiffness": "Stiffness of the specimen"}, row_subject=None)
    assert all(r["stiffness"] is None for r in project(raw, src)["rows"])
    ratio = deepcopy(raw)
    ratio["field_definitions"]["stiffness"] = "longitudinal stiffness/transverse stiffness"
    assert any(r["stiffness"] == "0.7" for r in project(ratio, src)["rows"])


def test_repeated_merged_headers_require_the_actual_row_band_owner_and_case_sensitive_unit():
    from niceextract.dataset_research_table import ResearchTables

    source = ("<table><tr><td>Specimen</td><td colspan='2'>Stiffness / kPa</td></tr>"
              "<tr><td>Panel A</td><td colspan='2'>7.0</td></tr>"
              "<tr><td>Specimen</td><td colspan='2'>Stiffness / MPa</td></tr>"
              "<tr><td>Panel B</td><td colspan='2'>7.0</td></tr></table>")
    tables = ResearchTables(source)

    def span(row, col):
        return tables.grid.quote(tables.grid.cells[f"table-0001-r{row:04d}-c{col:04d}"])

    def evidence(field, row, col):
        citation = span(row, col)
        return {"fields": [field], "span": {k: citation[k] for k in ("start", "end")},
                "ref": citation["ref"], "quote": citation["quote"]}

    obs = {"entity": "Panel B", "value": "7.0", "unit": "MPa", "source_property": "Stiffness",
           "table_context": {"value": span(3, 1), "gap": "merged_value_scope_requires_review"},
           "source_evidence": [evidence("entity", 3, 0), evidence("value", 3, 1), evidence("unit", 2, 1)]}
    owner, refs, route = tables.evidence(obs)
    assert (owner["quote"], route) == ("Panel B", "merged_header")
    assert span(2, 1) in refs and span(0, 1) not in refs
    assert tables.evidence({**obs, "unit": "mPa"}) is None
    wrong_band = [*obs["source_evidence"][:2], evidence("unit", 0, 1)]
    assert tables.evidence({**obs, "unit": "kPa", "source_evidence": wrong_band}) is None
    wrong_owner = [evidence("entity", 1, 0), *obs["source_evidence"][1:]]
    assert tables.evidence({**obs, "entity": "Panel A", "source_evidence": wrong_owner}) is None


def test_a_previous_subjects_number_does_not_ground_the_next_reading():
    src = "Panel A temperature was 10 K, Panel B temperature was 20 K."
    item = record("temperature", "Panel A", "20", "K", src)
    raw = view([item], src, fields={"name": "Panel", "temperature": "Temperature"}, row_subject=None)
    assert all(r["temperature"] != "20" for r in project(raw, src)["rows"])


def test_named_container_as_field_value_is_searchable_without_becoming_its_own_row():
    from niceextract import query_dataset

    src = "Bearing B7 is located within System M4."
    item = {**record("assembly", "Bearing B7", "System M4", None, src),
            "name_handling": "related", "row_relation": filing("System M4", src)}
    fields = {"name": "Row object", "assembly": "Assembly containing this object"}
    data = project(view([item], src, row_subject="Named bearings", fields=fields), src)
    assert data["rows"] == [{"name": "Bearing B7", "assembly": "System M4"}]
    direct, = query_dataset(data, "Bearing B7")
    child, = query_dataset(data, "System M4")
    assert child["observation_id"] == direct["observation_id"]
    assert child["query_scope"] in {"associated", "descendant"}


def test_differential_label_applies_to_the_correct_occurrence_in_a_sentence():
    from niceextract.dataset_research_fit import _relative_difference

    src = "样品甲温度为50 K，相比基准高出10 K。"
    values = [record("temperature", "样品甲", v, "K", src) for v in ("50", "10")]
    raw = view(values, src, fields={"name": "样品", "temperature": "绝对温度"}, row_subject=None)
    first, difference = raw["observations"]
    assert _relative_difference(first, "绝对温度", src) is None
    assert _relative_difference(difference, "绝对温度", src)["quote"] == src


def test_independent_calculation_at_same_value_does_not_corroborate_other_object():
    from niceextract.dataset_research import _reuse_of

    first = "Panel A temperature was 10 K."
    second = "Panel B used this value for a separate calibration at 10 K."
    src = first + " " + second
    objs = [record("temperature", "Panel A", "10", "K", first),
            {**record("temperature", "Panel B", "10", "K", second), "reported_use": "model_input"}]
    raw = view(objs, src, fields={"name": "Panel", "temperature": "Temperature"}, row_subject=None)
    measured, calculated = raw["observations"]
    assert not _reuse_of(src, calculated, [measured])


def test_a_rejected_single_owner_keeps_the_cited_collective_statement_as_a_note():
    src = "Panel A and Panel B have a laminated surface."
    obj = record("finish", "Panel A", "laminated surface", None, src)
    raw = view([obj], src, fields={"name": "Panel", "finish": "Reported finish"}, row_subject=None)
    obs, = raw["observations"]
    decision = {"observation_id": obs["observation_id"], "axis": "direct_owner", "choice": "outside",
                "source_sha256": raw["source_sha256"], "job_id": "group-readback",
                "evidence": [{"start": 0, "end": len(src), "quote": src}]}
    data = project_research_rows(raw, src, subject_label_field="name", decisions=[decision])
    row, = data["rows"]
    assert row["finish"] is None and "Panel A" in row["name"]
    saved, = data["observations"]
    assert saved["research_status"] == "note_only" and saved["research_subject"]["basis"] == "unknown"
    note, = data["lineage"]["rows"][0]["research_notes"]
    assert (note["reason"], note["value"], note["evidence"][0]["quote"]) == ("review_disagreement", "laminated surface", src)
