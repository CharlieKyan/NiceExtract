"""Opt-in pooling never adds a call to the document's combined ceiling."""

import json

import pytest

from niceextract import ContextOptions, ExecutionOptions, extract
from niceextract.cli import _parser, _resume_command, main
from niceextract.errors import BackendError, ConfigurationError
from niceextract.models import BackendResponse
from niceextract.registry import BackendRegistry
from test_cli_output_dir import RESPONSE, SOURCE, TASK, read, setup_cli
from test_verification_loop import LookupBackend


PAPER = SOURCE + " " + "a" * 380 + ".\n\n" + "b" * 401 + "."


class Reader:
    name, mode, output_protocol, max_attempts = "synthetic", "replay", "flat-v1", 1

    def __init__(self):
        self.calls = []

    def generate(self, request):
        key = request.chunk_id
        self.calls.append(key)
        if key.startswith("verify-"):
            return LookupBackend(unknown=True).generate(request)
        if key.startswith("supplement-"):
            return BackendResponse(text='{"findings":[]}')
        if len(self.calls) == 1:
            return BackendResponse(text='{"records":[', finish_reason="length")
        record = {**RESPONSE["records"][0], "name_handling": "uncertain",
                  "statement_basis": "reported", "reported_use": "measured",
                  "source_property": "mass", "row_relation": None}
        records = [record] if SOURCE in request.messages[-1]["content"] else []
        return BackendResponse(text=json.dumps({"records": records}))


def command(tmp_path):
    argv, _, _ = setup_cli(tmp_path, source=PAPER)
    (tmp_path/"task.json").write_text(json.dumps({"columns": {"name": "Sample name", "mass": "Reported mass"}}))
    reader = Reader()
    registry = BackendRegistry()
    registry.register("synthetic", lambda **kwargs: reader)
    return [*argv, "--observation-protocol", "source-v2", "--table-subject", "specimens",
            "--max-model-calls", "1", "--max-analysis-calls", "2", "--analysis-max-steps", "1",
            "--passes", "2", "--pass-calls", "1", "--output-dir", str(tmp_path/"run")], registry, reader


def test_preflight_shows_combined_cap_without_sending(tmp_path, capsys):
    argv, registry, reader = command(tmp_path)
    assert main([*argv, "--share-recovery-budget", "--check"], registry=registry) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["recovery_budget"]["combined_generation_limit"] == plan["max_http_attempts_upper_bound"] == 4
    assert plan["recovery_budget"]["maximum_extraction_allocation"] == 3
    assert plan["recovery_budget"]["minimum_analysis_allocation"] == 1
    assert not reader.calls


@pytest.mark.parametrize("concurrency", [1, 2])
def test_split_finishes_in_one_invocation_and_preserves_verification(tmp_path, concurrency):
    argv, registry, reader = command(tmp_path)
    assert main([*argv, "--share-recovery-budget", "--max-concurrency", str(concurrency)], registry=registry) == 0
    run = tmp_path/"run"
    assert len(reader.calls) == 4
    assert reader.calls[-1].startswith("verify-")
    summary = read(run/"diagnostics/execution/summary.json")
    assert summary["calls_reserved"] == 3 and summary["completed_chunks"] == 2
    budget = read(run/"analysis/analysis.json")["budget"]
    assert budget["total_reserved"] == 4 and budget["limit"] == 1
    assert budget["recovery"]["extraction_borrowed"] == 2
    assert not budget["independent_analysis_budget"]
    assert read(run/"passes/passes.json")["stop_reason"] == "zero_budget"
    assert (run/"passes/final/dataset/main.csv").is_file()


def test_unpooled_run_still_stops_at_explicit_extraction_limit(tmp_path):
    argv, registry, reader = command(tmp_path)
    assert main(argv, registry=registry) == 1  # No usable leaf before the hard stop.
    assert read(tmp_path/"run/diagnostics/execution/summary.json")["calls_reserved"] == 1
    assert len([k for k in reader.calls if not k.startswith("supplement-")]) == 1


