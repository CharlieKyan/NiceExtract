"""Synthetic local contexts retain independent citation and answer boundaries."""

import json

import pytest

from niceextract import BackendResponse, compare_evidence, first_read
from niceextract.coverage_review import LedgerEntry, _assemble, _find, _single_grounding_retry
from niceextract.diagnostics import RunTrace
from niceextract.errors import InvalidResponseError
from niceextract.models import GenerationOptions
from niceextract.observation_grounding import _ask
from niceextract.observation_review import make_review_requester
from niceextract.observation_sources import source_index


TASK = {"description": "Observations per site", "fields": {"level": "Measured level"}}


@pytest.mark.parametrize("second", ["q1", "q7"])
def test_retry_does_not_relabel_an_unrelated_grounding_answer(second):
    calls = []

    def ask(key, data, schema, prompt):
        calls.append(key)
        assert data["questions"] == [{"context": ["s1"], "id": "q1"}]
        if len(calls) == 1:
            return schema(answers=[dict(id="q7", fields=["k1"], reason="unrelated-response-123")])
        assert "unrelated-response-123" not in prompt
        return schema(answers=[dict(id=second, fields=[], reason="none")])

    results = _ask("map-field", [{"context": ["s1"]}], source_index("A"), _single_grounding_retry(ask))
    if second == "q1":
        (_, answer), = results
        assert answer.fields == []
    else:
        with pytest.raises(InvalidResponseError):
            list(results)
    assert calls == ["ground-map-field-1", "ground-map-field-1-id"]


TEXT = "At A: −6.\nBridge.\nAt B: 3.\nBridge.\nAt C: 8."


def test_grounding_trace_identifies_the_actual_answer():
    class Script:
        def generate(self, request):
            answer = "q1" if request.chunk_id.endswith("-id") else "q2"
            body = {"answers": [dict(id=answer, fields=[], reason="No applicable field.")]}
            return BackendResponse(text=json.dumps(body))

    jobs = []
    ask = make_review_requester(GenerationOptions(max_output_tokens=512), Script(), RunTrace(None), 128000, jobs)
    (key, _), = _ask("map-field", [{"context": ["s1"]}], source_index("A"), _single_grounding_retry(ask))
    first, second = jobs
    assert first["id_error"] and first["retry_stage"] == second["stage"] == "ground-map-field-1-id"
    assert key == second["retry_of"] == first["stage"]


def _entry(ref, subject):
    return LedgerEntry(field_name="level", sources=[ref], subject=subject)


def _claim(parent, ref, text):
    return dict(parent=parent, field="k1", relation="group", members=[], conditions="",
                value={"ref": ref, "text": text}, support=[ref])


def test_batched_discovery_preserves_context_order_and_separate_prompt_families():
    ledger = {"a": _entry("s1", "A"), "b": _entry("s3", ""), "c": _entry("s5", "C")}
    calls = []

    def ask(key, data, schema, prompt):
        calls.append(key)
        if key == "coverage-find-2":
            assert "questions" not in data
            return schema(claims=[_claim("b", "s3", "3")])
        assert data["questions"] == [
            {"id": "p1", "parents": ["a"], "context": ["s1", "s2"]},
            {"id": "p3", "parents": ["c"], "context": ["s4", "s5"]},
        ]
        assert data["already_reported"] == [["k1", "", "", ""]]
        assert data["evidence"]["s1"] == "At A: −6."
        return schema(answers=[dict(id="p3", claims=[_claim("c", "s5", "8")]),
                               dict(id="p1", claims=[_claim("a", "s1", "−6")])])

    results = list(_find(TASK, ledger, {}, source_index(TEXT), ask, compact=True))
    assert calls == ["coverage-find-group-1", "coverage-find-2"]
    assert [claim.value.text for claim, _, _ in results] == ["−6", "3", "8"]
    assert [list(context) for _, context, _ in results] == [["s1", "s2"], ["s2", "s3", "s4"], ["s4", "s5"]]


def test_another_packet_cannot_supply_a_parent_or_missing_evidence():
    ledger = {"a": _entry("s1", "A"), "c": _entry("s5", "C")}

    def ask(key, data, schema, prompt):
        return schema(answers=[dict(id="p1", claims=[_claim("a", "s5", "8"), _claim("c", "s5", "8")]),
                               dict(id="p2", claims=[])])

    results = list(_find(TASK, ledger, {}, source_index(TEXT), ask, compact=True))
    items = []
    _assemble(results, {"k1": "level"}, ledger, {}, TEXT, items, "coverage", {})
    assert [item["status"] for item in items] == ["unavailable_evidence", "unknown_parent"]


@pytest.mark.parametrize("ids", [[], ["p1"], ["p1", "p1"], ["p1", "p3"]])
def test_missing_duplicate_or_invented_packets_fail_explicitly(ids):
    def ask(key, data, schema, prompt):
        return schema(answers=[dict(id=i, claims=[]) for i in ids])

    ledger = {"a": _entry("s1", "A"), "c": _entry("s5", "C")}
    with pytest.raises(InvalidResponseError, match="coverage packets"):
        list(_find(TASK, ledger, {}, source_index(TEXT), ask, compact=True))


def test_oversized_batch_falls_back_to_unmodified_complete_requests():
    text = "A" * 80000 + "\nB.\nC.\nD."
    ledger = {"a": _entry("s1", "A"), "c": _entry("s4", "C")}
    calls = []

    def ask(key, data, schema, prompt):
        calls.append((key, data, schema, prompt))
        return schema(claims=[])

    for compact in (False, True):
        assert not list(_find(TASK, ledger, {}, source_index(text), ask, compact=compact))
    assert len(calls) == 4 and calls[:2] == calls[2:]
    assert len(calls[0][1]["evidence"]["s1"]) == 80000


def test_comparison_reserves_output_budget_and_only_traces_sent_packets():
    task = {"columns": ["level"], "prompt_description": "Record level per site."}
    text = "Alpha measured 10.\nBridge.\nOmega measured 20."
    records = [{"record_type": "level", "values": {"entity": site, "value": level},
                "quotes": {"entity": line, "value": line}}
               for site, level, line in [("Alpha", "10", "Alpha measured 10."), ("Omega", "20", "Omega measured 20.")]]

    class Script:
        name = "synthetic"

        def generate(self, request):
            if request.chunk_id == "repair":
                result = {"claims": [], "disputes": []}
            elif request.chunk_id == "coverage-find-group-1":
                result = {"answers": [{"id": "p1", "claims": []}, {"id": "p2", "claims": []}]}
            elif request.chunk_id in {"independent", "coverage-find-1", "coverage-find-2"}:
                result = {"claims": []}
            else:
                result = {"records": records}
            return BackendResponse(text=json.dumps(result))

    prior = first_read(text, task, backend=Script())

    def run(budget, compact=True):
        report = compare_evidence(text, task, prior, backend=Script(), review_observations=True, reread=True,
                                  recover_evidence="reconciled", context_tokens=budget, output_tokens=512,
                                  refinements=("batch_coverage",) if compact else ())
        return [job for job in report["jobs"] if job["stage"].startswith("coverage-find")]

    combined, = run(128000)
    assert combined["stage"] == "coverage-find-group-1"
    limit = combined["estimated_input"] + 512
    assert run(limit) == [combined]
    split = run(limit - 1)
    assert [job["stage"] for job in split] == ["coverage-find-1", "coverage-find-2"]
    assert split == run(limit - 1, compact=False)
