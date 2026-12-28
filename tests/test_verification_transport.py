"""A lost POST and a failed probe have different recovery rights."""

import json
import ssl

import pytest

from niceextract import RunTrace
from niceextract.analysis_export import save_analysis
from niceextract.errors import BackendError, ConfigurationError
from niceextract.execution import digest
from niceextract.verification import build_verification
from test_transport_policy import intercept_clients
from test_unsent_recovery import adapter, fail_setup
from test_verification_format_recovery import Answers, files, run
from test_verification_loop import SHORT, frozen_extraction


def http_run(directory, tls, count):
    trace = RunTrace(directory)
    return build_verification(SHORT, frozen_extraction(SHORT, count), table_subject="individual specimens",
        backend=adapter(tls_mode=tls, trace=trace), backend_identity="synthetic-recovery-v1", trace=trace,
        max_calls=2 if count > 1 else 1)


class Outages(Answers):
    retry_unsent = True

    def __init__(self, *modes):
        super().__init__(*modes)
        self.pauses = []
        self._pause = self.pauses.append

    def generate(self, request):
        mode = next(self.modes)
        if mode != "probe":
            modes = self.modes
            self.modes = iter([mode])
            try:
                return super().generate(request)
            finally:
                self.modes = modes
        self.requests.append(request)
        raise BackendError("Failed before POST", attempts=0, code="timeout", http_diagnostics={
            "request_outcome": "not_sent", "diagnostic_status": "transport_failure", "phase": "preflight",
            "transient_before_send": True, "model_post_attempts": 0})


def test_lost_reply_then_failed_probe_leaves_unrelated_evidence_intact(tmp_path):
    backend = Outages("transport", "probe", "good", "probe", "probe", "good")
    data = run(tmp_path / "initial", backend, count=36, max_calls=6, max_steps=1)
    assert backend.pauses == [2, 3, 2, 3]
    assert not data.get("transport_paused")
    assert [job["status"] for job in data["jobs"]] == ["failed", "failed", "completed",
                                                        "failed", "failed", "completed"]
    assert sum(o["binding_status"] == "supported" for o in data["observations"]) == 12
    assert data["jobs"][0]["steps"][0]["request_outcome"] == "unknown"
    assert data["jobs"][1]["steps"][0]["request_outcome"] == "not_sent"
    save_analysis(data, tmp_path / "view")
    report = (tmp_path / "view/analysis.md").read_text(encoding="utf-8")
    assert "发送结果未知" in report and "确认模型请求未发出" in report and "--retry-unsent" in report
    old = tmp_path / "initial/analysis/checkpoint.json"
    options = dict(count=36, max_calls=6, max_steps=1, resume_from=old)
    untouched = files(tmp_path / "initial")
    later = Outages("good", "good", "good")
    expected = ["verify-0002", "verify-0004", "verify-0005"]
    check = run(tmp_path / "preview", later, check_only=True, **options)
    assert check["unsent_jobs"] == expected and check["retryable_jobs"] == []
    assert not run(tmp_path / "off", Answers(), check_only=True, **options)["unsent_jobs"]
    assert not run(tmp_path / "read", later, replay_only=True, **options).get("unsent_jobs")
    assert not later.requests and not (tmp_path / ".niceextract-recovery").exists()
    done = run(tmp_path / "new", later, **options)
    assert [r.chunk_id for r in later.requests] == expected
    assert files(tmp_path / "initial") == untouched
    assert done["jobs"][0] == data["jobs"][0] and done["status"] == "failed"
    assert done["budget"]["reserved"] == 6 and done["format_retries_reserved"] == 0
    assert sum(o["binding_status"] == "supported" for o in done["observations"]) == 30
    with pytest.raises(ConfigurationError, match="already reserved"):
        run(tmp_path / "duplicate", Outages(), **options)
    options.update(resume_from=tmp_path / "new/analysis/checkpoint.json")
    replay = run(tmp_path / "again", Outages(), **options)
    assert replay["jobs"] == done["jobs"] and replay["observations"] == done["observations"]


