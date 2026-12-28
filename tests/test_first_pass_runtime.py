"""The bridge and research first pass share validation without invoking extraction retries."""

import json

import pytest

from niceextract import BackendResponse, extract, first_read
from niceextract.backends import ReplayBackend
from niceextract.errors import ConfigurationError, TaskValidationError
from niceextract.first_read import FirstReadCallLimitError, read_original
from niceextract.models import DocumentChunk, SourceSpan


TEXT = "🟠 A scored 37.\r\n\r\n|item|score|\r\n|---|---|\r\n|B|12|\r\n"
TASK = {"columns": ["score"], "prompt_description": "Return the score of each participant."}
READING = {"record_type": "score", "values": {"value": "37"}, "quotes": {"value": "A scored 37."}}


class Reader:
    name = "fixture"

    def __init__(self, *replies):
        self.requests = []
        self.replies = iter(replies)

    def generate(self, request):
        self.requests.append(request)
        reply = next(self.replies)
        if isinstance(reply, Exception):
            raise reply
        return BackendResponse(text=reply, usage={"completion_tokens": 3})


@pytest.mark.parametrize("read", [first_read, read_original])
def test_known_budget_shortfall_is_reported_without_consuming_a_reply(read):
    backend = Reader()
    with pytest.raises(FirstReadCallLimitError, match="No requests sent") as caught:
        read(TEXT, TASK, backend=backend, max_calls=1)
    assert isinstance(caught.value, ConfigurationError)
    assert caught.value.planned_calls == 2
    assert not backend.requests


def test_direct_pass_keeps_unicode_offsets_and_sends_the_same_two_requests():
    replies = [json.dumps({"records": [READING]}), '{"records":[]}']
    direct, research = Reader(*replies), Reader(*replies)
    report = read_original(TEXT, TASK, backend=direct, table_data_rows=5, max_calls=2)
    control = first_read(TEXT, TASK, backend=research, table_data_rows=5, max_calls=2)
    assert len(direct.requests) == 2
    assert direct.requests == research.requests
    assert report["plan"] == control["plan"]
    assert report["audit"]["records"] == control["audit"]["records"]
    record, = report["audit"]["records"]
    assert record["type"] == "score"
    assert record["value_span"] == {"start": 11, "end": 13}
    assert [job["status"] for job in report["audit"]["jobs"]] == ["observed", "check_empty"]
    assert report["status"] == "needs_check"
    assert report["result"]["run"]["usage"] == {"completion_tokens": 6}


def test_adapter_failure_and_malformed_reply_are_never_retried_or_counted_as_read():
    backend = Reader(RuntimeError("private-fixture"), "bad JSON")
    report = read_original(TEXT, TASK, backend=backend)
    assert len(backend.requests) == 2
    assert report["status"] == "failed_execution"
    assert [j["code"] for j in report["audit"]["jobs"]] == ["adapter_error", "invalid_response"]
    assert "private-fixture" not in json.dumps(report)
    run = report["result"]["run"]
    assert (run["chunk_count"], run["request_attempts"], run["response_count"]) == (0, 2, 1)
    assert report["audit"]["coverage"]["processed_body_characters"] == 0


def test_only_task_configuration_is_classified_as_invalid_task_at_the_fixed_entry():
    backend = Reader()
    with pytest.raises(TaskValidationError, match="task-chat"):
        read_original(TEXT, {"columns": ["score"]}, backend=backend)
    with pytest.raises(ConfigurationError, match="single-attempt"):
        backend.max_attempts = 2
        read_original(TEXT, TASK, backend=backend)
    assert not backend.requests


def test_legacy_protocol_stays_with_the_real_offline_adapter():
    native = {"records": [{"record_type": "score", "fields": {
        "value": {"value": "37", "quote": "A scored 37."},
    }}]}
    backend = ReplayBackend([native], output_protocol="native-v1")
    report = first_read("A scored 37.", TASK, backend=backend)
    assert report["result"]["run"]["output_protocol"] == "native-v1"
    assert report["audit"]["records"][0]["value_span"] == {"start": 9, "end": 11}

    class PretendReplay:
        name = "replay"

        def generate(self, request):
            request.output_protocol = "native-v1"
            return BackendResponse(text=json.dumps(native))

    rejected = first_read("A scored 37.", TASK, backend=PretendReplay())
    assert rejected["result"]["run"]["output_protocol"] == "flat-v1"
    assert rejected["result"]["chunk_failures"][0]["code"] == "invalid_response"


def test_ordinary_extract_checks_original_spans_even_without_a_trace(monkeypatch):
    bad = DocumentChunk(chunk_id="wrong", text="X", segments=[SourceSpan(start=0, end=1)])
    monkeypatch.setattr("niceextract.pipeline.chunk_document", lambda *args, **kwargs: [bad])
    backend = Reader()
    legacy = {"name": "test", "record_types": {"reading": {"fields": {"value": {"type": "string"}}}}}
    with pytest.raises(ValueError, match="reconstructed"):
        extract("Y", legacy, backend=backend)
    assert not backend.requests
