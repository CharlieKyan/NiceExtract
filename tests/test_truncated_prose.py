"""Synthetic loop, evidence, and delivery regressions. No real provider requests."""

import io
import json

import httpx
import pytest

from niceextract import ExecutionOptions, extract
from niceextract.backends import OpenAICompatibleBackend
from niceextract.diagnostics import RunTrace
from niceextract.errors import InvalidResponseError
from niceextract.models import BackendResponse, DocumentChunk, TaskSpec
from niceextract.progress import ConsoleProgress
from niceextract.responses_backend import DeepSeekResponsesBackend
from niceextract.task_input import compile_task
from niceextract.truncated_prose import _inspect


SOURCE = 'Panel "A" gave 12 K.\n\nPanel B gave 18 K.\n\nPanel C gave 31 K.'
TASK = TaskSpec.model_validate({"name": "Temperatures", "record_types": {"temperature": {
    "fields": {"panel": {"type": "string"}, "reading": {"type": "integer", "required": True}},
    "identity_fields": ["panel"]}}})


def item(index):
    quote = SOURCE.split("\n\n")[index]
    return {"record_type": "temperature",
            "values": {"panel": quote.split(" gave")[0], "reading": [12, 18, 31][index]},
            "quotes": {"panel": quote, "reading": quote}}


def prefix(*items):
    return '{"records":[' + ','.join(json.dumps(rec) for rec in items) + ',{"record_ty'


def inspect(text, source=SOURCE):
    chunk = DocumentChunk(chunk_id="chunk-0001", text=source, segments=[{"start": 0, "end": len(source)}])
    return _inspect(text, source, TASK, chunk, "flat-v1")


def test_cyclic_prefix_is_indexed_once_per_distinct_item():
    receipt = inspect(prefix(*([item(0), item(1)] * 4), item(0)))
    assert receipt["complete_records"] == 9
    assert receipt["distinct_records"] == 2
    assert receipt["repetition"] == {"period": 2, "cycles": 4}
    a, b = receipt["review_only"]
    assert [a["record_index"], b["record_index"]] == [0, 1]
    assert a["fields"]["reading"]["value"] == 12
    start, end = b["fields"]["reading"]["quote_span"]
    assert SOURCE[start:end] == "Panel B gave 18 K."


def test_same_reading_different_objects_or_occurrences_are_not_merged():
    source = SOURCE.replace("18 K", "12 K")
    b = json.loads(json.dumps(item(1)).replace("18", "12"))
    result = inspect(prefix(item(0), b), source)
    assert result["repetition"] is None
    assert [v["fields"]["panel"]["value"] for v in result["review_only"]] == ['Panel "A"', "Panel B"]
    assert not inspect(prefix(item(0)), SOURCE + SOURCE)["review_only"]


def test_only_complete_individually_valid_records_with_actual_body_evidence_are_indexed():
    wrong = item(0)
    wrong["values"]["reading"] = 2  # cannot extract a digit from 12
    missing = item(1)
    del missing["values"]["panel"], missing["quotes"]["panel"]
    made_up = item(2)
    made_up["quotes"]["panel"] = "Nowhere in this source."
    invalid = '{"record_type":"x","record_type":"temperature","values":{},"quotes":{}},'
    raw = prefix(wrong, missing, made_up, item(2)).replace("[", "[" + invalid, 1)
    result = inspect(raw)
    assert [x["record_index"] for x in result["review_only"]] == [4]
    assert not inspect('{"other":' + prefix(item(0)))["review_only"]
    assert not inspect('{"records":[{"bad":,' + json.dumps(item(0)))["review_only"]
    assert not inspect('{"records":[' + json.dumps(item(0))[:-1])["review_only"]
    assert not inspect('{"records":[' + json.dumps(item(0)) + 'oops,')["review_only"]


def test_observations_cannot_borrow_a_number_from_a_sibling_or_switch_its_unit():
    source = "Panel A1 reads 12 MPa. Panel A2 reads 15 kPa."
    first, second = source.split(". ")
    task = compile_task(prompt_description="Collect readings", field_list={"pressure": "Pressure"})
    task = task.model_copy(update={"statement_protocol": "source-v2"})
    chunk = DocumentChunk(chunk_id="prose-0001", text=source, segments=[{"start": 0, "end": len(source)}])

    def sample(entity, unit, owner_quote=first):
        return {"record_type": "pressure", "values": {"entity": entity, "value": "12", "unit": unit},
                "quotes": {"entity": owner_quote, "value": first, "unit": first}}

    raw = prefix(sample("Panel A2", "MPa", second), sample("Panel A2", "MPa"),
                 sample("Panel A1", "kPa"), sample("Panel A1", "MPa"))
    receipt = _inspect(raw, source, task, chunk, "flat-v1")
    assert [v["record_index"] for v in receipt["review_only"]] == [3]


