"""Synthetic shared evidence, provenance and one-question privacy boundary."""

from copy import deepcopy
import json

import pytest

from niceextract import BackendResponse, first_read
from niceextract.errors import BackendError, ConfigurationError
from niceextract.table_followup import review_table_doubts


TASK = {"columns": ["item", "reading"], "prompt_description": "List the readings of each item."}
NOTE = "Shared temperature 2 °C."
TABLE = (f"<table><caption>{NOTE}</caption><tr><th>item</th><th>reading</th></tr>"
         + "".join(f"<tr><td>A{i}</td><td>{i+1}</td></tr>" for i in range(6)) + "</table>")
HEADER = "table-0001-r0000-c0001"


class Mock:
    name = "mock"

    def __init__(self, *answers):
        self.answers, self.calls = iter(answers), []

    def generate(self, request):
        self.calls.append(request)
        answer = next(self.answers)
        if isinstance(answer, BackendError):
            raise answer
        if isinstance(answer, BackendResponse):
            return answer
        return BackendResponse(text=json.dumps(answer), model="private-model")


def record(i, ref="context-0", quote=NOTE, *, value="private-value", field="reading"):
    source = {"ref": ref, "quote": quote}
    return {"record_id": f"private-{i}", "record_type": field, "scope": "individual", "scope_sources": [],
            "anchors": [source],
            "fields": {"value": {"value": value, "sources": [source], "relation": "anchor"},
                       "entity": {"value": f"private-name{i}", "sources": [], "relation": "row"},
                       "conditions": {"value": f"private-test{i}", "sources": [], "relation": "row"},
                       "unit": {"value": None, "sources": [], "relation": None}}}


def read(*batches, text=TABLE):
    return first_read(text, TASK, table_data_rows=3,
                      backend=Mock(*({"records": rows} for rows in batches)))


def test_six_shared_claims_become_one_source_only_question_with_six_local_records():
    report = read([record(i) for i in range(3)], [record(i) for i in range(3, 6)])
    before = deepcopy(report)
    backend = Mock({"role": "context", "refs": ["context-0"]})
    check = review_table_doubts(TABLE, TASK, report, check=True, backend=backend)
    assert not backend.calls and check["network_calls"] == 0
    assert check["plan"]["records"] == 6 and check["plan"]["planned_calls"] == 1
    result = review_table_doubts(TABLE, TASK, report, backend=backend)
    assert report == before and result["attempts"] == 1
    group, = result["groups"]
    assert group["role"] == "context"
    assert [m["entity"] for m in group["members"]] == [f"private-name{i}" for i in range(6)]
    assert [m["conditions"] for m in group["members"]] == [f"private-test{i}" for i in range(6)]
    assert group["members"][5]["path"] == "/result/table_results/1/rejections/2"
    request, = backend.calls
    assert "private" not in request.model_dump_json()
    start = TABLE.index(NOTE)
    assert json.loads(request.messages[1]["content"]) == {
        "field": {"reading": "reading"}, "table_start": 0, "table_source": TABLE,
        "evidence": [{"ref": "context-0", "start": start, "end": start + len(NOTE), "quote": NOTE}]}


def test_header_and_window_rejection_with_the_same_word_keep_both_origins():
    heading = record(0, HEADER, "reading", value="reading")
    report = read([heading], [heading])
    backend = Mock({"role": "observation", "refs": [HEADER]})
    result = review_table_doubts(TABLE, TASK, report, backend=backend)
    group, = result["groups"]
    assert group["role"] == "observation"
    assert [m["path"] for m in group["members"]] == [
        "/audit/jobs/0/deferred/0", "/result/table_results/1/rejections/0"]
    assert report["audit"]["records"] == [] and report["audit"]["deferred_count"] == 1
    assert all(not t["candidates"] for t in report["result"]["table_results"])


def test_one_batch_also_groups_only_context_readings_and_preserves_original_indices():
    header = record(1, HEADER, "reading", value="reading")
    actual = record(2, "table-0001-r0001-c0001", "1", value="1")
    actual["fields"]["conditions"] = {"value": NOTE, "relation": "context", "sources": record(3)["anchors"]}
    backend = Mock({"records": [header, actual, record(4), record(5)]})
    prior = first_read(TABLE, TASK, table_data_rows=6, backend=backend)
    untouched = deepcopy(prior)
    votes = Mock({"role": "header", "refs": [HEADER]}, {"role": "context", "refs": ["context-0"]})
    result = review_table_doubts(TABLE, TASK, prior, backend=votes)
    assert prior == untouched and result["attempts"] == 2
    assert result["plan"]["records"] == 3 and not result["plan"]["prior_failures"]
    context = result["groups"][1]
    assert context["role"] == "context"
    assert [m["response_index"] for m in context["members"]] == [2, 3]
    assert [m["path"] for m in context["members"]] == [
        "/result/table_results/0/parsed/records/1", "/result/table_results/0/parsed/records/2"]


