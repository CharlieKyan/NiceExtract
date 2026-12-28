import csv

import pytest

from niceextract import extract, query_dataset
from niceextract.backends import ReplayBackend
from niceextract.dataset_io import dataset_annotation, save_dataset


def test_reread_procedure_requires_an_independent_role_at_the_same_occurrence():
    from niceextract.dataset_experiment_settings import reread_procedure

    sentence = 'Leak checks were performed in a sealed chamber.'
    source = sentence + ' ' + sentence
    span = {'start': 0, 'end': len(sentence), 'quote': sentence}
    evidence = {'fields': ['value'], 'quote': sentence, 'span': span}
    obs = {'field': 'apparatus', 'value': 'sealed chamber', 'source_evidence': [evidence],
           'reading_review': {'evidence': span}, 'binding_status': 'as_extracted', 'source_kind': 'prose',
           'measurement_use': 'process_setting', 'statement_basis': 'reported'}
    role = {'field': 'method', 'value': 'Leak checks', 'entity': 'Pump Q', 'subject_id': 'pump',
            'binding_status': 'supported', 'target_match': 'supported', 'fit': {'status': 'supported'},
            'source_evidence': [evidence]}
    data = {'source_sha256': 'source', 'identity_fields': ['specimen'], 'observations': [role],
            'lineage': {'objects': [{'object_id': 'pump', 'is_table_subject': True}]}}
    record = {'label': 'Leak checks', 'direct_label': 'Leak checks', 'evidence': [span]}
    placement = reread_procedure(data, source, obs, record, [])
    assert (placement['label'], placement['occasion_label'], placement['record_level']) == (None, 'Leak checks', 'experiment')
    assert not reread_procedure(data, source, obs, record, [('Leak checks', 'Leak checks', span)])
    role['source_evidence'] = [{**evidence, 'span': {**span, 'start': len(sentence)+1, 'end': len(source)}}]
    assert not reread_procedure(data, source, obs, record, [])


@pytest.mark.parametrize(('source','expected'), [
    ('Both K1 and K2 used helium.', True),
    ('Results for K1 and K2 indicate that both devices used helium.', True),
    ('K1和K2均采用氦气。', True),
    ('K1 and K2 used helium.', False),
    ('Both K1 and K2 used helium except during calibration.', False),
    ('Both K1 and K2 used argon; K1 used helium.', False),
    ('Both K1 and K2 used helium jointly.', False),
    ('No evidence that both K1 and K2 used helium.', False),
    ('The claim that both K1 and K2 used helium was refuted.', False),
    ('Both K1 and K2 used helium-free gas.', False),
    ('Results for K1 and K2 indicate that both controls used helium.', False),
])
def test_only_a_distributive_predicate_places_the_reading_on_both_subjects(source,expected):
    from niceextract.dataset_experiment_settings import paired_names, shared_description

    pair, value = ('K1和K2','氦气') if '氦气' in source else ('K1 and K2','helium')
    span = {'start':0, 'end':len(source), 'quote':source}
    obs = {'field':'material', 'entity':pair, 'value':value, 'source_kind':'prose', 'statement_basis':'reported',
           'source_evidence':[{'fields':['value'],'quote':source,'span':span}]}
    record = {'label':pair, 'direct_label':pair, 'direct_id':'pair', 'evidence':[span]}
    members = paired_names(pair, {'K1','K2'})
    mentions = {m:[(span,True)] for m in members}
    assert [r['label'] for r in shared_description(source, obs, record, members, mentions, {'device'})] == (['K1','K2'] if expected else [])
    for rejected_or_distant in ([(span,False)], [({**span,'start':len(source),'end':len(source)+1},True)], []):
        assert not shared_description(source, obs, record, members, {**mentions,'K1':rejected_or_distant}, {'device'})
    assert not paired_names(pair, {'K1'})