@pytest.mark.parametrize(("shared", "limit", "expected_attempts", "completed"), [
    (False, 2, [1, 2], 1),   # Independent stage caps are unchanged.
    (True, 2, [1, 2, 1], 2),  # The regeneration displaced an unread primary chunk.
    (True, 1, [1], 0),       # No borrowing to pay for a regeneration itself.
])
def test_format_retry_can_only_restore_displaced_first_attempts(tmp_path, shared, limit, expected_attempts, completed):
    class Regenerate(Reader):
        def generate(self, request):
            self.calls.append((request.chunk_id, request.format_attempt))
            if len(self.calls) == 1:
                return BackendResponse(text="invalid JSON", finish_reason="stop")
            return BackendResponse(text='{"records":[]}', finish_reason="stop")

    reader = Regenerate()
    opts = dict(backend=reader, backend_identity="synthetic-format", table_subject="specimens",
                execution=ExecutionOptions(max_model_calls=limit), max_analysis_calls=2, analysis_max_steps=1,
                recovery_call_limit=limit + 2 if shared else None, max_chunk_chars=500, max_concurrency=1,
                output_dir=tmp_path/"run", format_retries=1, progress="quiet")
    result = extract(PAPER, TASK, **opts)
    summary = read(tmp_path/"run/diagnostics/execution/summary.json")
    assert summary["initial_chunks"] == 2 and summary["completed_chunks"] == completed
    assert [attempt for _, attempt in reader.calls] == expected_attempts
    assert len({key for key, attempt in reader.calls if attempt == 1}) == expected_attempts.count(1)
    if completed == 2:
        assert summary["policy_changes"] == [{"format_recovery": {"from": 2, "to": 3}}]
        assert result.analysis["budget"]["recovery"]["extraction_borrowed"] == 1
        assert result.analysis["budget"]["limit"] == 1
    else:
        assert not summary["policy_changes"]
        assert result.chunk_failures[-1]["code"] == "call_budget_exhausted"


def test_inflight_format_reservation_does_not_starve_a_parallel_sibling(tmp_path):
    from threading import Event

    retry_started = Event()
    last_started = Event()

    class ParallelReader(Reader):
        def generate(self, request):
            self.calls.append(request.chunk_id)
            if request.chunk_id.endswith("0001"):
                if request.format_attempt == 1:
                    return BackendResponse(text="bad JSON", finish_reason="stop")
                retry_started.set()
                assert last_started.wait(5)
            elif request.chunk_id.endswith("0002"):
                assert retry_started.wait(5)
            else:
                last_started.set()
            return BackendResponse(text='{"records":[]}', finish_reason="stop")

    reader = ParallelReader()
    result = extract(PAPER + "\n\n" + "c" * 400, TASK, backend=reader, backend_identity="parallel-format",
                     execution=ExecutionOptions(max_model_calls=3), table_subject="specimens",
                     max_chunk_chars=500, max_concurrency=2, format_retries=1,
                     max_analysis_calls=2, analysis_max_steps=1, recovery_call_limit=5,
                     output_dir=tmp_path/"run", progress="quiet")
    assert result.format_status == "complete"
    assert len(reader.calls) == 4 and len(set(reader.calls)) == 3
    assert result.analysis["budget"]["limit"] == 1


def test_automatic_routes_also_protect_an_unread_chunk_after_format_retry(tmp_path, monkeypatch):
    from test_analysis_routes import TASK as typed_task, envelope, install_http

    def respond(body, payload):
        return envelope({"bad_key": []} if len(sent) == 1 else {"records": []})

    sent = install_http(monkeypatch, tmp_path, respond)
    result = extract(PAPER, typed_task, model="unregistered-science-model",
                     base_url="https://unregistered-analysis.invalid/v1", api_key="synthetic-analysis-secret",
                     execution=ExecutionOptions(max_model_calls=2), table_subject="samples",
                     context=ContextOptions(mode="none"), max_chunk_chars=500, max_concurrency=1, format_retries=1,
                     max_analysis_calls=2, analysis_max_steps=1, recovery_call_limit=4,
                     output_dir=tmp_path/"auto", progress="quiet")
    assert result.format_status == "complete" and len(sent) == 3
    assert [item.format_attempt for item in result.run.generation_attempts] == [1, 2, 1]
    assert result.analysis["budget"]["limit"] == 1


