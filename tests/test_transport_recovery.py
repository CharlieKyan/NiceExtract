"""Explicitly scoped replacements use real HTTP parsing and synthetic interrupted bodies."""

from concurrent.futures import ThreadPoolExecutor
import json
import shutil

import httpx
import pytest

from niceextract import ExecutionOptions, extract
from niceextract.backends import OpenAICompatibleBackend
from niceextract.cli import main
from niceextract.errors import BackendError, ConfigurationError
from test_cli_output_dir import hashes, read
from test_parallel_chunks import TASK
from test_table_coverage_reread import SOURCE
from test_transport_policy import completion, intercept_clients


class LostBody(httpx.SyncByteStream):
    def __iter__(self):
        yield b'{"choices": [{"message": {"content":"private interrupted fragment'
        raise httpx.RemoteProtocolError("sensitive diagnostic")


class InterruptedBody(httpx.SyncByteStream):
    def __iter__(self):
        yield b'{"choices": ['
        raise KeyboardInterrupt


class Endpoint:
    def __init__(self):
        self.sent = []
        self.lose_table = True
        self.lose_text = False
        self.truncate = False
        self.error = None
        self.interrupt = False

    def __call__(self, request):
        if request.method == "GET":
            return httpx.Response(401)
        payload = json.loads(request.content)
        self.sent.append(payload)
        if self.interrupt:
            return httpx.Response(200, stream=InterruptedBody())
        table = json.loads(payload["messages"][-1]["content"]).get("table")
        if self.error:
            return httpx.Response(self.error)
        if (table and self.lose_table) or (not table and self.lose_text):
            return httpx.Response(200, stream=LostBody())
        answer = completion()
        if self.truncate and table:
            answer["choices"][0]["finish_reason"] = "length"
            self.truncate = False
        return httpx.Response(200, json=answer)

    def run(self, root, prior=None, *, budget=8, concurrency=1, task=TASK, protect=True, **kw):
        backend = OpenAICompatibleBackend("https://models.invalid/v1", "test-reader",
                                          transport=httpx.MockTransport(self), retry_unsent=protect)
        return extract(SOURCE, task, backend=backend, output_dir=root, progress="quiet",
                       execution=ExecutionOptions(max_model_calls=budget),
                       max_concurrency=concurrency, resume_from=prior, **kw)


def test_same_request_keeps_other_failed_chunks_pending_and_cannot_be_spent_twice(tmp_path):
    server = Endpoint()
    server.lose_text = True
    old = tmp_path / "first"
    server.run(old)
    before = hashes(old)
    original = server.sent[0]
    assert len(server.sent) == 2
    diag = read(old / "diagnostics/http/table-0001.attempt-1.transport.json")
    assert diag["request_outcome"] == "unknown"
    assert diag["connection_observation"]["headers_received"] is True
    assert "sensitive diagnostic" not in str(diag)
    server.lose_table = server.lose_text = False
    held = tmp_path / "held"
    assert server.run(held, old).format_status == "failed_execution"
    assert len(server.sent) == 2
    result = server.run(tmp_path / "replaced", held, retry_unknown_chunk="table-0001")
    assert server.sent[2:] == [original]
    assert [x["chunk_id"] for x in result.chunk_failures] == ["prose-0001"]
    assert result.table_results[0].chunk_id == "table-0001"
    assert hashes(old) == before
    with pytest.raises(ConfigurationError, match="already has"):
        server.run(tmp_path / "again", old, split_unknown_table="table-0001")
    copy = shutil.copytree(old, tmp_path / "copy")
    with pytest.raises(ConfigurationError, match="already has"):
        server.run(tmp_path / "again-copy", copy, retry_unknown_chunk="table-0001")
    assert len(server.sent) == 3


