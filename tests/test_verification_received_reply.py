"""Simulate a process ending between receiving a paid reply and applying it."""

import json

import pytest

from niceextract import RunTrace
from niceextract.errors import ConfigurationError
from test_verification_format_recovery import Answers
from test_verification_loop import run


class StopAfterReceipt(RunTrace):
    def write_json(self, relative, payload, **kwargs):
        super().write_json(relative, payload, **kwargs)
        if relative == "analysis/checkpoint.json" and any(
            "received_response_hash" in step
            for job in payload["state"]["jobs"] for step in job["steps"]
        ):
            raise SystemExit("simulated power loss after saving the reply")


def interrupted(path, answer):
    first = Answers(answer)
    with pytest.raises(SystemExit, match="power loss"):
        run(backend=first, trace=StopAfterReceipt(path), max_calls=1, format_retries=1)
    assert len(first.requests) == 1
    return path / "analysis/checkpoint.json"


def test_received_decision_is_delivered_after_restart_with_zero_calls_left(tmp_path):
    checkpoint = interrupted(tmp_path / "first", "good")
    resumed = Answers()
    result = run(backend=resumed, trace=RunTrace(tmp_path / "second"),
                 resume_from=checkpoint, max_calls=1, format_retries=1)
    assert resumed.requests == []
    assert result["budget"]["reserved"] == 1
    assert result["status"] == "complete"
    assert result["observations"][0]["binding_status"] == "supported"
    replay = run(backend=resumed, trace=RunTrace(tmp_path / "third"),
                 resume_from=tmp_path / "second/analysis/checkpoint.json", max_calls=1)
    assert resumed.requests == [] and replay["observations"] == result["observations"]


def test_corrupt_received_decision_stops_before_pending_requests(tmp_path):
    checkpoint = interrupted(tmp_path / "first", "good")
    body = checkpoint.parent / "responses/verify-0001.step-01.txt"
    body.write_text(json.dumps({}), encoding="utf-8")
    resumed = Answers()
    with pytest.raises(ConfigurationError, match="damaged|incompatible"):
        run(backend=resumed, trace=RunTrace(tmp_path / "second"), resume_from=checkpoint, max_calls=2)
    assert resumed.requests == []


def test_saved_redacted_question_can_be_replayed_without_the_original_secret(tmp_path):
    class PrivateQuestion(Answers):
        def generate(self, request):
            response = super().generate(request)
            payload = json.loads(response.text)
            payload["question"] = "private-recovery-marker"
            return response.model_copy(update={"text": json.dumps(payload)})

    trace = StopAfterReceipt(tmp_path / "first", secrets=["private-recovery-marker"])
    with pytest.raises(SystemExit):
        run(backend=PrivateQuestion("good"), trace=trace, max_calls=1)
    saved = tmp_path / "first/analysis/responses/verify-0001.step-01.txt"
    assert json.loads(saved.read_bytes())["question"] == "[REDACTED]"
    resumed = Answers()
    result = run(backend=resumed, trace=RunTrace(tmp_path / "second"), max_calls=1,
                 resume_from=tmp_path / "first/analysis/checkpoint.json")
    assert resumed.requests == [] and result["observations"][0]["binding_status"] == "supported"


def test_received_bad_reply_can_spend_only_the_remaining_correction(tmp_path):
    checkpoint = interrupted(tmp_path / "first", "bad")
    resumed = Answers("good")
    result = run(backend=resumed, trace=RunTrace(tmp_path / "second"),
                 resume_from=checkpoint, max_calls=2, format_retries=1)
    assert [req.artifact_id for req in resumed.requests] == ["verify-0001.step-02"]
    assert result["status"] == "complete"
    assert result["budget"]["reserved"] == 2 and result["format_retries_reserved"] == 1