def test_sustained_outage_pauses_then_resumes_without_resending_lost_post(tmp_path):
    first = Outages("transport", "probe", "probe")
    result = run(tmp_path / "old", first, count=60, max_calls=10)
    assert result["transport_paused"] and result["budget"]["reserved"] == 3
    assert sum(j["status"] == "pending" for j in result["jobs"]) == 7
    assert not result["retryable_jobs"]
    second = Outages(*(["good"] * 9))
    resumed = run(tmp_path / "resumed", second, count=60, max_calls=10,
                  resume_from=tmp_path / "old/analysis/checkpoint.json")
    assert [r.chunk_id for r in second.requests] == [f"verify-{i:04}" for i in range(2, 11)]
    assert not resumed.get("transport_paused") and resumed["budget"]["reserved"] == 10


@pytest.mark.parametrize("first", ["search", "bad"])
def test_unsent_after_lookup_or_format_failure_reuses_only_its_own_slot(tmp_path, first):
    opts = dict(max_calls=2, max_steps=2, format_retries=1)
    previous = Outages(first, "probe")
    old = run(tmp_path / "old", previous, **opts)
    assert old["budget"]["reserved"] == 2
    new = Outages("good")
    result = run(tmp_path / "next", new, resume_from=tmp_path / "old/analysis/checkpoint.json", **opts)
    assert result["status"] == "complete" and result["budget"]["reserved"] == 2
    assert new.requests == previous.requests[1:]
    assert result["format_retries_reserved"] == (1 if first == "bad" else 0)
    again = run(tmp_path / "again", Outages(), resume_from=tmp_path / "next/analysis/checkpoint.json", **opts)
    assert again["jobs"] == result["jobs"]


@pytest.mark.parametrize("cause", [ssl.SSLCertVerificationError, PermissionError, ConnectionResetError])
@pytest.mark.parametrize("tls", ["tls12_fallback", "auto"])
def test_http_adapter_records_final_setup_error_and_stops_on_permanent_fault(tmp_path, monkeypatch, cause, tls):
    methods = []

    def handler(req):
        methods.append(req.method)
        fail_setup(req, cause(1, "private"))

    intercept_clients(monkeypatch, handler)
    initial = tmp_path / "old"
    result = http_run(initial, tls, 7)
    temporary = cause is ConnectionResetError
    assert len(methods) == (4 if temporary else 1)
    first = result["jobs"][0]["steps"][0]
    assert first["request_outcome"] == "not_sent" and not first["outcome_unknown"]
    assert ("unsent_receipt" in first) == temporary
    assert bool(result.get("service_blocked")) == (not temporary)
    assert result["jobs"][1]["status"] == ("failed" if temporary else "pending")
    assert "private" not in json.dumps(result)


@pytest.mark.parametrize("change", ["none", "missing", "path", "attempted", "reply", "certificate", "contradiction"])
def test_legacy_unknown_only_recovers_from_matching_preflight(tmp_path, monkeypatch, change):
    initial = tmp_path / "old"
    intercept_clients(monkeypatch, lambda req: fail_setup(req, ConnectionResetError()))
    http_run(initial, "tls12_fallback", 1)
    checkpoint = initial / "analysis/checkpoint.json"
    envelope = json.loads(checkpoint.read_bytes())
    step = envelope["state"]["jobs"][0]["steps"][0]
    receipt = initial / step["http_details"]
    details = json.loads(receipt.read_bytes())
    details.pop("transient_before_send")
    step.pop("unsent_receipt")
    step.update(outcome_unknown=True, request_outcome="unknown")
    if change == "path":
        step["http_details"] = "http/../" + step["http_details"]
    if change == "certificate":
        details["causes"].append({"type": "SSLCertVerificationError"})
    if change == "attempted":
        step["http_attempts"] = 1
    if change == "contradiction":
        details["model_post_attempts"] = 1
    if change == "reply":
        (initial / "responses").mkdir(exist_ok=True)
        (initial / "responses/verify-0001.step-01.txt").write_text("received", encoding="utf-8")
    if change == "missing":
        step["http_details"] = step["http_details"].replace("probe-2", "probe-9")
    receipt.write_text(json.dumps(details), encoding="utf-8")
    envelope["sha256"] = digest(envelope["state"])
    checkpoint.write_text(json.dumps(envelope), encoding="utf-8")
    backend = Outages("good")
    checked = run(tmp_path / "check", backend, resume_from=checkpoint, check_only=True, max_calls=1)
    assert checked["unsent_jobs"] == (["verify-0001"] if change == "none" else [])
    recovered = run(tmp_path / "next", backend, resume_from=checkpoint, max_calls=1)
    assert (recovered["status"] == "complete") == (change == "none")
    assert len(backend.requests) == int(change == "none")


