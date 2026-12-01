import json

import pytest

from attestextract import ContextOptions, ExecutionOptions, extract
from attestextract.errors import BackendError, InvalidResponseError
from attestextract.execution import digest
from attestextract.models import BackendResponse
from attestextract.task_input import compile_task


SOURCE = "A reads 1 m. B reads 2 m. C reads 3 m."
TASK = compile_task(prompt_description="Read the measurements.", field_list={"length": "Reported length."})


class Reader:
    name = "gap-checkpoint-fixture"
    mode = "live"

    def __init__(self, gap_reply=None):
        self.requests = []
        self.gap_reply = gap_reply

    def generate(self, request):
        self.requests.append(request)
        text = '{"records":[]}'
        if "B reads" in request.messages[-1]["content"] and self.gap_reply is not None:
            if isinstance(self.gap_reply, BaseException):
                raise self.gap_reply
            if isinstance(self.gap_reply, BackendResponse):
                return self.gap_reply
            text = self.gap_reply
        return BackendResponse(text=text, finish_reason="stop")


def run(directory, reader, *, budget=6, resume=None):
    return extract(SOURCE, TASK, observation_protocol="source-v2", backend=reader, backend_identity=reader.name,
                   execution=ExecutionOptions(adaptive_chunking=False, max_model_calls=budget, max_split_depth=0),
                   max_chunk_chars=14, context=ContextOptions(mode="none"), table_mode="text", format_retries=1,
                   progress="quiet", output_dir=directory, resume_from=resume)


def test_old_stopped_checkpoint_completes_pending_before_spending_on_known_gap(tmp_path, monkeypatch):
    old = tmp_path / "dev61"
    first = Reader('{"records":[')
    with monkeypatch.context() as legacy:
        legacy.setattr("attestextract.prose_syntax_retry.split_verified_syntax_failure", lambda *args: [])
        with pytest.raises(InvalidResponseError):
            run(old, first)
    source = old / "diagnostics/execution/checkpoint.json"
    state = json.loads(source.read_bytes())["state"]
    state["package_version"] = "0.1.0.dev61"
    for node in state["nodes"].values():
        del node["prose_gap"]
    source.write_text(json.dumps({"state": state, "sha256": digest(state)}), encoding="utf-8")
    original = source.read_bytes()
    completed, gap, pending = state["roots"]
    assert [r.chunk_id for r in first.requests] == [completed, gap, gap]

    limited = Reader()
    partial = tmp_path / "partial"
    result = run(partial, limited, budget=4, resume=old)
    assert [r.chunk_id for r in limited.requests] == [pending]
    assert result.run.response_count == 4
    assert result.prose_gaps == [{"chunk_id": gap, "body_segments": [{"start": 13, "end": 26}],
                                  "reason": "unsplittable_json_syntax", "calls_reserved": 2,
                                  "retry_reserved": False, "retry_status": "available"}]

    repair = Reader()
    resolved = run(tmp_path / "resolved", repair, budget=5, resume=partial)
    assert [(r.chunk_id, r.format_attempt) for r in repair.requests] == [(gap, 3)]
    assert resolved.run.response_count == 5 and resolved.prose_gaps == []
    assert source.read_bytes() == original


@pytest.mark.parametrize("interruption", [KeyboardInterrupt(), BackendError("read timeout", code="timeout")])
def test_reserved_recovery_with_unknown_outcome_is_never_resent(tmp_path, interruption):
    partial, interrupted, resumed = (tmp_path / name for name in ("partial", "interrupted", "resumed"))
    initial = run(partial, Reader('{"records":['))
    key = initial.prose_gaps[0]["chunk_id"]
    crash = Reader(interruption)
    with pytest.raises(type(interruption)):
        run(interrupted, crash, resume=partial)
    assert [(r.chunk_id, r.format_attempt) for r in crash.requests] == [(key, 3)]
    no_repeats = Reader()
    result = run(resumed, no_repeats, resume=interrupted)
    assert not no_repeats.requests
    gap, = result.prose_gaps
    assert gap["retry_status"] == "outcome_unknown" and gap["calls_reserved"] == 3
    assert json.loads((resumed / "diagnostics/execution/summary.json").read_bytes())["calls_reserved"] == 5


@pytest.mark.parametrize(("received", "code"), [
    (BackendError("known truncation", code="truncated_response"), "truncated_response"),
    (InvalidResponseError("truncated", code="truncated_response", response_metadata={"finish_reason": "length"}),
     "truncated_response"),
    (BackendResponse(text='{"records":[]}', finish_reason="length"), "truncated_response"),
    (InvalidResponseError("refusal", code="refusal", response_metadata={"finish_reason": "content_filter"}), "refusal"),
    (BackendResponse(text="", finish_reason="content_filter"), "invalid_response"),
])
def test_known_incomplete_third_reply_preserves_partial_delivery(tmp_path, received, code):
    partial, attempted, final = (tmp_path / name for name in ("partial", "attempted", "final"))
    initial = run(partial, Reader('{"records":['))
    key = initial.prose_gaps[0]["chunk_id"]
    limited = Reader(received)
    result = run(attempted, limited, resume=partial)
    assert [(r.chunk_id, r.format_attempt) for r in limited.requests] == [(key, 3)]
    assert result.format_status == "partial_format_error"
    gap, = result.prose_gaps
    assert gap["retry_status"] == "exhausted" and gap["calls_reserved"] == 3
    state = json.loads((attempted / "diagnostics/execution/checkpoint.json").read_bytes())["state"]
    assert state["nodes"][key]["error_code"] == code and not state["nodes"][key]["children"]
    cached = Reader()
    assert run(final, cached, resume=attempted).prose_gaps == result.prose_gaps
    assert not cached.requests
