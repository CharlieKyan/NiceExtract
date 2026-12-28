"""Independent checks on task identity, sentence indexes and conservative resolution."""
from copy import deepcopy
import json

import pytest

from niceextract import BackendResponse, first_read, review_descriptions
from niceextract.cli import main
from niceextract.errors import ConfigurationError


TASK = {"columns": ["device", "signal", "cost"], "prompt_description": "Collect device signal and cost.",
        "field_types": {"cost": {"kind": "numeric"}}}
TEXT = "At noon, Blue signal was stable."
FACT = {"field": "signal", "property": "signal", "subject": "Blue", "value": "stable",
        "conditions": "At noon", "quotes": [TEXT], "direction": "", "comparison": False, "comparators": []}
ID = "discover-0001.1"
VOTE = {"id": ID, "decision": "supported", "field": "signal", "property": "signal",
        "quotes": [TEXT], "reason": "Describes signal."}
ANSWER = {k: v for k, v in VOTE.items() if k != "quotes"} | {"passages": [1]}


class Reader:
    name = "mock"

    def __init__(self, *replies):
        self.sent = []
        self.replies = iter(replies)

    def generate(self, request):
        self.sent.append(json.loads(request.messages[1]["content"]))
        reply = next(self.replies)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, BackendResponse):
            return reply
        return BackendResponse(text=json.dumps(reply), finish_reason="stop")


def saved(fact=FACT, vote=VOTE, text=TEXT):
    return review_descriptions(text, TASK, backend=Reader({"facts": [fact]}, {"reviews": [vote]}))


def resolve(report, *answers, text=TEXT):
    return review_descriptions(text, TASK, resolve_from=report, backend=Reader({"answers": list(answers)}))


def test_verified_and_clean_unassigned_do_not_load_model_or_create_work():
    for report in (saved(), saved(dict(FACT, field=None), dict(VOTE, field=None))):
        before = deepcopy(report)
        new = review_descriptions(TEXT, TASK, resolve_from=report)
        assert new["attempts"] == new["reading_groups"] == 0
        assert new["plan"]["not_resent"] == 1 and new["counts"] == report["counts"]
        assert report == before


def test_saved_claim_with_a_failed_reply_can_be_checked_in_its_original_occurrence(tmp_path):
    text = "Notes.\r\n" + TEXT
    report = review_descriptions(text, TASK, backend=Reader({"facts": [FACT]}, RuntimeError("secret")))
    reader = Reader({"answers": [dict(ANSWER, passages=[2])]})
    new = review_descriptions(text, TASK, resolve_from=report, backend=reader, output_dir=tmp_path)
    row, = new["claims"]
    assert row["status"] == "verified" and row["previous_error"] == "adapter_error"
    assert row["resolution"]["quotes"] == ["\r\n" + TEXT]
    payload, = reader.sent
    assert "".join(payload["source"].values()) == text
    assert payload["candidates"][0]["hints"] == [2]
    assert not {"field", "review", "quotes"}.intersection(payload["candidates"][0])
    assert not (tmp_path / "dataset.json").exists()


@pytest.mark.parametrize("mutation", ["claim", "text", "interval", "id", "receipt", "omitted", "duplicate", "task"])
def test_validation_before_contact(mutation):
    report = saved(vote=dict(VOTE, decision="uncertain"))
    reader = Reader()
    if mutation == "claim":
        report["claims"][0]["value"] = "changed"
    if mutation == "interval":
        report["plan"]["intervals"][0]["start"] = 1
    if mutation == "id":
        report["claims"][0]["review"]["id"] = "another"
    if mutation == "receipt":
        report["jobs"][0]["count"] = 0
    if mutation == "omitted":
        report["jobs"].pop()
    if mutation == "duplicate":
        report["jobs"].append(report["jobs"][0])
    with pytest.raises(ConfigurationError):
        review_descriptions(TEXT + "!" if mutation == "text" else TEXT,
                            dict(TASK, prompt_description="Other") if mutation == "task" else TASK,
                            resolve_from=report, backend=reader)
    assert reader.sent == []


@pytest.mark.parametrize("answers", [[], [ANSWER, ANSWER], [dict(ANSWER, passages=[2])],
                                      [dict(ANSWER, passages=[0])], [dict(ANSWER, passages=[True])],
                                      [dict(ANSWER, id="other")], [dict(ANSWER, property=None)]])
def test_no_fallback_for_one_bad_reply(answers):
    r = resolve(saved(vote=dict(VOTE, reason="")), *answers)
    assert r["status"] == "partial_execution" and r["attempts"] == 1
    row, = r["claims"]
    assert row["resolution"]["error"] == "invalid_response" and row["status"] == "needs_review"
    assert r["questions"] == {"failed_reply": 1}


@pytest.mark.parametrize("vote", [dict(VOTE, decision="unsupported"), dict(VOTE, decision="uncertain"),
                                  dict(VOTE, property="Blue"), dict(VOTE, field=None)])
def test_later_agreement_never_overrides_a_conflict(vote):
    r = resolve(saved(vote=vote), ANSWER)
    assert r["counts"] == {"needs_review": 1}
    assert r["claims"][0]["review"]["decision"] == vote["decision"]
    assert r["claims"][0]["resolution"]["decision"] == "supported"