def setting_case(statement, participation="", names=()):
    records = []
    def add(field, value, entity, quote, unit=None):
        records.append({"record_type": field, "values": {"entity": entity, "value": value,
                        "unit": unit, "conditions": None}, "quotes": {"value": quote, "unit": quote if unit else "",
                        "entity": quote if entity else "", "conditions": ""}, "statement_basis": "reported",
                        "reported_use": "process_setting" if field == "pressure" else "unspecified",
                        "source_property": field, "name_handling": "as_reported" if entity else "uncertain",
                        "row_relation": None})
    for name in names:
        add("name", name, name, participation or statement)
    add("pressure", "8", None, statement, "kPa")
    source = (statement + " " + participation).strip()
    data = extract(source, {"columns": {"name": "Sample name", "pressure": "pressure"},
                   "row_definition": "One row per sample."},
                   observation_protocol="source-v2", backend=ReplayBackend([{"records": records}]),
                   progress="quiet").dataset
    records = [r for r in dataset_annotation(data)["records"] if r["fields"].get("pressure")]
    return data, source, records


def test_experiment_only_is_in_main_table_with_no_invented_sample(tmp_path):
    data, source, rows = setting_case("The pressure in Run R1 was 8 kPa.")
    row, = rows
    assert (row["entity"], row["record_level"], row["occasion_label"]) == (None, "experiment", "Run R1")
    assert row["fields"]["pressure"][0]["value"] == "8"
    assert query_dataset(data, "Run R1", field="pressure")
    save_dataset(data, tmp_path / "out")
    with (tmp_path / "out/main.csv").open(encoding="utf-8-sig", newline="") as stream:
        exported, = csv.DictReader(stream)
    assert (exported["name"], exported["记录层级"], exported["实验出处"]) == ("", "实验", "Run R1")
    assert "pressure [" in exported["出处位置"]


def test_named_run_assigns_setting_to_each_explicit_participant():
    data, source, rows = setting_case("The pressure in Run R1 was 8 kPa.",
        "A1, A2 and A3 were tested in Run R1.", ["A1", "A2", "A3"])
    assert {r["entity"] for r in rows} == {"A1", "A2", "A3"}
    assert {r["record_level"] for r in rows} == {"subject"}
    assert len({r["occasion"] for r in rows}) == 1
    for r in rows:
        evidence = r["fields"]["pressure"][0]["evidence"]
        assert all(source[s["start"]:s["end"]] == s["quote"] for s in evidence)
        assert any("8 kPa" in s["quote"] for s in evidence)
        assert any(r["entity"] in s["quote"] for s in evidence)
        match, = query_dataset(data, r["entity"], field="pressure")
        assert match["research_subject"]["label"] == r["entity"]


def test_direct_statement_applies_to_the_tested_members_only():
    _, _, rows = setting_case("A1 and A2 were tested at a pressure of 8 kPa.", names=["A1", "A2"])
    assert {r["entity"] for r in rows} == {"A1", "A2"}
    _, _, rows = setting_case(
        "A1 and A2 were tested in a chamber whose instrument had a calibration pressure of 8 kPa.",
        names=["A1", "A2"])
    assert [(r["entity"], r["record_level"]) for r in rows] == [(None, "experiment")]
    _, _, rows = setting_case("The calibration pressure of the instrument used in Run R1 was 8 kPa.",
        "A1 and A2 were tested in Run R1.", ["A1", "A2"])
    assert [(r["entity"], r["record_level"]) for r in rows] == [(None, "experiment")]


@pytest.mark.parametrize("participation", [
    "A1 and A2 were tested in Run R2.",
    "A1 and A2 were tested in Run R1 except at a higher pressure.",
    "A1 and A2 were tested in Run R1. The pressure in Run R1 was later raised.",
    "A1 and A2 were tested and compared with Run R1.",
])
def test_competing_or_different_settings_stay_at_experiment_level(participation):
    _, _, rows = setting_case("The pressure in Run R1 was 8 kPa.", participation, ["A1", "A2"])
    assert [(r["entity"], r["record_level"]) for r in rows] == [(None, "experiment")]
