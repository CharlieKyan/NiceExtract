"""Public extract, on-disk delivery and resume with synthetic model replies."""

import csv
import json
from pathlib import Path
from runpy import run_path

import httpx
import pytest

from niceextract import ContextOptions, ExecutionOptions, assemble_from_files, extract
from niceextract.backends import OpenAICompatibleBackend


fixture = run_path(str(Path(__file__).resolve().parents[1] / "scripts/verification_recovery_smoke.py"))
SOURCE = fixture["SOURCE"]
TASK, SUBJECT = fixture["TASK"], fixture["SUBJECT"]
Service = fixture["Service"]


def backend(handler):
    return OpenAICompatibleBackend("https://synthetic.invalid/v1", "synthetic-verification",
        api_key="synthetic-install-secret", structured_output="json_object", max_attempts=1,
        transport=httpx.MockTransport(handler))


def payload(request):
    body = json.loads(request.content)
    return json.loads(body["messages"][-1]["content"])


def returned(text):
    return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
        "message": {"role": "assistant", "content": text}}]})


def mass_decision(query, quote):
    passage = next(p for p in query["initial_context"]["passages"] if quote in p["text"])
    evidence = {"passage_id": passage["passage_id"], "quote": quote, "occurrence": None}
    bindings = []
    for item in query["observations"]:
        if item["value"] == "17":
            bindings.append({"observation_id": item["observation_id"], "subject_id": "reactor", "status": "supported",
                "target_match": "supported", "evidence": [evidence], "property_name": "mass", "statistic": None,
                "reason": "The quoted text names the reactor and the mass."})
        else:
            bindings.append({"observation_id": item["observation_id"], "subject_id": None, "status": "unknown",
                "target_match": "unknown", "evidence": [], "property_name": None, "statistic": None,
                "reason": "This source passage does not state the proposed measurement."})
    decision = {"action": "decide", "question": "Which readings have an owner in the source?", "query": None,
        "search_offset": 0, "passage_ids": [], "neighbors": 0, "relations": [], "bindings": bindings,
        "objects": [{"object_id": "reactor", "name": "Reactor A", "kind": "instance", "scope": "one reactor",
                     "is_table_subject": True, "mentions": [evidence]}]}
    return returned(json.dumps(decision))


@pytest.mark.parametrize("limit", [3, 4])
def test_other_groups_get_first_decisions_before_retry_within_fixed_budget(tmp_path, limit):
    service = Service()
    service.mode = "good"
    requests = []
    invalid = '{"action":"decide","objects":'

    def handle(request):
        query = payload(request)
        if "observations" in query:
            first = query["observations"][0]["value"]
            requests.append(first)
            if len(requests) == 1:
                return returned(invalid)
        return service.handle(request)

    run = tmp_path / "run"
    options = dict(backend=backend(handle), progress="quiet", max_chunk_chars=6000,
        execution=ExecutionOptions(adaptive_chunking=False, max_model_calls=1),
        table_subject=SUBJECT, max_analysis_calls=limit, format_retries=1)
    result = extract(SOURCE, TASK, output_dir=run, **options)
    assert requests == (["1", "7", "13"] if limit == 3 else ["1", "7", "13", "1"])
    assert result.analysis["budget"]["reserved"] == limit
    assert result.run.request_attempts == 1
    assert result.analysis["format_retries_reserved"] == limit - 3
    supported = [item["value"] for item in result.analysis["observations"] if item["binding_status"] == "supported"]
    assert supported == [str(i) for i in range(7 if limit == 3 else 1, 14)]
    assert (run / "diagnostics/analysis/responses/verify-0001.step-01.txt").read_text("utf-8") == invalid
    count = len(service.calls)
    replay = extract(SOURCE, TASK, resume_from=run, output_dir=tmp_path / "resumed", **options)
    assert len(requests) == limit and len(service.calls) == count
    before = result.analysis["observations"]
    after = replay.analysis["observations"]
    for item, restored in zip(before, after, strict=True):
        for key in ("observation_id", "binding_status", "subject_id", "value", "source_evidence", "binding_evidence_ids"):
            assert restored[key] == item[key]