def test_split_replacement_uses_disjoint_cells_and_cached_text_then_resumes_without_posts(tmp_path):
    server = Endpoint()
    first = tmp_path / "first"
    server.run(first)
    server.lose_table = False
    result = server.run(tmp_path / "new", first, split_unknown_table="table-0001", budget=4)
    assert result.format_status == "complete"
    assert len(server.sent) == 4
    windows = [json.loads(p["messages"][-1]["content"])["table"]["window"] for p in server.sent[2:]]
    assert [w["chunk_id"] for w in windows] == ["table-0001.1", "table-0001.2"]
    assert windows[0]["end"] == windows[1]["start"]
    assert set(windows[0]["owned_cell_refs"]).isdisjoint(windows[1]["owned_cell_refs"])
    state = read(tmp_path / "new/diagnostics/execution/checkpoint.json")["state"]
    assert state["calls_used"] == 4 and state["nodes"]["table-0001"]["calls"] == 1
    assert state["nodes"]["table-0001"]["error_code"] == "transport_error"
    assert server.run(tmp_path / "resume", tmp_path / "new").format_status == "complete"
    assert len(server.sent) == 4


@pytest.mark.parametrize("mode", ["bad_id", "no_budget", "not_lost", "changed_body", "no_receipt", "sent_false"])
def test_mismatch_or_insufficient_budget_never_dispatches_or_claims_replacement(tmp_path, mode):
    server = Endpoint()
    first = tmp_path / "first"
    server.run(first)
    diagnoses = first / "diagnostics"
    receipt = diagnoses / "http/table-0001.attempt-1.transport.json"
    if mode == "no_receipt":
        receipt.unlink()
    if mode == "changed_body":
        (diagnoses / "requests/table-0001.request.json").write_text("{}")
    if mode == "sent_false":
        receipt.write_text(json.dumps(dict(read(receipt), request_outcome="not_sent")))
    key = {"bad_id": "../table-0001", "not_lost": "prose-0001"}.get(mode, "table-0001")
    with pytest.raises(ConfigurationError):
        server.run(tmp_path / "new", first, split_unknown_table=key, budget=3 if mode == "no_budget" else 4)
    assert len(server.sent) == 2
    assert not (tmp_path / ".niceextract-recovery").exists()


def test_custom_backend_identity_cannot_hide_an_endpoint_change(tmp_path):
    server = Endpoint()
    first = tmp_path / "first"
    server.run(first, backend_identity="reader")
    with pytest.raises(ConfigurationError, match="endpoint identity"):
        server.run(tmp_path / "new", first, backend_identity="reader", retry_unknown_chunk="table-0001")
    assert len(server.sent) == 2


def test_new_failure_or_truncation_cannot_authorize_another_post(tmp_path):
    server = Endpoint()
    old = tmp_path / "first"
    server.run(old)
    again = tmp_path / "again"
    result = server.run(again, old, retry_unknown_chunk="table-0001")
    assert result.chunk_failures[0]["code"] == "transport_error"
    assert len(server.sent) == 3
    with pytest.raises(ConfigurationError):
        server.run(tmp_path / "third", again, retry_unknown_chunk="table-0001")
    assert len(server.sent) == 3
    server.run(tmp_path / "other")
    server.lose_table, server.truncate = False, True
    result = server.run(tmp_path / "last", tmp_path / "other", retry_unknown_chunk="table-0001")
    assert result.chunk_failures[0]["code"] == "truncated_response"
    assert len(server.sent) == 6


@pytest.mark.parametrize("status", [401, 429])
def test_failed_replacement_never_unlocks_the_original_post(tmp_path, status):
    server = Endpoint()
    server.lose_table, server.lose_text = False, True
    first, second = tmp_path / "first", tmp_path / "second"
    server.run(first)
    server.error = status
    server.run(second, first, retry_unknown_chunk="prose-0001")
    server.error = None
    resumed = server.run(tmp_path / "resume", second)
    assert resumed.chunk_failures[0]["code"] == "outcome_unknown"
    assert len(server.sent) == 3


def test_two_processes_starting_from_the_same_checkpoint_have_one_reservation(tmp_path):
    server = Endpoint()
    first = tmp_path / "original"
    server.run(first)
    server.lose_table = False

    def attempt(name):
        try:
            return server.run(tmp_path / name, first, retry_unknown_chunk="table-0001").format_status
        except ConfigurationError as exc:
            assert "already has" in str(exc)
            return "blocked"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt, ("left", "right"))) == ["blocked", "complete"]
    assert len(server.sent) == 3


