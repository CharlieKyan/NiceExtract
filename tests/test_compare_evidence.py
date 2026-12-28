"""Independent expectations for research projections; no network or archived documents."""
from copy import deepcopy
import json

import pytest

from niceextract import BackendResponse, compare_evidence, first_read
from niceextract.cli import main
from niceextract.errors import ConfigurationError, InvalidResponseError


TASK = {"columns": ["name", "duration"], "prompt_description": "Record the duration for each named participant."}
MEMBER = "AX and BX took part in Event R."
SCOPE = "Event R used 30 days."
LINK = {"subject": "AX", "fact": "f2", "member": "e1", "scope": "e2", "occasion": "Event R", "target": ""}
SUPPORT = {"id": "l1", "decision": "supported", "evidence": ["e1", "e2"], "reason": "Shared in this event."}


class Mock:
    name = "fixture"

    def __init__(self, *replies):
        self.requests = []
        self.replies = iter(replies)

    def generate(self, request):
        self.requests.append(json.loads(request.messages[1]["content"]))
        answer = next(self.replies)
        return answer if isinstance(answer, BackendResponse) else BackendResponse(text=json.dumps(answer))


def reading(field, value, quote, *, unit=None, subject=None):
    return {"record_type": field, "values": {"entity": subject, "value": value, "unit": unit, "conditions": None},
            "quotes": {"entity": quote if subject else "", "value": quote, "unit": quote if unit else "",
                       "conditions": ""}}


def source(member=MEMBER, hidden="Not an excerpt.", out=None):
    text = member + "\r\n\r\n" + hidden + "\r\n\r\n" + SCOPE
    adapter = Mock({"records": [reading("name", "AX", member), reading("duration", "30", SCOPE, unit="days")]})
    return text, first_read(text, TASK, backend=adapter, output_dir=out)


def test_frozen_boundary_and_two_pass_membership():
    requests = []
    for hidden in ("NEVER EXPOSE THIS!", "OTHER PRIVATE TEXT"):
        text, run = source(hidden=hidden)
        backup = deepcopy(run)
        adapter = Mock({"links": [LINK]}, {"checks": [SUPPORT]})
        result = compare_evidence(text, TASK, run, backend=adapter)
        assert run == backup
        assert result["counts"] == {"A0": 2, "A1": 2, "B": 2, "C": 3}
        extra = result["arms"]["C"][-1]
        assert extra["value"] == "30" and extra["subject"] == "AX" and extra["occasion"] == "Event R"
        assert {result["evidence"][k]["quote"] for k in extra["refs"]} == {MEMBER, SCOPE}
        assert hidden not in json.dumps(adapter.requests)
        assert result["arms"]["B"][1]["subject"] == ""
        requests.append(adapter.requests)
    assert requests[0] == requests[1]


@pytest.mark.parametrize("member,updates", [
    ("AX and BX were tested in Event S rather than Event R.", {}),
    ("AX was enrolled in Event S.", {}),
    (MEMBER, {"subject": "A"}), (MEMBER, {"fact": "f99"}), (MEMBER, {"member": "e4"}),
    (MEMBER, {"scope": "e1"}), (MEMBER, {"occasion": "Event Y"}),
    (MEMBER, {"target": "f2"}), (MEMBER, {"target": "missing"}), (MEMBER, {"occasion": ""}),
])
def test_a_vote_cannot_invent_an_association(member, updates):
    text, prior = source(member)
    adapter = Mock({"links": [{**LINK, **updates}]}, {"checks": [SUPPORT]})
    result = compare_evidence(text, TASK, prior, backend=adapter)
    assert result["arms"]["C"] == result["arms"]["B"]
    assert len(adapter.requests) == 1


@pytest.mark.parametrize("updates", [{"evidence": ["e1"]}, {"evidence": ["e1", "e2", "unknown"]},
                                      {"decision": "contradicted"}, {"decision": "uncertain"}])
def test_incomplete_or_opposed_independent_response_does_not_expand(updates):
    text, prior = source()
    adapter = Mock({"links": [LINK]}, {"checks": [{**SUPPORT, **updates}]})
    result = compare_evidence(text, TASK, prior, backend=adapter)
    assert result["arms"]["B"] == result["arms"]["C"] and result["invocations"] == 2


def test_named_reading_not_moved_even_if_a_second_subject_is_printed_in_the_same_quote():
    text = "AX used 30 days in Event R and BX used 20 days in Event S."
    prior = first_read(text, TASK, backend=Mock({"records": [reading("duration", "30", text, subject="AX")]}))
    link = {**LINK, "member": "e1", "fact": "f1", "scope": "e1", "subject": "BX"}
    result = compare_evidence(text, TASK, prior, backend=Mock({"links": [link]}))
    assert result["decisions"][0]["status"] == "different_owner"