def test_short_pool_reserves_verification_and_never_offers_spent_credit_twice(tmp_path):
    argv, registry, reader = command(tmp_path)
    argv += ["--share-recovery-budget", "--max-analysis-calls", "1", "--max-concurrency", "1"]
    assert main(argv, registry=registry) == 4
    run = tmp_path/"run"
    assert len(reader.calls) == 3 and reader.calls[-1].startswith("verify-")
    assert read(run/"result.json")["chunk_failures"][0]["code"] == "call_budget_exhausted"
    assert (run/"passes/final/dataset/main.partial.csv").is_file()
    args = _parser().parse_args(argv)
    args.recovery_call_limit = 3
    guidance = _resume_command(args, run/"diagnostics/execution/checkpoint.json").replace("'", "")
    assert "--share-recovery-budget" not in guidance and "--max-model-calls 2" in guidance
    assert "--max-analysis-calls 1" in guidance and "--pass-calls 0" in guidance
    assert main([*argv, "--resume", str(run), "--output-dir", str(tmp_path/"other")], registry=registry) == 1
    assert len(reader.calls) == 3


def test_saved_pooled_run_reuses_all_calls_without_a_second_loan(tmp_path):
    argv, registry, reader = command(tmp_path)
    assert main([*argv, "--share-recovery-budget"], registry=registry) == 0
    assert main([*argv, "--resume", str(tmp_path/"run"), "--output-dir", str(tmp_path/"second"),
                 "--max-model-calls", "3", "--max-analysis-calls", "1", "--pass-calls", "0"],
                registry=registry) == 0
    assert len(reader.calls) == 4
    assert read(tmp_path/"second/diagnostics/execution/summary.json")["reused_chunks"] == 2


def test_resume_guidance_counts_inflight_rereads_and_will_not_guess(tmp_path, capsys):
    import sqlite3
    from contextlib import closing
    from niceextract import RunTrace
    from niceextract.cli import _show_analysis_retry

    argv, registry, reader = command(tmp_path)
    argv += ["--share-recovery-budget", "--max-analysis-calls", "3"]
    assert main(argv, registry=registry) == 0
    assert len(reader.calls) == 5 and reader.calls[-1].startswith("supplement-")
    args = _parser().parse_args(argv)
    args.recovery_call_limit = 5
    checkpoint = tmp_path/"run/diagnostics/execution/checkpoint.json"
    ledger = tmp_path/"run/passes/ledger.sqlite"
    with closing(sqlite3.connect(ledger)) as db:
        db.execute("UPDATE attempts SET state='started'")
        db.commit()
    command_line = _resume_command(args, checkpoint).replace("'", "")
    assert "--max-model-calls 3" in command_line and "--max-analysis-calls 1" in command_line
    assert "--pass-calls 1" in command_line
    trace = RunTrace(None)
    trace.directory = checkpoint.parent.parent
    _show_analysis_retry(args, trace, {"retryable_jobs": ["verify-0001"], "budget": {"limit": 2, "reserved": 1}})
    guidance = capsys.readouterr().err
    assert "No verification retry fits" in guidance and "--retry-analysis-job" not in guidance
    ledger.rename(ledger.with_suffix(".unavailable"))
    assert "Resume command unavailable" in _resume_command(args, checkpoint)
    assert not ledger.exists()


@pytest.mark.parametrize("damage", ["missing", "empty", "lost_entries"])
def test_resume_checks_the_prior_reread_ledger_before_dispatch(tmp_path, capsys, damage):
    from contextlib import closing
    import sqlite3

    argv, registry, reader = command(tmp_path)
    argv += ["--max-model-calls", "3", "--max-analysis-calls", "2"]
    assert main(argv, registry=registry) == 0
    ledger = tmp_path / "run/passes/ledger.sqlite"
    if damage == "lost_entries":
        with closing(sqlite3.connect(ledger)) as db:
            db.execute("DELETE FROM attempts")
            db.commit()
    else:
        ledger.rename(ledger.with_suffix(".saved"))
        if damage == "empty":
            ledger.touch()
    before = list(reader.calls)
    for dest, flag in [("check", ["--check"]), ("new", [])]:
        assert main([*argv, "--resume", str(tmp_path / "run"), "--output-dir", str(tmp_path / dest), *flag],
                    registry=registry) == 1
        assert "prior supplement ledger" in capsys.readouterr().err
    assert reader.calls == before
    if damage == "missing":
        assert not ledger.exists()