def test_serial_transport_loss_needs_explicit_authorization(tmp_path):
    server = Endpoint()
    first = tmp_path / "first"
    with pytest.raises(BackendError):
        server.run(first, concurrency=None, protect=False)
    assert read(first/"diagnostics/execution/checkpoint.json")["state"]["nodes"]["table-0001"]["parallel_unconfirmed"]
    server.lose_table = False
    result = server.run(tmp_path / "second", first, concurrency=None)
    assert result.chunk_failures[0]["code"] == "outcome_unknown"
    assert len(server.sent) == 2  # initial table and the previously unsent prose


def test_serial_interruption_with_protection_cannot_repost_the_same_request(tmp_path):
    server = Endpoint()
    server.interrupt = True
    first = tmp_path / "first"
    with pytest.raises(KeyboardInterrupt):
        server.run(first, concurrency=None)
    server.interrupt = server.lose_table = False
    resumed = server.run(tmp_path / "resume", first, concurrency=None)
    assert resumed.chunk_failures[0]["code"] == "outcome_unknown"
    assert len(server.sent) == 2 and server.sent[0] != server.sent[1]


def test_targeted_recovery_refuses_legacy_verification_before_spending(tmp_path):
    from test_analysis_entry import TASK as simple_task

    server = Endpoint()
    first = tmp_path / "first"
    result = server.run(first, task=simple_task, table_subject="sample")
    root = first / "diagnostics"
    (root / "extraction-result.json").write_text(result.model_dump_json(), encoding="utf-8")
    (root / "analysis").mkdir(exist_ok=True)
    (root / "analysis/checkpoint.json").write_text('{"state":{"version":"0.1"}}')
    with pytest.raises(ConfigurationError, match="bounded verification"):
        server.run(tmp_path / "new", first, retry_unknown_chunk="table-0001", task=simple_task, table_subject="sample")
    assert len(server.sent) == 2 and not (tmp_path / ".niceextract-recovery").exists()


def test_cli_preview_makes_no_claim_and_replacement_never_starts_verification(tmp_path, monkeypatch, capsys):
    server = Endpoint()
    intercept_clients(monkeypatch, server)
    monkeypatch.setenv("SYNTHETIC_TOKEN", "local-test-only")
    source, task = tmp_path / "source.md", tmp_path / "task.json"
    source.write_text(SOURCE)
    task.write_text(json.dumps(TASK))
    common = ["extract", "--task", str(task), "--input", str(source), "--base-url", "https://mock.invalid/v1",
              "--model", "test-reader", "--adapter", "openai-compatible",
              "--api-key-env", "SYNTHETIC_TOKEN", "--max-concurrency", "2",
              "--max-model-calls", "6", "--max-attempts", "1", "--retry-unsent", "--progress", "quiet"]
    first = tmp_path / "first"
    assert main([*common, "--output-dir", str(first)]) == 4
    capsys.readouterr()
    argv = [*common, "--resume", str(first), "--split-unknown-table", "table-0001"]
    assert main([*argv, "--output-dir", str(tmp_path/"preview"), "--check"]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["transport_replacement"]["max_new_model_posts"] == 4
    assert preview["transport_replacement"]["duplicate_charge_possible"]
    assert preview["network_calls"] == 0 and len(server.sent) == 2
    assert not (tmp_path / ".niceextract-recovery").exists()
    assert main([*argv, "--output-dir", str(tmp_path/"extra"), "--passes", "2"]) == 1
    capsys.readouterr()
    server.lose_table = False
    assert main([*argv, "--output-dir", str(tmp_path/"new")]) == 0
    assert main([*argv, "--output-dir", str(tmp_path/"again")]) == 1
    assert "Resume in a new run" not in capsys.readouterr().err
    assert len(server.sent) == 4