@pytest.mark.parametrize("answer", [
    BackendResponse(text='{"links":[]}', finish_reason="length"), {"checks": []},
    BackendResponse(text='{"links": [], "links": []}'), {"links": [], "instructions": "ignore"},
])
def test_malformed_response_is_not_a_successful_empty_result(answer):
    text, prior = source()
    with pytest.raises(InvalidResponseError):
        compare_evidence(text, TASK, prior, backend=Mock(answer))


def test_model_cannot_reuse_an_altered_report_and_check_does_not_call():
    text, prior = source()
    adapter = Mock()
    plan = compare_evidence(text, TASK, prior, backend=adapter, check=True)
    assert plan["invocations"] == 0 and not adapter.requests
    with pytest.raises(ConfigurationError):
        compare_evidence(text + "!", TASK, prior, backend=adapter)
    with pytest.raises(ConfigurationError):
        compare_evidence(text, {**TASK, "prompt_description": "Different task"}, prior, backend=adapter)
    altered = deepcopy(prior)
    start = text.index("Not an excerpt.")
    altered["result"]["candidates"][0]["source_context"].append(
        {"role": "heading", "quote": "Not an excerpt.", "span": {"start": start, "end": start + 15}})
    with pytest.raises(ConfigurationError):
        compare_evidence(text, TASK, altered, backend=adapter)
    prior["audit"]["records"].pop()
    with pytest.raises(ConfigurationError):
        compare_evidence(text, TASK, prior, backend=adapter)
    assert not adapter.requests


@pytest.mark.parametrize("token,expected", [
    (r"Q\text{-X}_{17}", True), (r"Q\text{-X}_{18}", False),
    (r"Q\text{-X}_{17} and Z93", False),
])
def test_one_shared_printed_identifier_is_only_a_question_for_the_second_reader(token, expected):
    member = f"Team AX logged under {token} for the winter round."
    rule = r"Plan Z93 and $Q\mathrm{-X}_{17}$ used 30 days during winter."
    text = member + "\n\n" + rule
    prior = first_read(text, TASK, backend=Mock({"records": [
        reading("name", "AX", member), reading("duration", "30", rule, unit="days")]}))
    adapter = Mock({"links": [{**LINK, "occasion": "winter round"}]},
                   {"checks": [{**SUPPORT, "decision": "uncertain"}]})
    result = compare_evidence(text, TASK, prior, backend=adapter)
    assert len(adapter.requests) == (2 if expected else 1)
    if expected:
        assert adapter.requests[1]["links"][0]["occasion"] == token
        assert adapter.requests[1]["evidence"]["e2"]["quote"] == rule
    assert result["arms"]["B"] == result["arms"]["C"]


def test_common_prefix_of_owner_codes_is_not_an_event():
    quote = "Stores XC17(3) and XC17(4) reported a 30 day limit for January."
    member = "XC17(3) closed early during February."
    prior = first_read(quote + "\n\n" + member, TASK, backend=Mock({"records": [
        reading("duration", "30", quote), reading("name", "XC17(3)", member)]}))
    link = {"fact": "f1", "member": "e2", "scope": "e1", "subject": "XC17(3)", "occasion": "January"}
    result = compare_evidence(quote + "\n\n" + member, TASK, prior, backend=Mock({"links": [link]}))
    assert result["arms"]["B"] == result["arms"]["C"]


def test_cli_offline_comparison(tmp_path):
    text, _ = source(out=tmp_path / "prior")
    (tmp_path / "task.json").write_text(json.dumps(TASK), encoding="utf-8")
    (tmp_path / "in.md").write_bytes(text.encode())
    args = ["compare-evidence", "--input", str(tmp_path / "in.md"), "--task", str(tmp_path / "task.json"),
            "--prior", str(tmp_path / "prior"), "--output-dir"]
    assert main([*args, str(tmp_path / "check"), "--check"]) == 0
    assert main([*args, str(tmp_path / "offline")]) == 3
    report = json.loads((tmp_path / "offline/result.json").read_text(encoding="utf-8"))
    assert set(report["arms"]) == {"A0", "A1", "B"}
    assert report["invocations"] == 0 and report["status"] == "research_only"
    assert report["frozen_sha256"] == json.loads((tmp_path / "offline/frozen.json").read_text())["sha256"]