def test_unreviewable_format_rejections_are_counted_and_linked_separately():
    prior = read([{"unknown": "hi"}, record(1), {"bad": "raw"}], [])
    result = review_table_doubts(TABLE, TASK, prior, backend=Mock({"role": "context", "refs": ["context-0"]}))
    assert result["status"] == "partial_execution" and result["attempts"] == 1
    failure, = result["plan"]["prior_failures"]
    assert failure == {"chunk_id": "table-0001.1", "code": "format_error", "count": 2,
                       "paths": ["/result/table_results/0/rejections/0", "/result/table_results/0/rejections/1"]}
    assert result["groups"][0]["members"][0]["path"] == "/result/table_results/0/rejections/2"
    no_questions = review_table_doubts(TABLE, TASK, read([{"unknown": "hi"}], []))
    assert no_questions["status"] == "partial_execution" and no_questions["attempts"] == 0
    assert no_questions["plan"]["prior_failures"][0]["count"] == 1


def test_distinct_sources_fields_values_and_tables_remain_independent():
    text = TABLE + "\n\n" + TABLE
    report = read([record(1), record(2, field="item"), record(3, value="other"),
                   record(4, quote="temperature")], [], [record(5)], [], text=text)
    result = review_table_doubts(text, TASK, report, check=True)
    assert result["plan"]["planned_calls"] == len(result["groups"]) == 5
    assert {g["table_id"] for g in result["groups"]} == {"table-0001", "table-0002"}


@pytest.mark.parametrize("fault", ["source", "task", "audit", "rejection", "table_input", "response"])
def test_mismatched_provenance_fails_before_sending_the_first_question(fault):
    report, text, task = read([record(1)], [record(2)]), TABLE, TASK
    table = report["result"]["table_results"][1]
    if fault == "source":
        text += " "
    elif fault == "task":
        task = {**TASK, "prompt_description": "Only the last reading."}
    elif fault == "audit":
        report["audit"]["jobs"][1]["rejected"] = 0
    elif fault == "rejection":
        table["rejections"][0]["raw"]["fields"]["value"]["value"] = "tampered"
    elif fault == "table_input":
        table["evidence"]["table_input"]["table_source"] = "tampered"
    else:
        table["response"]["text"] = '{"records":[]}'
    backend = Mock()
    with pytest.raises(ConfigurationError):
        review_table_doubts(text, task, report, backend=backend)
    assert not backend.calls


@pytest.mark.parametrize("reason", ["content_filter", "length", "max_tokens", "completed", "tool_calls"])
def test_only_finish_reasons_allowed_by_the_first_reader_are_replayable(reason):
    prior = read([record(1)], [record(2)])
    prior["result"]["table_results"][1]["response"]["finish_reason"] = reason
    backend = Mock()
    with pytest.raises(ConfigurationError):
        review_table_doubts(TABLE, TASK, prior, backend=backend)
    assert not backend.calls


def test_unknown_reference_or_bad_quote_stays_local_even_for_same_value():
    report = read([record(1, "unlisted"), record(2, quote="unknown")], [])
    backend = Mock()
    result = review_table_doubts(TABLE, TASK, report, backend=backend)
    assert not backend.calls and result["status"] == "partial_execution"
    assert len(result["groups"]) == 2
    assert all(g["role"] == "uncertain" and g["error"] == "unresolved_source_or_field" for g in result["groups"])


@pytest.mark.parametrize(("reply", "code"), [
    ({"role": "header", "refs": ["unknown"]}, "invalid_response"),
    ({"role": "drop", "refs": ["context-0"]}, "invalid_response"),
    (BackendResponse(text="{}", finish_reason="length"), "truncated_response"),
    (BackendError("Unavailable", code="timeout"), "timeout")])
def test_failed_vote_is_retained_alongside_successful_sibling(reply, code):
    report = read([record(1)], [record(2, HEADER, "reading")])
    backend = Mock(reply, {"role": "header", "refs": [HEADER]})
    result = review_table_doubts(TABLE, TASK, report, backend=backend)
    first, second = result["groups"]
    assert result["status"] == "partial_execution" and result["attempts"] == 2
    assert first["error"] == code and first["role"] == "uncertain" and first["members"]
    assert second["role"] == "header"


def test_context_overflow_and_authentication_pause_leave_all_questions_visible():
    report = read([record(1)], [record(2, HEADER, "reading")])
    backend = Mock(BackendError("Stop", code="authentication_error"))
    local = review_table_doubts(TABLE, TASK, report, backend=backend, context_tokens=1)
    assert not backend.calls and local["plan"]["planned_calls"] == 0
    assert [g["error"] for g in local["groups"]] == ["context_overflow"] * 2
    result = review_table_doubts(TABLE, TASK, report, backend=backend)
    assert [g["error"] for g in result["groups"]] == ["authentication_error", "not_sent"]
    assert len(backend.calls) == 1


def test_prior_truncation_stays_visible_and_valid_sibling_can_be_reviewed():
    reader = Mock(BackendResponse(text='{"records":[', finish_reason="length"), {"records": [record(2)]})
    prior = first_read(TABLE, TASK, table_data_rows=3, backend=reader)
    result = review_table_doubts(TABLE, TASK, prior, backend=Mock({"role": "context", "refs": ["context-0"]}))
    assert result["status"] == "partial_execution"
    assert result["plan"]["prior_failures"] == [{"chunk_id": "table-0001.1", "code": "truncated_response"}]
    assert result["attempts"] == 1 and result["groups"][0]["role"] == "context"