def test_verification_access_error_stops_later_reread_dispatch(tmp_path, capsys):
    argv, registry, reader = command(tmp_path)
    prior = reader.generate

    def block_verification(request):
        if request.chunk_id.startswith("verify-"):
            reader.calls.append(request.chunk_id)
            raise BackendError("Forbidden", status_code=403, code="permission_denied")
        return prior(request)

    reader.generate = block_verification
    assert main([*argv, "--max-model-calls", "3"], registry=registry) == 2
    assert read(tmp_path / "run/analysis/analysis.json")["service_blocked"]
    assert read(tmp_path / "run/passes/passes.json")["service_blocked"]
    assert not any(key.startswith("supplement-") for key in reader.calls)
    assert "Check credentials" in capsys.readouterr().err


def test_intermediate_run_without_passes_still_uses_the_first_ledger(tmp_path):
    from niceextract.cli import _prior_pass_config

    argv, registry, reader = command(tmp_path)
    argv += ["--max-model-calls", "3", "--max-analysis-calls", "2"]
    assert main(argv, registry=registry) == 0
    before = list(reader.calls)
    assert any(key.startswith("supplement-") for key in before)
    mid = tmp_path / "mid"
    assert main([*argv, "--resume", str(tmp_path / "run"), "--output-dir", str(mid),
                 "--passes", "1"], registry=registry) == 0
    assert not (mid / "passes").exists()
    assert _prior_pass_config(mid)["ledger"] == str((tmp_path / "run/passes/ledger.sqlite").resolve())
    assert main([*argv, "--resume", str(mid), "--output-dir", str(tmp_path / "last")], registry=registry) == 0
    assert reader.calls == before


def test_pooled_guidance_keeps_all_credits_when_rounding_would_lose_one(tmp_path):
    from contextlib import closing
    import sqlite3
    from niceextract.cli import _pooled_resume_limits

    argv, registry, reader = command(tmp_path)
    argv += ["--share-recovery-budget", "--max-analysis-calls", "3"]
    assert main(argv, registry=registry) == 0
    args = _parser().parse_args(argv)
    args.passes = 3
    args.recovery_call_limit = 7
    with closing(sqlite3.connect(tmp_path / "run/passes/ledger.sqlite")) as db:
        db.execute("INSERT INTO attempts(job,provider,state) VALUES ('A','local','started'),('B','local','started')")
        db.commit()
    limits = _pooled_resume_limits(args, tmp_path / "run/diagnostics/execution/checkpoint.json")
    assert limits == dict(max_model_calls=3, max_analysis_calls=1, passes=2, pass_calls=3)


def test_project_preflight_accounts_for_each_pool_once(tmp_path, capsys):
    _, registry, reader = command(tmp_path)
    path = tmp_path/"project.json"
    (tmp_path/"subject.txt").write_text("one sample")
    project = {"task": "task.json", "table_subject_file": "subject.txt",
               "options": {"base_url": "https://synthetic.invalid/v1", "model": "synthetic-output-model",
                           "adapter": "synthetic", "share_recovery_budget": True,
                           "max_model_calls": 1, "max_analysis_calls": 2, "pass_calls": 1},
               "documents": [{"input": "paper.md", "id": "one"},
                             {"input": "paper.md", "id": "two", "max_model_calls": 3}]}
    path.write_text(json.dumps(project))
    assert main(["extract", "--project", str(path), "--passes", "2", "--check"], registry=registry) == 0
    plan = json.loads(capsys.readouterr().out)
    assert [entry["model_post_limit"] for entry in plan["documents"]] == [4, 6]
    assert [entry["recovery_budget"]["maximum_extraction_allocation"] for entry in plan["documents"]] == [2, 4]
    assert plan["model_post_limit"] == 10 and not reader.calls


