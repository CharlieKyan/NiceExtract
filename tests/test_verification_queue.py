"""A failed group cannot consume another group's evidence, allowance or recovery step."""
import json
from copy import deepcopy

import pytest

from niceextract import RunTrace, verification
from niceextract.analysis_export import save_analysis
from niceextract.errors import BackendError, ConfigurationError, InvalidResponseError
from niceextract.execution import digest
from test_verification_format_recovery import Answers, run
import test_verification_format_recovery as fixtures


def force_split(monkeypatch):
    # Fault injection: an envelope fits three complete targets but not a six-target repair.
    # Individual requests still pass through the real compactor and binding validator.
    compact = verification.compact_request

    def limited(original, targets, *args, **kwargs):
        if len(targets) > 3:
            raise ValueError("Synthetic complete-target recovery envelope limit.")
        return compact(original, targets, *args, **kwargs)

    def oversized(*args):
        raise ValueError("Synthetic oversize full regeneration.")

    monkeypatch.setattr(verification, "_retry_request", oversized)
    monkeypatch.setattr(verification, "compact_request", limited)


def test_real_serialized_byte_limit_preserves_contract_and_only_target_evidence(tmp_path):
    backend = Answers("bad")
    run_data = run(tmp_path / "saved", backend, count=6, max_calls=1)
    original, = backend.requests
    targets = run_data["observations"]
    original_payload = json.loads(original.messages[-1]["content"])
    feedback = {"phase": "json_syntax", "code": "invalid_analysis_json", "errors": []}

    def repair(group, limit):
        return verification.compact_request(original, group, 1, 1, feedback, limit, child_id="verify-0002")

    limit = max(repair(half, 10**6)[2] for half in (targets[:3], targets[3:]))
    with pytest.raises(ValueError, match="byte budget"):
        repair(targets, limit)
    groups = verification.split_targets(targets, lambda part: repair(part, limit))
    assert groups == [targets[:3], targets[3:]]
    original_texts = {p["text"] for p in original_payload["initial_context"]["passages"]}
    for group in groups:
        request, shown, size = repair(group, limit)
        data = json.loads(request.messages[-1]["content"])
        ids = {o["observation_id"] for o in group}
        assert size <= limit
        assert data["observations"] == [o for o in original_payload["observations"] if o["observation_id"] in ids]
        assert data["response_contract"] == original_payload["response_contract"]
        assert request.output_schema == original.output_schema
        assert shown and all(p["text"] in original_texts for p in shown)
        assert all(set(ref["observation_ids"]) <= ids for p in shown for ref in p.get("source_citations", []))


def test_two_targeted_recovery_groups_share_parent_limits_and_replay(tmp_path, monkeypatch):
    force_split(monkeypatch)
    first = Answers("bad", "good", "good")
    partial = run(tmp_path / "first", first, count=7, max_calls=3, max_steps=3, format_retries=1)
    parent, ordinary, first_child, last_child = partial["jobs"]
    assert [j["status"] for j in partial["jobs"]] == ["split", "completed", "completed", "pending"]
    assert first_child["observation_ids"] + last_child["observation_ids"] == parent["observation_ids"]
    assert len(first_child["observation_ids"]) == len(last_child["observation_ids"]) == 3
    assert partial["format_retries_reserved"] == 1
    assert [r.chunk_id for r in first.requests] == [parent["job_id"], ordinary["job_id"], first_child["job_id"]]
    request = json.loads(first.requests[-1].messages[-1]["content"])
    assert request["target_scope"]["observation_ids"] == first_child["observation_ids"]
    assert request["extraction_hints"] == [] and request["initial_context"]["passages"]
    second = Answers("good")
    complete = run(tmp_path / "second", second, count=7, max_calls=4, max_steps=3,
                   resume_from=tmp_path / "first/analysis/checkpoint.json", format_retries=1)
    assert [r.chunk_id for r in second.requests] == [last_child["job_id"]]
    assert complete["status"] == "complete" and complete["budget"]["reserved"] == 4
    assert complete["format_retries_reserved"] == 2
    assert all(o["binding_status"] == "supported" for o in complete["observations"])
    save_analysis(complete, tmp_path / "export")
    assert (tmp_path / "export/analysis.json").is_file()
    replay = run(tmp_path / "last", Answers(), count=7, max_calls=4, max_steps=3,
                 resume_from=tmp_path / "second/analysis/checkpoint.json")
    assert replay["observations"] == complete["observations"] and replay["jobs"] == complete["jobs"]
    # Breaking the immutable target partition is detected even on a zero-send check.
    checkpoint = tmp_path / "second/analysis/checkpoint.json"
    state = json.loads(checkpoint.read_text(encoding="utf-8"))
    state["state"]["jobs"][-1]["observation_ids"][0] = first_child["observation_ids"][0]
    state["sha256"] = digest(state["state"])
    checkpoint.write_text(json.dumps(state), encoding="utf-8")
    with pytest.raises(ConfigurationError):
        run(tmp_path / "tamper", Answers(), count=7, max_calls=4, max_steps=3, resume_from=checkpoint)


