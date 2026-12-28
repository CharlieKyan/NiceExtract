"""Synthetic reread failures, shared reservations and safe continuation."""

from contextlib import closing
import json
import sqlite3
import ssl

import httpx
import pytest

from niceextract.backends import OpenAICompatibleBackend
from niceextract.dataset_io import assemble_from_files
from niceextract.dataset_statement_review import checked_statements, statement_packs
from niceextract.errors import BackendError
from niceextract.extraction_passes import run_extraction_passes
from niceextract.models import BackendResponse
from test_extraction_passes import Reader as FindingReader, frozen
from test_transport_policy import intercept_clients
from test_unsent_recovery import fail_setup


def windows(count):
    # Two of these sentences do not fit in one source packet.
    return "".join(f"Specimen {i} mass was 7 kg and " + "other " * 460 + ".\n" for i in range(count))


def probe_timeout(**overrides):
    details = dict(phase="preflight", request_outcome="not_sent", model_post_attempts=0)
    return BackendError("private", code="timeout", attempts=0, http_diagnostics={**details, **overrides})


class Reader:
    model = "synthetic"
    base_url = "https://reader.example/v1"
    retry_unsent = True

    def __init__(self, *outcomes):
        self.outcomes = iter(outcomes)
        self.jobs = []

    def generate(self, request):
        self.jobs.append(request.chunk_id)
        outcome = next(self.outcomes, None)
        if isinstance(outcome, BaseException):
            raise outcome
        return BackendResponse(text=outcome or '{"findings":[]}')


def test_failed_reconnect_does_not_block_next_window_or_repeat_its_answer(tmp_path, monkeypatch):
    source, run = frozen(tmp_path, windows(2))
    methods, posted = [], []

    def respond(incoming):
        methods.append(incoming.method)
        if incoming.method == "GET":
            if len(methods) <= 2:
                fail_setup(incoming, TimeoutError(), tcp=True)
            return httpx.Response(401)
        packet = json.loads(json.loads(incoming.content)["messages"][-1]["content"])
        entity = packet["sentences"][0]["quote"].split(" mass")[0].strip()
        posted.append(entity)
        answer = {"findings": [{"sentence": 1, "entity": entity, "field": "mass",
                                "source_property": "mass", "value": "7", "unit": "kg"}]}
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                              "message": {"content": json.dumps(answer)}}]})

    intercept_clients(monkeypatch, respond)
    backend = OpenAICompatibleBackend("https://reader.example/v1", "synthetic", retry_unsent=True,
                                      sleep_fn=lambda _: None)
    options = dict(backend=backend, calls_per_pass=2)
    first = run_extraction_passes(source, run, output_dir=tmp_path / "first", **options)
    assert methods == ["GET", "GET", "GET", "POST"] and posted == ["Specimen 1"]
    assert first["status"] == "partial" and first["rounds"][-1]["added"] == 1
    result = run_extraction_passes(source, run, output_dir=tmp_path / "next", ledger_path=first["ledger"], **options)
    assert posted == ["Specimen 1", "Specimen 0"] and result["status"] == "complete"
    assert result["attempts_used"] == 2 and result["rounds"][-1]["added"] == 2
    with closing(sqlite3.connect(first["ledger"])) as db:
        assert db.execute("SELECT state,calls FROM attempts ORDER BY id").fetchall() == [
            ("failed", 0), ("complete", 1), ("complete", 1)]


@pytest.mark.parametrize("per_round", [1, 6])
def test_outage_pauses_after_three_new_failures_even_across_rounds(tmp_path, per_round):
    source, run = frozen(tmp_path, windows(6))
    reader = Reader(*(probe_timeout() for _ in range(6)))
    options = dict(passes=7, calls_per_pass=per_round, additional_call_limit=6)
    first = run_extraction_passes(source, run, output_dir=tmp_path / "first", backend=reader, **options)
    assert first["status"] == "partial" and first["transport_paused"]
    assert len(set(reader.jobs)) == len(reader.jobs) == first["attempts_used"] == 3
    assert (tmp_path / "first/final/dataset/main.csv").is_file()
    # Simulate a dev6 ledger. The probe's zero-POST timeout is sufficient
    # without a new marker. Reuse the same three credits in a fresh run.
    restored = Reader()
    final = run_extraction_passes(source, run, output_dir=tmp_path / "restored", backend=restored,
                                  ledger_path=first["ledger"], **options)
    assert final["status"] == "complete"
    assert len(set(restored.jobs)) == len(restored.jobs) == final["attempts_used"] == 6
    assert set(reader.jobs).issubset(restored.jobs)