def test_http_cutoff_preserves_review_index_but_only_complete_leaves_reach_candidates(tmp_path):
    seen = []
    log = io.StringIO()
    trace = RunTrace(tmp_path, on_event=ConsoleProgress(stream=log))
    partial = prefix(*([item(0), item(1)] * 4))

    def endpoint(request):
        seen.append(request)
        # Only C is confirmed by the normal child responses.
        text = partial if len(seen) == 1 else json.dumps({"records": [item(2)] if len(seen) == 4 else []})
        return httpx.Response(200, json={"choices": [{"message": {"content": text},
                                                       "finish_reason": "length" if len(seen) == 1 else "stop"}]})

    adapter = OpenAICompatibleBackend("https://synthetic.invalid/v1", "synthetic", trace=trace,
                                      transport=httpx.MockTransport(endpoint), max_attempts=1)
    result = extract(SOURCE, TASK, backend=adapter, trace=trace, max_chunk_chars=1000,
                     execution=ExecutionOptions(max_model_calls=4, adaptive_chunking=False, min_chunk_chars=1))
    assert result.run.request_attempts == result.run.response_count == len(seen) == 4
    assert [x.fields["reading"].value for x in result.candidates] == [31]
    assert not (tmp_path/"execution/cache/chunk-0001.json").exists()
    assert (tmp_path/"responses/chunk-0001.txt").read_text("utf8") == partial
    assert "repeated cycle of 2 records" in log.getvalue()
    diagnostic = json.loads((tmp_path/"recovery/chunk-0001.json").read_bytes())
    assert len(diagnostic["review_only"]) == 2 and diagnostic["status"] == "truncated_response"


@pytest.mark.parametrize("kind", ["custom", "responses", "responses-cutoff", "tool", "refusal", "error", "content_filter"])
def test_no_automatic_acceptance_or_secret_leak_even_when_the_truncated_json_is_closed(tmp_path, kind):
    trace = RunTrace(tmp_path, secrets=["synthetic-credential"])
    text = json.dumps({"records": [item(0), {"private": "synthetic-credential"}]})

    class Custom:
        name = "custom"
        mode = "live"
        output_protocol = "flat-v1"

        def generate(self, request):
            return BackendResponse(text=text, finish_reason="length")

    if kind == "custom":
        adapter = Custom()
    elif kind.startswith("responses"):
        raw = {"object": "response", "status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"},
               "output": [{"type": "message", "role": "assistant", "status": "completed",
                           "content": [{"type": "output_text", "text": text}]}]}
        if kind == "responses-cutoff":
            raw["output"][0]["status"] = "incomplete"
        adapter = DeepSeekResponsesBackend("https://api.deepseek.com", "deepseek-flash", trace=trace,
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json=raw)))
    else:
        msg = {"content": text}
        if kind == "refusal":
            msg["refusal"] = "declined"
        if kind == "tool":
            msg["tool_calls"] = [{"type": "function"}]
        raw = {"choices": [{"message": msg, "finish_reason": "content_filter" if kind == "content_filter" else "length"}]}
        if kind == "error":
            raw["error"] = {"message": "invalid request"}
        adapter = OpenAICompatibleBackend("https://synthetic.invalid/v1", "synthetic", trace=trace,
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json=raw)))
    with pytest.raises(InvalidResponseError) as caught:
        extract(SOURCE, TASK, trace=trace, backend=adapter, backend_identity="fixture",
                execution=ExecutionOptions(adaptive_chunking=False, max_split_depth=0))
    assert caught.value.code == ("refusal" if kind == "content_filter" else "truncated_response")
    assert trace.stage == "model_response"
    assert not (tmp_path/"execution/cache/chunk-0001.json").exists()
    artifact = tmp_path/"recovery/chunk-0001.json"
    if kind in {"custom", "responses", "responses-cutoff"}:
        assert len(json.loads(artifact.read_bytes())["review_only"]) == 1
    else:
        assert not artifact.exists()
    assert all(b"synthetic-credential" not in p.read_bytes() for p in tmp_path.rglob("*") if p.is_file())