def test_unknown_http_outcome_never_resends_its_group_but_another_can_finish(tmp_path):
    backend = Answers("transport", "good")
    partial = run(tmp_path / "first", backend, count=7, format_retries=1, max_calls=2)
    assert [j["status"] for j in partial["jobs"]] == ["failed", "completed"]
    assert len(backend.requests) == partial["budget"]["reserved"] == 2
    assert partial["jobs"][0]["steps"][0]["outcome_unknown"] is True
    later = Answers()
    replay = run(tmp_path / "again", later, count=7, format_retries=1, max_calls=4,
                 resume_from=tmp_path / "first/analysis/checkpoint.json")
    assert not later.requests and replay["retryable_jobs"] == []


def test_export_of_split_group_checks_review_material_and_target_partition(tmp_path, monkeypatch):
    force_split(monkeypatch)
    result = run(tmp_path / "trace", Answers("bad", "wrong_enum", "good"),
                 count=6, max_calls=3, max_steps=3, format_retries=1)
    assert result["status"] == "partial" and result["review_only"]
    save_analysis(result, tmp_path / "export")
    changed = deepcopy(result)
    changed["jobs"][2]["observation_ids"].pop()
    with pytest.raises(ValueError, match="partition"):
        save_analysis(changed, tmp_path / "invalid")


@pytest.mark.parametrize("boundary", ["receipt", "applied_before_limit"])
@pytest.mark.parametrize("lookup", ["search", "read"])
def test_interrupted_child_lookup_stops_after_its_single_reservation(tmp_path, monkeypatch, boundary, lookup):
    force_split(monkeypatch)

    class PowerCut(RunTrace):
        def write_json(self, relative, payload, **kwargs):
            if relative == "analysis/checkpoint.json":
                for job in payload["state"]["jobs"]:
                    if job.get("format_parent") and job["steps"]:
                        step = job["steps"][0]
                        at_receipt = boundary == "receipt" and "received_response_hash" in step
                        at_lookup = boundary == "applied_before_limit" and step.get("action") == lookup
                        if at_receipt or at_lookup:
                            interrupted = deepcopy(payload)
                            if at_lookup:
                                # An older checkpoint saved the applied action in the active state.
                                child = next(j for j in interrupted["state"]["jobs"] if j["job_id"] == job["job_id"])
                                child["status"] = "active"
                                child.pop("reason", None)
                                interrupted["sha256"] = digest(interrupted["state"])
                            super().write_json(relative, interrupted, **kwargs)
                            raise SystemExit("power loss during child lookup")
            super().write_json(relative, payload, **kwargs)

    class Lookups(Answers):
        def generate(self, request):
            response = super().generate(request)
            if lookup == "read" and request.chunk_id == "verify-0002":
                answer = json.loads(response.text)
                context = json.loads(request.messages[-1]["content"])["initial_context"]["passages"]
                answer.update(action="read", query=None, passage_ids=[context[0]["passage_id"]])
                return response.model_copy(update={"text": json.dumps(answer)})
            return response

    first = Lookups("bad", "search")
    with monkeypatch.context() as patch:
        patch.setattr(fixtures, "RunTrace", PowerCut)
        with pytest.raises(SystemExit, match="power loss"):
            run(tmp_path / "old", first, count=6, max_calls=4, max_steps=4, format_retries=1)
    assert len(first.requests) == 2
    resumed = Answers("good")
    restore = run(tmp_path / "new", resumed, count=6, max_calls=4, max_steps=4, format_retries=1,
                  resume_from=tmp_path / "old/analysis/checkpoint.json")
    assert [r.chunk_id for r in resumed.requests] == ["verify-0003"]
    assert [j["status"] for j in restore["jobs"]] == ["split", "limited", "completed"]
    by_id = {o["observation_id"]: o["binding_status"] for o in restore["observations"]}
    assert all(by_id[key] == "unknown" for key in restore["jobs"][1]["observation_ids"])
    assert all(by_id[key] == "supported" for key in restore["jobs"][2]["observation_ids"])
    assert restore["budget"]["reserved"] == 3 and restore["jobs"][1]["steps"][0]["action"] == lookup
    replay = Answers()
    again = run(tmp_path / "check", replay, count=6, max_calls=4, max_steps=4,
                resume_from=tmp_path / "new/analysis/checkpoint.json")
    assert not replay.requests and again["jobs"] == restore["jobs"]


@pytest.mark.parametrize(("fault", "continue_others"), [
    (InvalidResponseError("Cut off", code="truncated_response", status_code=200,
                          response_metadata={"finish_reason": "length", "usage": {"total_tokens": 14}}), True),
    (BackendError("No result", code="timeout", attempts=1), True),
    (BackendError("No route", code="transport_error", retryable=True,
                  http_diagnostics={"request_outcome": "not_sent"}), False),
    (BackendError("Invalid credential", status_code=401, code="authentication_error"), False),
    (BackendError("Temporarily blocked", status_code=429, code="rate_limited"), False),
])
def test_distinguishes_individual_reply_failure_from_service_failure(tmp_path, fault, continue_others):
    class Backend(Answers):
        def generate(self, request):
            if not self.requests:
                self.requests.append(request)
                raise fault
            return super().generate(request)

    backend = Backend("good")
    result = run(tmp_path, backend, count=7, max_calls=3, format_retries=1)
    first, second = result["jobs"]
    assert first["status"] == "failed" and first["attempts"] == 1
    assert second["status"] == ("completed" if continue_others else "pending")
    assert len(backend.requests) == result["budget"]["reserved"] == 1 + continue_others
    assert not result["retryable_jobs"]
