"""Synthetic crash, ordering and overlap checks at the public Python entry."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from shutil import copytree
from threading import Barrier, Event, Lock

import httpx
import pytest

from niceextract import ExecutionOptions, extract
from niceextract.errors import BackendError
from niceextract.models import BackendResponse, ExtractionResult
from niceextract.automatic_provenance import validate_automatic_provenance
from niceextract.backends import OpenAICompatibleBackend
from niceextract.parallel_runtime import ParallelRun


TASK = {"name": "Labels", "record_types": {"sample": {"fields": {"label": {"type": "string"}}}}}
TEXT = "Alpha label.\n\nBravo label.\n\nGamma label."


class LabelBackend:
    name = "synthetic"
    output_protocol = "flat-v1"

    def __init__(self, before=None):
        self.before = before
        self.calls = []
        self.lock = Lock()

    def generate(self, request):
        with self.lock:
            self.calls.append(request.chunk_id)
        if self.before:
            self.before(request.chunk_id)
        records = []
        if request.chunk_id.startswith("chunk-"):
            label = {"chunk-0001": "Alpha", "chunk-0002": "Bravo", "chunk-0003": "Gamma"}[request.chunk_id]
            records.append({"record_type": "sample", "values": {"label": label}, "quotes": {"label": label}})
        return BackendResponse(text=json.dumps({"records": records}), model="synthetic", usage={"total_tokens": 3})


def test_source_order_and_evidence_survive_reverse_completion():
    next_done = Event()
    last_done = Event()

    def reverse(key):
        if key == "chunk-0001":
            assert next_done.wait(5)
        elif key == "chunk-0002":
            assert last_done.wait(5)
            next_done.set()
        else:
            last_done.set()

    concurrent = extract(TEXT, TASK, backend=LabelBackend(reverse), max_chunk_chars=15, max_concurrency=3)
    serial = extract(TEXT, TASK, backend=LabelBackend(), max_chunk_chars=15)
    assert [c.fields["label"].value for c in concurrent.candidates] == ["Alpha", "Bravo", "Gamma"]
    assert concurrent.candidates == serial.candidates
    assert concurrent.run.usage == {"total_tokens": 9}
    assert "chunk_failures" not in concurrent.model_dump()


def test_raw_tables_and_prose_can_all_be_in_flight():
    source = "One note.\n\n| A | B |\n| --- | --- |\n| x | 1 |\n\n" + (
        "<table><tr><th>C</th><th>D</th></tr><tr><td>y</td><td>2</td></tr></table>")
    admitted = Barrier(3, timeout=5)
    backend = LabelBackend(lambda key: admitted.wait())
    result = extract(source, TASK, backend=backend, max_concurrency=3)
    assert result.format_status == "complete"
    assert set(backend.calls) == {"table-0001", "table-0002", "prose-0001"}
    assert [table.chunk_id for table in result.table_results] == ["table-0001", "table-0002"]


def test_concurrent_clients_leave_caller_transport_open():
    class SharedTransport(httpx.BaseTransport):
        def __init__(self):
            self.admitted = Barrier(2, timeout=5)
            self.closed = False

        def handle_request(self, request):
            self.admitted.wait()
            assert not self.closed
            return httpx.Response(200, json={"choices": [{
                "message": {"content": '{"records":[]}'}, "finish_reason": "stop",
            }]})

        def close(self):
            self.closed = True

    with SharedTransport() as transport:
        backend = OpenAICompatibleBackend(base_url="https://synthetic.invalid/v1", model="synthetic",
                                         transport=transport)
        result = extract("Alpha label.\n\nBravo label.", TASK, backend=backend,
                         max_chunk_chars=15, max_concurrency=2)
        assert result.format_status == "complete"
        assert result.run.response_count == 2
        assert not transport.closed
    assert transport.closed


@pytest.mark.parametrize("workers", [1, 3])
def test_failed_leaf_isolated_and_accounted_without_persistent_session(workers):
    def fail_one(key):
        if key == "chunk-0002":
            raise BackendError("synthetic private text", code="timeout")

    result = extract(TEXT, TASK, backend=LabelBackend(fail_one), max_chunk_chars=15, max_concurrency=workers)
    payload = result.model_dump(mode="json")
    assert result.format_status == "partial_execution"
    assert [c.fields["label"].value for c in result.candidates] == ["Alpha", "Gamma"]
    assert result.run.request_attempts == 3 and result.run.response_count == 2
    assert result.chunk_failures == [{"chunk_id": "chunk-0002", "code": "timeout", "kind": "prose",
                                      "body_segments": [{"start": 14, "end": 28}]}]
    assert ExtractionResult.model_validate(payload).chunk_failures == result.chunk_failures
    assert "synthetic private text" not in json.dumps(payload)


def test_budget_reservations_cache_and_resume(tmp_path):
    backend = LabelBackend()
    args = dict(text=TEXT, task=TASK, max_chunk_chars=15, backend_identity="synthetic-v1",
                max_concurrency=3, progress="quiet")
    first = tmp_path / "first"
    limited = extract(**args, backend=backend, output_dir=first, execution=ExecutionOptions(max_model_calls=2))
    assert limited.format_status == "partial_execution"
    assert set(backend.calls) == {"chunk-0001", "chunk-0002"}
    assert limited.chunk_failures[0]["code"] == "call_budget_exhausted"
    state = json.loads((first / "diagnostics/execution/checkpoint.json").read_bytes())["state"]
    assert state["calls_used"] == sum(n["calls"] for n in state["nodes"].values()) == 2
    resumed = LabelBackend()
    result = extract(**args, backend=resumed, output_dir=tmp_path / "second",
                     resume_from=first, execution=ExecutionOptions(max_model_calls=3))
    assert resumed.calls == ["chunk-0003"]
    assert result.format_status == "complete" and result.run.usage == {"total_tokens": 9}


@pytest.mark.parametrize("automatic", [False, True])
def test_unconfirmed_calls_cannot_be_resent_by_serial_resume(tmp_path, monkeypatch, automatic):
    first = tmp_path / "original"
    interrupted = tmp_path / "at-submit"
    posts = []

    def lose_reply(key):
        posts.append(key)
        if len(posts) == 1:
            # Capture the actual checkpoint after reservation and before any outcome.
            copytree(first / "diagnostics", interrupted / "diagnostics")
        raise BackendError("fixture timeout", attempts=1, code="timeout")

    if automatic:
        original_client = httpx.Client
        monkeypatch.setenv("NICEEXTRACT_MODEL_CACHE_DIR", str(tmp_path / "profile-cache"))

        def dispatch(request):
            if request.method == "GET":
                return httpx.Response(401)
            try:
                lose_reply("post")
            except BackendError:
                raise httpx.ReadTimeout("fixture timeout", request=request)

        def client(*args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(dispatch)
            return original_client(*args, **kwargs)

        monkeypatch.setattr(httpx, "Client", client)
        connection = {"model": "synthetic-research", "base_url": "https://mock-research.invalid/v1",
                      "api_key": "synthetic-key"}
    else:
        connection = {"backend": LabelBackend(lose_reply), "backend_identity": "synthetic-v1"}
    args = dict(text="Alpha label.", task=TASK, progress="quiet", execution=ExecutionOptions(max_model_calls=3),
                **connection)
    failed = extract(**args, output_dir=first, max_concurrency=2)
    assert failed.format_status == "failed_execution" and failed.chunk_failures[0]["code"] == "timeout"
    for old in (first, interrupted):
        checkpoint = Path("diagnostics/execution/checkpoint.json")
        before = json.loads((old / checkpoint).read_bytes())["state"]
        assert before["nodes"]["chunk-0001"]["parallel_unconfirmed"]
        target = tmp_path / ("resume-" + old.name)
        held = extract(**args, resume_from=old, output_dir=target)
        assert held.format_status == "failed_execution"
        assert held.chunk_failures[0]["code"] == "outcome_unknown"
        assert len(posts) == 1
        assert json.loads((target / checkpoint).read_bytes())["state"]["calls_used"] == 1


def test_automatic_partial_run_keeps_only_successful_chunk_origins(tmp_path, monkeypatch):
    original_client = httpx.Client
    monkeypatch.setenv("NICEEXTRACT_MODEL_CACHE_DIR", str(tmp_path / "model-cache"))

    def dispatch(request):
        if request.method == "GET":
            return httpx.Response(401)
        prompt = json.loads(request.content)["messages"][-1]["content"]
        if "Bravo" in prompt:
            raise httpx.ReadTimeout("synthetic timeout", request=request)
        return httpx.Response(200, json={"model": "fixture", "choices": [
            {"message": {"content": '{"records":[]}'}, "finish_reason": "stop"}]})

    def client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(dispatch)
        return original_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", client)
    output = tmp_path / "run"
    result = extract(TEXT, TASK, max_chunk_chars=15, max_concurrency=3, base_url="https://mixed.invalid/v1",
                     model="synthetic-research", api_key="synthetic-key", output_dir=output, progress="quiet")
    assert result.format_status == "partial_execution"
    assert set(result.run.chunk_provenance) == {"chunk-0001", "chunk-0003"}
    saved = ExtractionResult.model_validate_json((output / "result.json").read_bytes())
    assert [failure["chunk_id"] for failure in saved.chunk_failures] == ["chunk-0002"]
    validate_automatic_provenance(saved)
    # Removing the missing leaf from the receipt must invalidate its failed attempt.
    saved.chunk_failures.clear()
    with pytest.raises(ValueError, match="known routes and completed run branches"):
        validate_automatic_provenance(saved)


@pytest.mark.parametrize("failure,may_resume", [(httpx.ConnectTimeout, True), (httpx.ConnectError, True),
                                               (httpx.ReadTimeout, False)])
def test_fixed_transport_respects_confirmed_non_delivery(tmp_path, failure, may_resume):
    calls = []

    def handle(request):
        if request.method == "GET":
            return httpx.Response(401)
        calls.append("post")
        if len(calls) == 1:
            raise failure("fixture transport failure", request=request)
        return httpx.Response(200, json={"model": "fixed", "choices": [
            {"message": {"content": '{"records":[]}'}, "finish_reason": "stop"}]})

    backend = OpenAICompatibleBackend(base_url="https://safe-resume.invalid/v1", model="fixture",
                                      api_key="synthetic-key", transport=httpx.MockTransport(handle),
                                      max_attempts=1)
    args = dict(text="One sample.", task=TASK, backend=backend, progress="quiet",
                execution=ExecutionOptions(max_model_calls=2))
    first = tmp_path / "first"
    result = extract(**args, output_dir=first, max_concurrency=2)
    assert result.format_status == "failed_execution"
    resumed = extract(**args, resume_from=first, output_dir=tmp_path / "resumed")
    assert resumed.format_status == ("complete" if may_resume else "failed_execution")
    assert len(calls) == (2 if may_resume else 1)
    checkpoint = json.loads((tmp_path / "resumed/diagnostics/execution/checkpoint.json").read_bytes())["state"]
    assert checkpoint["calls_used"] == len(calls)


def test_worker_queue_cannot_spend_pending_chunk_reservations(tmp_path, monkeypatch):
    queued, active, release = Event(), Event(), Event()
    count_lock = Lock()
    turn_count = call_count = 0
    request_turn = ParallelRun.request_turn

    def count_turns(self):
        nonlocal turn_count
        turn = request_turn(self)
        with count_lock:
            turn_count += 1
            if turn_count >= 4:
                queued.set()
        return turn

    def hold_request(key):
        nonlocal call_count
        with count_lock:
            call_count += 1
            if call_count == 2:
                active.set()
        assert release.wait(15)

    monkeypatch.setattr(ParallelRun, "request_turn", count_turns)
    out = tmp_path / "batch"
    with ThreadPoolExecutor(1) as driver:
        job = driver.submit(extract, TEXT, [TASK, TASK], backend=LabelBackend(hold_request),
                            backend_identity="synthetic-v1", max_chunk_chars=15, progress="quiet",
                            output_dir=out, max_concurrency=2)
        try:
            assert queued.wait(10) and active.wait(10)
            states = [json.loads(path.read_bytes())["state"] for path in out.rglob("execution/checkpoint.json")]
            assert len(states) == 2
            assert sum(state["calls_used"] for state in states) == 2
            assert sum(n["calls"] == 0 for state in states for n in state["nodes"].values()) == 4
        finally:
            release.set()
        assert [item.status for item in job.result(timeout=15)] == ["complete", "complete"]
