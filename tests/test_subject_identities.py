from copy import deepcopy
from hashlib import sha256

import pytest

from attestextract.dataset_subject_identity import subject_identities


def span(source, text):
    start = source.index(text)
    return {"start": start, "end": start + len(text), "quote": text}


def endpoint(key, label, proof, **extra):
    return {"status": "supported", "id": key, "label": label, "evidence": proof, **extra}


def record(key, direct, target=None):
    return {"observation_id": key, "row_ids": ["old-" + key],
            "direct": direct, "filing_subjects": [target or direct]}


def dataset(source, records, objects=()):
    return {"source_sha256": sha256(source.encode()).hexdigest(), "observations": records,
            "lineage": {"objects": objects}}


def test_one_source_mention_joins_independent_chunks_but_homonymous_sites_do_not():
    source = "At East, S7 had grade B and pH 7. At West, S7 had pH 5."
    east = span(source, "At East, S7 had grade B and pH 7.")
    west = span(source, "At West, S7 had pH 5.")
    readings = [record("1", endpoint("m1", "S7", [east])),
                record("2", endpoint("m2", "S7", [span(source, "S7 had grade B")])),
                record("3", endpoint("m3", "S7", [west]))]
    resolution = subject_identities(dataset(source, readings), source)
    assert resolution["1"]["key"] == resolution["2"]["key"]
    assert resolution["1"]["key"] != resolution["3"]["key"]
    ambiguous = record("4", endpoint("m4", "S7", [east, west]))
    assert not subject_identities(dataset(source, [ambiguous]), source)


def test_two_context_citations_can_explain_a_same_object_reading():
    source = "We tested bearing B.\nIts temperature increased."
    introduction = span(source, "We tested bearing B.")
    reading = span(source, "Its temperature increased.")
    rows = [record("1", endpoint("m1", "bearing B", [introduction])),
            record("2", endpoint("m2", "bearing B", [introduction, reading]))]
    resolved = subject_identities(dataset(source, rows), source)
    assert resolved["1"]["key"] == resolved["2"]["key"]
    assert resolved["2"]["evidence"] == [introduction, reading]


@pytest.mark.parametrize(("introduction", "joined"), [
    ("This section examines bearing B.", True),
    ("This section examines bearing B and bearing C.", False),
])
def test_recover_the_extractors_named_owner_for_a_bare_adjacent_pronoun(introduction, joined):
    source = introduction + "\nIts temperature increased."
    intro = span(source, introduction)
    reading = span(source, "Its temperature increased.")
    first = record("1", endpoint("m1", "bearing B", [intro]))
    second = record("2", endpoint("m2", "bearing B", [reading]))
    second["source_kind"] = "prose"
    resolved = subject_identities(dataset(source, [first, second]), source)
    if joined:
        assert resolved["1"]["key"] == resolved["2"]["key"]
        assert len(resolved["2"]["evidence"]) == 2
    else:
        assert "2" not in resolved


def test_shared_station_is_not_same_sample_or_station_measurement():
    source = "Site C contains samples S7 and S8."
    proof = [span(source, source)]
    site = endpoint("loc1", "Site C", proof)
    rows = [record("one", endpoint("s1", "S7", proof), site),
            record("two", endpoint("s2", "S8", proof), site),
            record("station", site)]
    result = subject_identities(dataset(source, rows), source)
    assert {res["label"] for res in result.values()} == {"Site C"}
    assert len({res["key"] for res in result.values()}) == 3


def test_reviewed_names_keep_original_measurement_and_source_receipts():
    source = "Device Delta supplied the probes. D was maintained daily."
    first, later = span(source, "Device Delta supplied the probes."), span(source, "D was maintained daily.")
    rows = [record("1", endpoint("m1", "Device Delta", [first])),
            record("2", endpoint("m2", "D", [later]))]
    data = dataset(source, rows)
    frozen = deepcopy(data)
    entry = {"source_sha256": data["source_sha256"], "action": "identify", "label": "Device Delta",
             "observation_ids": ["1", "2"], "reason": "Previously reviewed abbreviation",
             "evidence": [first, later], "fixed_observation_ids": ["1"]}
    result = subject_identities(data, source, decisions=[entry])
    assert data == frozen
    assert result["1"]["key"] == result["2"]["key"]
    assert result["1"]["fixed"] and not result["2"]["fixed"]
    assert result["2"]["evidence"] == [first, later]
    assert result["2"]["statement_basis"] == "inferred"
    with pytest.raises(ValueError, match="cover"):
        subject_identities(data, source, decisions=[dict(entry, evidence=[first])])
    with pytest.raises(ValueError, match="exact source"):
        subject_identities(data, source, decisions=[dict(entry, evidence=[{**first, "start": 2}])])
    with pytest.raises(ValueError, match="source does not match"):
        subject_identities(data, source + "!", decisions=[entry])
    with pytest.raises(ValueError, match="overlapping"):
        subject_identities(data, source, decisions=[entry, entry])


def test_unresolved_filing_can_only_be_withheld_with_bound_review():
    source = "Area A's whole span is ten units. Subarea B was too small to measure."
    quote = span(source, "Area A's whole span is ten units.")
    item = record("measurement", endpoint("m1", "Area A", [quote]))
    item["filing_disagreement"] = {"reason": "proposed multiple objects"}
    data = dataset(source, [item])
    assert not subject_identities(data, source)
    entry = {"action": "withhold", "source_sha256": data["source_sha256"], "observation_ids": ["measurement"],
             "reason": "No measurement of subarea B.", "evidence": [quote]}
    assert subject_identities(data, source, decisions=[entry])["measurement"]["action"] == "withhold"
    with pytest.raises(ValueError, match="decision"):
        subject_identities(data, source, decisions=[dict(entry, fixed_observation_ids=["measurement"])])