def test_recovery_skips_unknown_malformed_and_unproven_failures(tmp_path):
    source, run = frozen(tmp_path, windows(7))
    lost = BackendError("private", code="transport_error",
                        http_diagnostics={"request_outcome": "unknown", "phase": "read", "model_post_attempts": 1})
    connect = BackendError("private", code="transport_error", http_diagnostics={
        "request_outcome": "not_sent", "phase": None, "model_post_attempts": 1, "transient_before_send": True})
    reader = Reader(lost, probe_timeout(), "malformed", probe_timeout(transient_before_send=False),
                    probe_timeout(model_post_attempts=1), None, connect)
    options = dict(calls_per_pass=7)
    first = run_extraction_passes(source, run, output_dir=tmp_path / "first", backend=reader, **options)
    assert not first.get("transport_paused") and len(reader.jobs) == 7
    restored = Reader()
    for name in ("disabled", "different", "same"):
        restored.retry_unsent = name != "disabled"
        restored.base_url = "https://other.example/v1" if name == "different" else reader.base_url
        result = run_extraction_passes(source, run, output_dir=tmp_path / name, backend=restored,
                                       ledger_path=first["ledger"], **options)
        assert result["attempts_used"] == 7
        if name != "same":
            assert not restored.jobs
    assert restored.jobs == [reader.jobs[1], reader.jobs[6]]
    assert result["status"] == "partial" and result["rounds"][-1]["pending"] == 4


def test_interrupted_replacement_stays_reserved(tmp_path):
    source, run = frozen(tmp_path, "Alpha mass was 7 kg.")
    first = run_extraction_passes(source, run, output_dir=tmp_path / "first", backend=Reader(probe_timeout()))
    with pytest.raises(KeyboardInterrupt):
        run_extraction_passes(source, run, output_dir=tmp_path / "interrupted",
                              backend=Reader(KeyboardInterrupt()), ledger_path=first["ledger"])
    restored = Reader()
    result = run_extraction_passes(source, run, output_dir=tmp_path / "next", backend=restored,
                                   ledger_path=first["ledger"], calls_per_pass=2)
    assert result["status"] == "partial" and result["attempts_used"] == 1 and not restored.jobs


def test_old_reservations_must_fit_and_cannot_be_reused_twice_in_one_run(tmp_path):
    source, run = frozen(tmp_path, windows(3))
    first = run_extraction_passes(source, run, output_dir=tmp_path / "first", backend=Reader(probe_timeout()),
                                  calls_per_pass=3)
    for limit in (2, 3):
        retry = Reader(probe_timeout())
        result = run_extraction_passes(source, run, output_dir=tmp_path / str(limit), backend=retry,
                                       ledger_path=first["ledger"], passes=5, additional_call_limit=limit)
        assert result["status"] == "partial" and result["attempts_used"] == 3
        assert len(retry.jobs) == (0 if limit == 2 else 1)


@pytest.mark.parametrize("first_answer,changed", [
    (probe_timeout(), True), (None, False), ("malformed", False),
    (BackendError("private", code="timeout", http_diagnostics={"request_outcome": "unknown"}), False),
])
def test_adaptive_packet_changes_only_reuse_a_disappeared_unsent_credit(tmp_path, first_answer, changed):
    text = "Alpha mass was 7 kg. Beta mass was below 12 kg.\n" + windows(2)
    source, run = frozen(tmp_path, text)
    reader = Reader(first_answer, probe_timeout())
    first = run_extraction_passes(source, run, output_dir=tmp_path / "first", backend=reader, calls_per_pass=2)
    assert len(reader.jobs) == 2

    # A newly verified Alpha changes only the first packet. The second must
    # keep its own reservation even if the first packet has no credit.
    data = assemble_from_files(source, run)
    original, _ = statement_packs(data, text, discovery=True, adaptive=True)
    answer = {"findings": [{"field": "mass", "entity": "Alpha", "source_property": "mass",
                            "value": "7", "unit": "kg", "sentence": 1}]}
    review = {"source_sha256": data["source_sha256"], "reviewed_by": "reader",
              "readings": checked_statements(text, original, json.dumps(answer))}
    options = dict(ledger_path=first["ledger"], dataset_options={"reading_review": review}, calls_per_pass=2)
    other = Reader()
    other.base_url = "https://other.example/v1"
    run_extraction_passes(source, run, output_dir=tmp_path / "other", backend=other, **options)
    assert not other.jobs
    resumed = Reader()
    result = run_extraction_passes(source, run, output_dir=tmp_path / "resumed", backend=resumed, **options)
    assert result["attempts_used"] == 2 and resumed.jobs[-1] == reader.jobs[1]
    assert len(resumed.jobs) == 1 + int(changed) and reader.jobs[0] not in resumed.jobs