def test_automatic_field_preparation_counts_against_the_same_limit(tmp_path, monkeypatch):
    from test_analysis_routes import envelope, install_http

    def respond(body, payload):
        if "fields" in payload:
            return envelope({"field_types": {"mass": {"kind": "numeric"}}})
        return envelope({"records": []}, finish="length" if len(sent) == 2 else "stop")

    sent = install_http(monkeypatch, tmp_path, respond)
    result = extract(PAPER, TASK, model="unregistered-science-model",
                     base_url="https://unregistered-analysis.invalid/v1", api_key="synthetic-analysis-secret",
                     execution=ExecutionOptions(max_model_calls=2), table_subject="samples",
                     max_analysis_calls=3, analysis_max_steps=1, recovery_call_limit=5,
                     output_dir=tmp_path/"auto", progress="quiet")
    assert result.format_status == "complete" and len(sent) == 4
    budget = result.analysis["budget"]
    assert budget["limit"] == 1 and budget["extraction_reserved"] == 3
    assert budget["recovery"]["preparation_reserved"] == 1


def test_multi_rounds_keep_the_last_partial_round_within_the_cap(tmp_path):
    from niceextract.extraction_passes import run_extraction_passes
    from test_extraction_passes import Reader as SupplementReader, frozen

    paragraph = "Alpha mass was 7 kg.\n" + ("irrelevant " * 160) + ".\n"
    source, run = frozen(tmp_path, paragraph * 12)
    reader = SupplementReader()
    result = run_extraction_passes(source, run, output_dir=tmp_path/"passes", passes=4,
        calls_per_pass=2, backend=reader, additional_call_limit=3, mode="discovery")
    assert result["attempts_used"] == len(reader.packets) == 3
    assert result["rounds"][1]["attempts_used"] == 2
    assert result["rounds"][2]["attempts_used"] == 3


@pytest.mark.parametrize("limit", [True, 0, 2, 3.0])
def test_invalid_total_never_dispatches(limit):
    reader = Reader()
    with pytest.raises(ConfigurationError, match="recovery_call_limit"):
        extract(PAPER, TASK, backend=reader, execution=ExecutionOptions(max_model_calls=1),
                table_subject="specimens", max_analysis_calls=2, recovery_call_limit=limit)
    assert not reader.calls


def test_optional_table_gap_never_uses_the_pool(tmp_path):
    from test_table_coverage_reread import Reader as TableReader, SOURCE as TABLE

    reader = TableReader()
    result = extract(TABLE, TASK, backend=reader, backend_identity="synthetic-coverage",
        execution=ExecutionOptions(max_model_calls=2), table_subject="sites",
        max_analysis_calls=5, recovery_call_limit=7, output_dir=tmp_path/"table", progress="quiet")
    assert reader.calls[:2] == ["table-0001", "prose-0001"]
    assert not any(key.endswith(".coverage") for key in reader.calls)
    assert result.table_results[0].evidence["coverage_reread"]["status"] == "budget_exhausted"
    assert result.analysis["budget"]["recovery"]["extraction_borrowed"] == 0


def test_uncertain_transport_outcome_is_not_spent_again(tmp_path):
    class Interrupted(Reader):
        def generate(self, request):
            if request.chunk_id.endswith(".2"):
                self.calls.append(request.chunk_id)
                raise BackendError("No confirmed outcome", code="transport_error", attempts=1)
            return super().generate(request)

    reader = Interrupted()
    opts = dict(backend=reader, backend_identity="synthetic-interruption", max_concurrency=1,
                table_subject="specimens", max_analysis_calls=5,
                observation_protocol="source-v2", progress="quiet")
    task = {"columns": {"name": "Sample name", "mass": "Reported mass"}}
    result = extract(PAPER, task, execution=ExecutionOptions(max_model_calls=1),
                     recovery_call_limit=8, output_dir=tmp_path/"first", **opts)
    assert result.format_status == "partial_execution"
    assert result.chunk_failures[0]["code"] == "transport_error"
    before = list(reader.calls)
    resumed = extract(PAPER, task, execution=ExecutionOptions(max_model_calls=3),
                      output_dir=tmp_path/"next", resume_from=tmp_path/"first", **opts)
    assert resumed.chunk_failures[0]["code"] == "outcome_unknown"
    assert reader.calls == before
