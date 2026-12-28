"""Closed-evidence comparisons over synthetic paper excerpts and table cells."""
from copy import deepcopy
import json

import pytest

from niceextract import compare_evidence, first_read
from niceextract.execution import digest
from test_compare_evidence import LINK, SUPPORT, TASK, Mock, reading, source
from test_panel_scope import Reader, record, reference


def test_unverified_legacy_fields_are_retained_but_never_sent_to_a_provider():
    private = "A paragraph omitted from all first-read citations."
    text, prior = source(hidden=private)
    # Build a previously valid dev11 report. The old audit did not bind
    # the full prose candidate. No further edits to the audit below.
    prior["result"]["package_version"] = "0.1.0a6.dev11"
    audit = prior["audit"]
    for row in audit["records"]:
        row.pop("candidate_sha256")
    audit["evidence_sha256"] = digest([audit["jobs"], audit["records"], audit["cells"]])
    assert compare_evidence(text, TASK, prior)["counts"]["B"] == 2

    fields = prior["result"]["candidates"][0]["fields"]
    fields["unit"]["value"] = "days"  # its evidence still says missing
    span = {"start": text.index(private), "end": text.index(private) + len(private)}
    fields["entity"]["value"] = "paragraph"
    fields["entity"]["evidence"].update(quote=private, status="matched", matches=[span], **span)
    original = deepcopy(prior)
    adapter = Mock({"links": []})
    result = compare_evidence(text, TASK, prior, backend=adapter)
    assert original == prior
    assert result["facts"][0]["issues"] and not result["facts"][0]["refs"]
    assert result["withheld"] == ["f1"]
    assert len(adapter.requests) == 1
    assert private not in json.dumps(adapter.requests)
    assert private not in json.dumps(result["evidence"])
    assert [r["id"] for r in result["arms"]["C"]] == ["f2"]


def test_naming_the_owner_as_the_occasion_cannot_transfer_a_personal_reading():
    first = "AX used 30 days in Event R."
    second = "BX outperformed AX and used 20 days in Event S."
    text = first + "\n\n" + second
    prior = first_read(text, TASK, backend=Mock({"records": [
        reading("duration", "30", first, subject="AX"), reading("duration", "20", second, subject="BX"),
    ]}))
    proposal = {**LINK, "subject": "BX", "fact": "f1", "scope": "e1", "member": "e2", "occasion": "AX"}
    adapter = Mock({"links": [proposal]}, {"checks": [SUPPORT]})
    result = compare_evidence(text, TASK, prior, backend=adapter)
    assert [(r["subject"], r["value"]) for r in result["arms"]["C"]] == [("AX", "30"), ("BX", "20")]
    assert len(adapter.requests) == 1


@pytest.mark.parametrize("member", [
    "AX took part in Event S and BX took part in Event R.",
    "BX took part in Event R, AX took part in Event S.",
    "AX and BX were discussed in Event R.",
])
def test_two_approvals_cannot_link_separate_assertions_or_an_unrealized_event(member):
    text, prior = source(member)
    adapter = Mock({"links": [LINK]}, {"checks": [SUPPORT]})
    result = compare_evidence(text, TASK, prior, backend=adapter)
    assert result["arms"]["C"] == result["arms"]["B"]
    assert len(adapter.requests) == 1


GRID = """| Item | Length (cm) | Width (mm) |
|---|---|---|
| AX | 10 | 9 |
| BX | 11 | 8 |
| CX | 12 | 7 |"""
DIMENSIONS = {"columns": ["length", "width"], "prompt_description": "Report each item's length and width."}


