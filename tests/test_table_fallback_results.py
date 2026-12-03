"""A damaged grid can produce review leads without publishing them as ordinary data."""
import json

import pytest

from attestextract import extract, ExtractionResult, RunTrace
from attestextract.errors import BackendError
from attestextract.models import BackendResponse, ExecutionOptions, GenerationOptions, TaskSpec


BAD = "<table><tr><td>Damaged reading</td><td>93</td></tr><tr><td>unbound</td></tr></table>"
TASK = {"name": "Readings", "record_types": {"reading": {"fields": {"value": {"type": "string"}}}}}


class ReadingBackend:
    name, mode, output_protocol = "synthetic-readings", "replay", "flat-v1"

    def __init__(self):
        self.seen = []

    def generate(self, request):
        self.seen.append(request.chunk_id)
        payload = json.loads(request.messages[-1]["content"])
        if "table" in payload:
            rows = []
        else:
            value = "93" if "Damaged reading" in payload["source"] else "17"
            rows = [{"record_type": "reading", "values": {"value": value}, "quotes": {"value": value}}]
        return BackendResponse(text=json.dumps({"records": rows}), model="fixture")


def test_review_only_has_exact_evidence_and_never_enters_ordinary_results():
    source = "Specimen P measured 17.\n\n" + BAD
    result = extract(source, TASK, backend=ReadingBackend())
    [ordinary] = result.candidates
    assert ordinary.fields["value"].value == "17"
    assert result.run.candidate_count == 1
    [table] = result.table_fallbacks
    assert source[table["start"]:table["end"]] == BAD
    [record] = table["candidates"]
    assert record["needs_review"] and record["chunk_ids"] == ["fallback-0001"]
    assert record["fields"]["value"]["value"] == "93"
    evidence = record["fields"]["value"]["evidence"]
    assert source[evidence["start"]:evidence["end"]] == "93"
    assert evidence["table_refs"] == []
    assert not any(link for link in result.links if record["candidate_id"] in link.candidate_ids)
    assert ExtractionResult.model_validate_json(result.model_dump_json()).table_fallbacks == [table]


def test_all_fallback_and_explicit_text_keep_distinct_contracts():
    result = extract(BAD, TASK, backend=ReadingBackend())
    assert not result.candidates and not result.table_results
    assert len(result.table_fallbacks[0]["candidates"]) == 1
    via_text = extract(BAD, TASK, backend=ReadingBackend(), table_mode="text")
    assert "table_fallbacks" not in via_text.model_dump()
    assert via_text.candidates[0].fields["value"].value == "93"


def test_resumed_fallback_reuses_completion_and_preserves_quarantine(tmp_path):
    source = "Normal 17.\n\n" + BAD + "\n\n| Sample | Value |\n| --- | --- |\n| X | 4 |"
    backend = ReadingBackend()
    first = extract(source, TASK, backend=backend, backend_identity="fixture",
                    trace=RunTrace(tmp_path / "first"))
    assert backend.seen == ["prose-0001", "fallback-0001", "table-0002"]
    resumed = extract(source, TASK, backend=backend, backend_identity="fixture",
                      resume_from=tmp_path / "first", trace=RunTrace(tmp_path / "second"))
    assert backend.seen == ["prose-0001", "fallback-0001", "table-0002"]
    assert first.table_fallbacks == resumed.table_fallbacks and first.candidates == resumed.candidates
    assert [table.table_id for table in resumed.table_results] == ["table-0002"]


class FailingFallback(ReadingBackend):
    def __init__(self, failure):
        super().__init__()
        self.failure = failure

    def generate(self, request):
        if request.chunk_id.startswith("fallback-"):
            self.seen.append(request.chunk_id)
            if self.failure == "invalid_response":
                return BackendResponse(text="invalid JSON", model="fixture")
            if self.failure == "adapter_error":
                raise TimeoutError("private adapter request")
            raise BackendError("No confirmed model response", attempts=1, code="timeout")
        return super().generate(request)


@pytest.mark.parametrize("failure", ["invalid_response", "timeout", "adapter_error"])
@pytest.mark.parametrize("concurrency", [None, 2])
def test_failed_review_call_preserves_later_results_and_is_not_repeated(tmp_path, failure, concurrency):
    source = BAD + "\n\nNormal 17.\n\n| Sample | Value |\n| --- | --- |\n| P | 4 |"
    backend = FailingFallback(failure)
    options = {"max_concurrency": concurrency} if concurrency else {}
    first = extract(source, TASK, backend=backend, backend_identity="fixture", format_retries=0,
                    trace=RunTrace(tmp_path / "first"), **options)
    assert sorted(backend.seen) == ["fallback-0001", "prose-0001", "table-0002"]
    assert first.format_status == "partial_execution"
    assert [record.fields["value"].value for record in first.candidates] == ["17"]
    assert [table.table_id for table in first.table_results] == ["table-0002"]
    [receipt] = first.chunk_failures
    assert receipt == {"kind": "table_fallback", "chunk_id": "fallback-0001", "table_id": "table-0001",
                       "code": failure, "body_segments": [{"start": 0, "end": len(BAD)}]}
    assert first.run.request_attempts == 3 and first.run.response_count == (3 if failure == "invalid_response" else 2)
    resumed = extract(source, TASK, backend=backend, backend_identity="fixture", format_retries=0,
                      resume_from=tmp_path / "first", trace=RunTrace(tmp_path / "second"), **options)
    assert resumed.format_status == "partial_execution"
    assert resumed.chunk_failures == [{**receipt, "code": failure if failure == "invalid_response" else "outcome_unknown"}]
    assert first.candidates == resumed.candidates and first.table_results == resumed.table_results
    assert len(backend.seen) == 3


def test_unmanaged_dispatch_reports_failed_fallback_before_processing_ordinary_chunk():
    from attestextract.pipeline import _responses_for_chunks
    from attestextract.planning import plan_chunks

    source = BAD + "\nNormal 17."
    task = TaskSpec.model_validate(TASK)
    generation = GenerationOptions()
    chunks = plan_chunks(source, task, generation, ExecutionOptions(), table_mode="auto")
    backend = FailingFallback("invalid_response")
    failures = []
    counts = {"attempts": 0, "responses": 0, "usage": {}}
    completed = list(_responses_for_chunks(task, chunks, backend, None, 0, generation, None,
                                           {}, {}, failures, counts))
    assert [chunk.chunk_id for chunk, _, _ in completed] == ["prose-0001"]
    assert failures[0]["table_id"] == "table-0001" and failures[0]["code"] == "invalid_response"
    assert backend.seen == ["fallback-0001", "prose-0001"]
    assert counts == {"attempts": 2, "responses": 2, "usage": {}}


@pytest.mark.parametrize("change", [
    {"start": -1}, {"end": len(BAD) + 1}, {"table_id": "bad"}, {"reason": ""},
    {"page": 0}, {"route": "A"},
])
def test_saved_fallback_rejects_invalid_provenance(change):
    saved = extract(BAD, TASK, backend=ReadingBackend()).model_dump(mode="json")
    saved["table_fallbacks"][0].update(change)
    with pytest.raises(ValueError, match="Fallback table"):
        ExtractionResult.model_validate(saved)