@pytest.mark.parametrize("conflict", ["response", "diagnostic"])
def test_conflicting_unsent_evidence_stays_held_on_next_resume(tmp_path, monkeypatch, conflict):
    intercept_clients(monkeypatch, lambda req: fail_setup(req, ConnectionResetError()))
    data = http_run(tmp_path / "old", "tls12_fallback", 1)
    if conflict == "response":
        replies = tmp_path / "old/responses"
        replies.mkdir(exist_ok=True)
        (replies / "verify-0001.step-01.txt").write_text("unexpected", encoding="utf-8")
    else:
        target = tmp_path / "old" / data["jobs"][0]["steps"][0]["http_details"]
        detail = json.loads(target.read_bytes())
        detail["request_outcome"] = "unknown"
        target.write_text(json.dumps(detail), encoding="utf-8")
    for before, after in [("old", "next"), ("next", "last")]:
        data = run(tmp_path / after, Outages(), max_calls=1,
                   resume_from=tmp_path / before / "analysis/checkpoint.json")
        step = data["jobs"][0]["steps"][0]
        assert step["request_outcome"] == "unknown" and "unsent_receipt" not in step


def test_power_loss_after_claim_does_not_lock_unrelated_work(tmp_path, monkeypatch):
    from niceextract import verification
    claim = verification.reserve_marker

    def power_loss(*args):
        claim(*args)
        raise SystemExit("power loss")

    run(tmp_path / "old", Outages("probe", "probe", "probe"), count=24, max_calls=4)
    with monkeypatch.context() as patch:
        patch.setattr(verification, "reserve_marker", power_loss)
        with pytest.raises(SystemExit, match="power loss"):
            run(tmp_path / "crash", Outages(), count=24, max_calls=4,
                resume_from=tmp_path / "old/analysis/checkpoint.json")
    backend = Outages("good", "good", "good")
    resumed = run(tmp_path / "new", backend, count=24, max_calls=4,
                  resume_from=tmp_path / "crash/analysis/checkpoint.json")
    assert [req.chunk_id for req in backend.requests] == ["verify-0002", "verify-0003", "verify-0004"]
    assert resumed["jobs"][0]["steps"][0]["outcome_unknown"] is True
    assert resumed["budget"]["reserved"] == 4


def test_reserved_unsent_after_search_can_resume_with_no_free_slots(tmp_path):
    run(tmp_path / "old", Outages("probe", "probe"), count=12, max_calls=2)
    backend = Outages("search", "good")
    recovered = run(tmp_path / "next", backend, count=12, max_calls=2,
                    resume_from=tmp_path / "old/analysis/checkpoint.json")
    assert [j["status"] for j in recovered["jobs"]] == ["active", "completed"]
    assert recovered["budget"]["reserved"] == 2


def test_interrupt_guidance_uses_only_the_latest_analysis(tmp_path, capsys):
    from niceextract.cli import _parser, _show_resume
    trace = RunTrace(tmp_path / "new")
    trace.write_json("execution/checkpoint.json", {})
    old = tmp_path / "old/diagnostics"
    (old / "execution").mkdir(parents=True)
    (old / "execution/checkpoint.json").write_text("{}")
    args = _parser().parse_args(["extract", "--input", "sample.md", "--task", "task.json",
        "--table-subject", "sample", "--resume", str(old), "--retry-unsent", "--retry-analysis-job",
        "verify-0002", "--analysis-resume", str(old / "analysis/checkpoint.json")])
    _show_resume(args, trace)
    first = capsys.readouterr().err
    assert "no verification checkpoint" in first and "--resume" not in first
    trace.write_json("analysis/checkpoint.json", {})
    _show_resume(args, trace)
    latest = capsys.readouterr().err
    assert "--resume" in latest and "--retry-unsent" in latest
    assert "--retry-analysis-job" not in latest and "--analysis-resume" not in latest