@pytest.mark.parametrize("claim,available", [("cm", True), ("mm", False)])
def test_repair_only_the_same_candidate_with_its_own_printed_unit(claim, available):
    item = record(reference(1, 0, "AX"), reference(1, 1, "10"), reference(1, 2, "9"))
    item["fields"]["unit"]["value"] = claim
    prior = first_read(GRID, DIMENSIONS, backend=Reader([item]))
    result = compare_evidence(GRID, DIMENSIONS, prior)
    raw, = result["facts"]
    assert raw["issues"] == ["relation_geometry_mismatch"]
    wrong, = raw["bindings"]["unit"]
    assert result["evidence"][wrong]["quote"] == "9"
    assert not result["arms"]["A0"]
    if not available:
        assert not result["arms"]["A1"] and result["withheld"] == [raw["id"]]
        return
    repaired, = result["arms"]["A1"]
    assert repaired["id"] == raw["id"] and repaired["origin"] == raw["origin"]
    assert (repaired["subject"], repaired["value"], repaired["unit"]) == ("AX", "10", "cm")
    unit, = repaired["bindings"]["unit"]
    assert result["evidence"][unit]["quote"] == "Length (cm)"
    assert wrong not in repaired["refs"] and wrong in raw["refs"]


def _grid_read(task, peer_fields):
    records = []
    for i, field in enumerate(peer_fields, 1):
        item = record(reference(i, 0, ("AX", "BX")[i - 1]), reference(i, 1, str(9 + i)), reference(0, 1, "cm"))
        item.update(record_id=f"r{i}", record_type=field)
        records.append(item)
    width = record(reference(3, 0, "CX"), reference(3, 2, "7"), reference(0, 2, "mm"),
                   conditions=[reference(3, 1, "12")])
    width.update(record_id="r3", record_type="width")
    return first_read(GRID, task, backend=Reader([*records, width]))


@pytest.mark.parametrize("peers,promote", [
    (["length", "length"], True), (["length"], False), (["length", "width"], False),
])
def test_a_qualifier_becomes_a_fact_only_with_two_agreeing_independent_cells(peers, promote):
    result = compare_evidence(GRID, DIMENSIONS, _grid_read(DIMENSIONS, peers))
    direct = result["arms"]["A1"]
    assert len(direct) == len(peers) + 1
    assert (direct[-1]["subject"], direct[-1]["conditions"]) == ("CX", "12")
    additions = [r for r in result["arms"]["B"] if r["basis"] == "structure"]
    if not promote:
        assert not additions
        return
    derived, = additions
    assert (derived["subject"], derived["field"], derived["value"], derived["unit"]) == ("CX", "length", "12", "cm")
    assert GRID[derived["start"]:derived["end"]] == "12"
    assert derived["bindings"]["value"] == direct[-1]["bindings"]["conditions"]
    assert set(derived["basis_ids"]) == {"f1", "f2"}


@pytest.mark.parametrize("proof,kept", [
    (["Length (cm)", "10", "11"], []),
    (["Length (cm)", "10"], ["11"]),
    (["Length (cm)", "11"], ["10"]),
    (["10", "11"], ["10", "11", "12"]),
    (["Length (cm)"], ["10", "11", "12"]),
])
def test_grouped_challenge_requires_each_cell_and_retracts_dependent_readings(proof, kept):
    task = {"columns": ["mass", "width"], "prompt_description": "Report each item's mass and width."}
    prior = _grid_read(task, ["mass", "mass"])
    baseline = compare_evidence(GRID, task, prior)
    refs = {r["quote"]: k for k, r in baseline["evidence"].items()}
    adapter = Mock(
        {"links": [], "mismatches": [{"fact": fid, "header": refs["Length (cm)"]} for fid in ("f1", "f2")]},
        {"checks": [{"id": "m1", "decision": "supported", "reason": "Length cannot establish mass.",
                     "evidence": [refs[q] for q in proof]}]},
    )
    result = compare_evidence(GRID, task, prior, backend=adapter)
    question, = adapter.requests[1]["links"]
    assert question["fact"] == "f1" and question["related_facts"] == ["f2"]
    assert result["arms"]["B"] == baseline["arms"]["B"]
    assert [r["value"] for r in result["arms"]["B"] if r["field"] == "mass"] == ["10", "11", "12"]
    assert [r["value"] for r in result["arms"]["C"] if r["field"] == "mass"] == kept
    assert [r["value"] for r in result["arms"]["C"] if r["field"] == "width"] == ["7"]