def test_changing_endpoint_does_not_resend_an_existing_packet_even_with_extra_budget(tmp_path):
    source, run = frozen(tmp_path, "Alpha mass was 7 kg.")
    first = run_extraction_passes(source, run, output_dir=tmp_path / "first", backend=Reader())
    other = Reader()
    other.base_url = "https://other.example/v1"
    run_extraction_passes(source, run, output_dir=tmp_path / "other", backend=other,
                          ledger_path=first["ledger"], calls_per_pass=2)
    assert not other.jobs


def test_retired_credits_survive_a_per_round_dispatch_limit(tmp_path):
    source, run = frozen(tmp_path, windows(2))
    first = run_extraction_passes(source, run, output_dir=tmp_path / "first", calls_per_pass=2,
                                  backend=Reader(probe_timeout(), probe_timeout()))
    # Simulate two retired adaptive packet IDs, preserving their original receipts.
    with closing(sqlite3.connect(first["ledger"])) as db, db:
        db.execute("UPDATE attempts SET job = 'retired-' || id")
    restored = Reader()
    result = run_extraction_passes(source, run, output_dir=tmp_path / "resume", backend=restored,
                                   ledger_path=first["ledger"], passes=3, calls_per_pass=1, additional_call_limit=2)
    assert len(set(restored.jobs)) == result["attempts_used"] == 2
    assert [r["pending"] for r in result["rounds"][1:]] == [1, 0]


@pytest.mark.parametrize("flag", ["transport_paused", "service_blocked"])
def test_upstream_pause_replays_a_saved_finding_but_sends_nothing_new(tmp_path, flag):
    source, run = frozen(tmp_path, "Alpha mass was 7 kg.\n" + windows(4))
    reader = FindingReader()
    first = run_extraction_passes(source, run, output_dir=tmp_path / "first", backend=reader)
    assert first["rounds"][-1]["added"] == 1
    for name, ledger in (("prior", first["ledger"]), ("new", None)):
        paused = run_extraction_passes(source, run, output_dir=tmp_path / name, passes=4, calls_per_pass=4,
                                       backend=reader, ledger_path=ledger, **{flag: True})
        assert paused["review_status"] == "partial" and paused[flag]
        assert paused["attempts_used"] == paused["rounds"][1]["added"] == int(ledger is not None)
        assert len(reader.packets) == 1


@pytest.mark.parametrize("reason", [401, 402, 403, ssl.SSLCertVerificationError, PermissionError])
def test_permanent_service_failure_stops_after_first_window(tmp_path, monkeypatch, reason):
    source, run = frozen(tmp_path, windows(4))
    methods = []

    def respond(incoming):
        methods.append(incoming.method)
        if isinstance(reason, int):
            return httpx.Response(reason, json={"error": {"message": "private"}})
        fail_setup(incoming, reason(1, "private"))

    intercept_clients(monkeypatch, respond)
    backend = OpenAICompatibleBackend("https://reader.example/v1", "synthetic", retry_unsent=True,
                                      tls_mode="auto", sleep_fn=lambda _: None)
    result = run_extraction_passes(source, run, output_dir=tmp_path / "first", backend=backend,
                                   passes=4, calls_per_pass=4)
    assert methods == ["POST"] and result["attempts_used"] == 1
    assert result["service_blocked"] and not result.get("transport_paused")
    assert result["review_status"] == "partial" and result["rounds"][-1]["pending"] == 4
    report = json.loads((tmp_path / "first/pass-002/round.json").read_bytes())["report"]
    assert report["service_blocked"] and report["failures"][0]["service_blocked"]
    assert "private" not in json.dumps(report)