@pytest.mark.parametrize("workers,with_review_table", [
    pytest.param(None, False, id="serial"), pytest.param(2, False, id="parallel"),
    pytest.param(None, True, id="serial-with-review-table"),
])
def test_only_grounded_observation_delivered_when_tail_was_never_extracted(tmp_path, workers, with_review_table):
    first = "Reactor A had a measured mass of 17 g under dry conditions."
    missing = "Reactor A had a measured mass of 91 g under damp conditions."
    damaged = "<table><tr><td>Unbound label</td><td>93</td></tr><tr><td>?</td></tr></table>"
    source = "\n\n".join([first, damaged, missing] if with_review_table else [first, missing])
    path = tmp_path / "paper.md"
    path.write_bytes(source.encode("utf-8"))
    run = tmp_path / "run"
    calls = []

    def handle(request):
        query = payload(request)
        if "source" in query:
            calls.append("extract")
            if "Unbound label" in str(query["source"]):
                values = {"entity": "Unbound label", "value": "93", "unit": None, "conditions": None}
                record = {"record_type": "mass", "values": values,
                          "quotes": {"entity": "Unbound label", "value": "93", "unit": "", "conditions": ""}}
                return returned(json.dumps({"records": [record]}))
            if missing in str(query["source"]):
                assert first not in str(query["source"])
                values = {"entity": "Reactor A", "value": "91", "unit": "g", "conditions": "damp conditions"}
                record = {"record_type": "mass", "values": values, "quotes": dict.fromkeys(values, missing),
                    "name_handling": "as_reported", "row_relation": None, "source_property": "mass",
                    "statement_basis": "reported", "reported_use": "measured"}
                return returned(json.dumps({"records": [record]}))
            assert first in str(query["source"]) and missing not in str(query["source"])
            records = []
            for value, condition in [("17", "dry conditions"), ("91", "damp conditions")]:
                fields = {"entity": "Reactor A", "value": value, "unit": "g", "conditions": condition}
                records.append({"record_type": "mass", "values": fields, "quotes": dict.fromkeys(fields, first)})
            return returned(json.dumps({"records": records}))
        calls.append("verify")
        assert missing not in str(query["initial_context"])
        return mass_decision(query, first)

    task = {**TASK, "field_list": {"name": "Reactor name", **TASK["field_list"]}}
    options = dict(backend=backend(handle), progress="quiet",
        context=ContextOptions(mode="none"), max_chunk_chars=100 if with_review_table else len(first) + 2, table_subject=SUBJECT,
        max_analysis_calls=1, max_concurrency=workers,
        dataset_options={"row_policy": "research", "subject_label_field": "name"})
    result = extract(source, task, output_dir=run, execution=ExecutionOptions(adaptive_chunking=False, max_model_calls=1),
        **options)
    assert result.format_status == "partial_execution"
    assert calls == ["extract", "verify"]
    gap, = [g for g in result.chunk_failures if g["kind"] == "prose"]
    assert gap["code"] == "call_budget_exhausted"
    segment, = gap["body_segments"]
    assert source[segment["start"]:segment["end"]].strip() == missing
    assert result.analysis["source_format_status"] == result.format_status
    assert result.analysis["budget"]["total_reserved"] == 2
    assert result.dataset["extraction_status"] == "partial"
    observed = {item["value"]: item for item in result.dataset["observations"]}
    assert observed["17"]["row_ids"]
    assert not observed["91"]["row_ids"]
    assert [row["mass"] for row in result.dataset["rows"]] == ["17"]
    with (run / "dataset/main.partial.csv").open(encoding="utf-8-sig", newline="") as stream:
        assert [(r["name"], r["mass"]) for r in csv.DictReader(stream)] == [("Reactor A", "17")]
    assert not (run / "dataset/main.csv").exists()
    rebuilt = assemble_from_files(path, run)
    assert rebuilt["rows"] == result.dataset["rows"]
    assert rebuilt["coverage_gaps"] == result.dataset["coverage_gaps"]

    # Each unseen chunk gets one additional extraction slot. Verification has
    # already spent its single reservation in the original directory.
    limit = 3 if with_review_table else 2
    resumed = extract(source, task, resume_from=run, output_dir=tmp_path / "complete",
        execution=ExecutionOptions(adaptive_chunking=False, max_model_calls=limit), **options)
    assert calls == ["extract", "verify"] + ["extract"] * (limit - 1)
    assert resumed.format_status == "complete" and not resumed.chunk_failures
    assert resumed.analysis["budget"]["reserved"] == 1
    assert {(row["name"], row["mass"]) for row in resumed.dataset["rows"]} == {("Reactor A", "17"), ("Reactor A", "91")}
    added = [o for o in resumed.dataset["observations"] if o["value"] == "91" and o["row_ids"]]
    assert any(e["quote"] == missing for o in added for e in o["source_evidence"])
    if with_review_table:
        fallback, = resumed.table_fallbacks
        lead, = fallback["candidates"]
        assert lead["needs_review"] and lead["fields"]["value"]["value"] == "93"

    # Restart from the expanded snapshot alone with no unused reservations.
    before_replay = list(calls)
    replayed = extract(source, task, resume_from=tmp_path / "complete", output_dir=tmp_path / "replayed",
        execution=ExecutionOptions(adaptive_chunking=False, max_model_calls=limit), **options)
    assert calls == before_replay
    assert replayed.analysis["budget"] == resumed.analysis["budget"]
    assert replayed.dataset["rows"] == resumed.dataset["rows"]


def test_missing_end_of_the_same_sentence_cannot_confirm_its_opening_clause(tmp_path):
    opening = "Reactor A had a mass of 17 g"
    source = opening + " only in the simulated example; no experimental mass was available."
    task = {"prompt_description": "Extract direct experimental measurements.",
            "field_list": {"name": "Reactor name", "mass": "Experimentally measured mass"}}
    calls = []

    def handle(request):
        query = payload(request)
        if "source" not in query:
            return mass_decision(query, opening)
        calls.append(query["source"])
        values = {"entity": "Reactor A", "value": "17", "unit": "g", "conditions": None}
        record = {"record_type": "mass", "values": values,
            "quotes": {"entity": opening, "value": opening, "unit": opening, "conditions": ""},
            "name_handling": "as_reported", "row_relation": None, "source_property": "mass",
            "statement_basis": "reported", "reported_use": "measured"}
        return returned(json.dumps({"records": [record] if opening in str(query["source"]) else []}))

    options = dict(backend=backend(handle), progress="quiet", context=ContextOptions(mode="none"),
        max_chunk_chars=len(opening) + 1, table_subject="A reactor", max_analysis_calls=1,
        dataset_options={"row_policy": "research", "subject_label_field": "name"})
    for directory, limit in [("partial", 1), ("complete", 10)]:
        result = extract(source, task, output_dir=tmp_path / directory,
            execution=ExecutionOptions(adaptive_chunking=False, max_model_calls=limit), **options)
        if limit == 1:
            assert len(calls) == 1 and "simulated" not in str(calls[0])
            assert result.format_status == "partial_execution"
        else:
            assert result.format_status == "complete"
        assert not [r for r in result.dataset["rows"] if r.get("mass") == "17"]