def test_different_occurrences_within_one_broad_initial_quote_remain_open():
    text = "Blue signal stable at dusk. Blue signal stable at dawn."
    report = saved(dict(FACT, quotes=[text], conditions=""),
                   dict(VOTE, quotes=["Blue signal stable at dusk."], reason=""), text)
    row, = resolve(report, dict(ANSWER, passages=[2]), text=text)["claims"]
    assert row["status"] == "needs_review"
    assert "conflicting_review_occurrence" in row["resolution"]["issues"]


def test_discovery_failure_is_not_relabelled_as_a_success():
    old = review_descriptions(TEXT, TASK, backend=Reader(RuntimeError()))
    new = review_descriptions(TEXT, TASK, resolve_from=old)
    assert new["plan"]["discovery_failures"] == ["discover-0001"]
    assert new["status"] == "partial_execution" and new["attempts"] == 0


def test_failed_review_then_unsupported_is_never_automatically_dismissed():
    old = review_descriptions(TEXT, TASK, backend=Reader({"facts": [FACT]}, RuntimeError()))
    assert resolve(old, dict(ANSWER, decision="unsupported"))["counts"] == {"needs_review": 1}


@pytest.mark.parametrize("value,expected", [("stable", 1), ("12", 0)])
def test_mistaken_numeric_assignment(value, expected):
    text = TEXT.replace("stable", value)
    old = saved(dict(FACT, field="cost", quotes=[text], value=value), dict(VOTE, field="cost", quotes=[text]), text)
    new = resolve(old, ANSWER, text=text)
    assert new["plan"]["review_items"] == expected
    assert new["counts"] == {"needs_review": 1} and new["claims"][0]["field"] == "cost"


def test_null_comparison_or_missing_condition_is_still_checked():
    for fact in (dict(FACT, field=None, comparison=True), dict(FACT, field=None, conditions="Yesterday")):
        old = saved(fact, dict(VOTE, field=None))
        assert resolve(old, ANSWER)["plan"]["review_items"] == 1


@pytest.mark.parametrize("finish,expected", [("length", 3), ("content_filter", 1)])
def test_only_the_failed_batch_can_split_once(finish, expected):
    old = review_descriptions(TEXT, TASK, backend=Reader({"facts": [FACT, FACT]}, RuntimeError()))
    other = dict(ANSWER, id="discover-0001.2")
    reader = Reader(BackendResponse(text="{", finish_reason=finish),
                    {"answers": [ANSWER]}, {"answers": [other]})
    new = review_descriptions(TEXT, TASK, backend=reader, resolve_from=old)
    assert new["plan"]["review_calls"] == 1 and new["plan"]["max_review_calls"] == 3
    assert len(reader.sent) == expected
    if expected == 3:
        assert new["counts"] == {"verified": 2} and new["jobs"][0]["recovered"]
    else:
        assert new["status"] == "partial_execution" and new["counts"] == {"needs_review": 2}
        assert len(new["review_groups"][0]["items"]) == 2


def test_legacy_flags_cannot_be_removed_by_swapping_prior():
    record = {"record_type": "signal", "values": {"entity": "Blue", "value": "stable", "conditions": None, "unit": None},
              "quotes": {"value": TEXT, "entity": TEXT, "conditions": "", "unit": ""}}
    prior = first_read(TEXT, TASK, view="descriptions", backend=Reader({"records": [record]}))
    candidate, = prior["result"]["candidates"]
    candidate["needs_review"] = True
    old = review_descriptions(TEXT, TASK, prior=prior, backend=Reader(RuntimeError()))
    plan = review_descriptions(TEXT, TASK, check=True, prior=prior, resolve_from=old)["plan"]
    assert plan["review_items"] == 1
    candidate["needs_review"] = False
    with pytest.raises(ConfigurationError):
        review_descriptions(TEXT, TASK, check=True, prior=prior, resolve_from=old)


def test_cli_review_preflight(tmp_path, capsys):
    path = tmp_path / "input.md"
    path.write_text(TEXT)
    task = tmp_path / "task.json"
    task.write_text(json.dumps(TASK))
    (tmp_path / "result.json").write_text(json.dumps(saved(vote=dict(VOTE, reason=""))))
    assert main(["review-descriptions", "--task", str(task), "--input", str(path), "--resolve-from",
                 str(tmp_path), "--check", "--output-dir", str(tmp_path / "out")]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["network_calls"] == 0 and result["plan"]["review_calls"] == 1


def test_prior_review_with_a_different_property_cannot_be_overwritten():
    text = "Blue signal and warning were stable."
    record = {"record_type": "signal", "values": {"entity": "Blue", "value": "stable", "conditions": None, "unit": None},
              "quotes": {"value": text, "entity": text, "conditions": "", "unit": ""}}
    prior = first_read(text, TASK, view="descriptions", backend=Reader({"records": [record]}))
    key = prior["result"]["candidates"][0]["candidate_id"]
    old = dict(VOTE, id=key, property="warning", reason="", quotes=[text])
    review = review_descriptions(text, TASK, prior=prior, backend=Reader({"reviews": [old]}))
    new = review_descriptions(text, TASK, prior=prior, resolve_from=review,
                              backend=Reader({"answers": [dict(ANSWER, id=key)]}))
    assert new["counts"] == {"needs_review": 1}
