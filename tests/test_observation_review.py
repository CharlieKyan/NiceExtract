"""Synthetic observation repair: no benchmark rows, live endpoints or expert labels."""
import json
from copy import deepcopy

import pytest

from niceextract import BackendResponse, compare_evidence, first_read
from niceextract.errors import ConfigurationError, InvalidResponseError
from niceextract.evidence_links import header_aliases
from niceextract.observation_sources import source_index


class Script:
    name = "test"

    def __init__(self, *answers):
        self.requests = []
        self.answers = iter(answers)

    def generate(self, request):
        self.requests.append(json.loads(request.messages[1]["content"]))
        return BackendResponse(text=json.dumps(next(self.answers)))


TASK = {"columns": ["station", "interval"], "prompt_description": "Record sampling intervals per active station."}


def observation(label, excerpt):
    return {"record_type": "station", "values": {"entity": label, "value": label},
            "quotes": {"entity": excerpt, "value": excerpt}}


def shared():
    statement = "A and B sampled every 5 minutes in session P."
    prior = first_read(statement, TASK, backend=Script({"records": [observation("A", statement)]}))
    claim = {"field": "k2", "value": "5", "unit": "minutes", "source": "e1", "conditions": "session P",
             "owners": [{"name": "A", "ref": "e1"}, {"name": "B", "ref": "e1"}], "evidence": []}
    return statement, prior, claim


def vote(key, refs, answer="yes"):
    return {"id": key, "evidence": refs, "decision": answer, "reason": "Checked actual participation."}


def test_one_sentence_is_sufficient_but_members_need_individual_support():
    text, prior, claim = shared()
    reader = Script({"claims": [claim], "disputes": []}, {"answers": [
        vote("expansion-1-1", ["e1"]), vote("expansion-1-2", ["e1"], "uncertain")]})
    original = deepcopy(prior)
    out = compare_evidence(text, TASK, prior, review_observations=True, backend=reader)
    assert prior == original
    assert out["arms"]["C"][-1]["subject"] == "A"
    assert out["arms"]["C"][-1]["value"] == "5"
    assert out["arms"]["C"][-1]["unit"] == "minutes"
    assert len(out["arms"]["C"]) == 2
    assert out["status"] == "research_only" and out["invocations"] == 2
    assert out["jobs"][-1]["questions"] == 2
    assert out["observations"][0]["raw"]["fields"]["value"]["quote"] == text


def test_independent_pass_sees_source_without_earlier_answers():
    text = "Station A joined round P.\nRound P used 8 minutes."
    prior = first_read(text, TASK, backend=Script({"records": [observation("A", text.splitlines()[0])]}))
    reading = {"claims": [{"field": "interval", "value": "8", "unit": "minutes", "source": "s2",
                          "owners": [{"name": "A", "ref": "s1"}], "evidence": ["s1", "s2"]}]}
    adapter = Script({"claims": [], "disputes": []}, reading,
                     {"answers": [vote("reread-1-1", ["s1", "s2"])]})
    result = compare_evidence(text, TASK, prior, review_observations=True, reread=True, backend=adapter)
    assert "8 minutes" not in json.dumps(adapter.requests[0])
    assert set(adapter.requests[1]) == {"document", "task", "fields"}
    claim = result["arms"]["C"][-1]
    assert claim["basis"] == "reread" and claim["subject"] == "A"
    assert text[claim["start"]:claim["end"]] == "8"
    assert set(claim["refs"]) == {"s1", "s2"}


def test_nonnumeric_pair_is_expanded_with_no_additional_quantity():
    task = {"columns": ["tool", "format"], "prompt_description": "Report export formats."}
    text = "Atlas exports CSV. Beacon exports PDF."
    raw = {**observation("Atlas", text), "record_type": "tool"}
    prior = first_read(text, task, backend=Script({"records": [raw]}))
    proposal = {"field": "format", "value": "CSV", "source": "e1", "evidence": [],
                "owners": [{"name": "Atlas", "ref": "e1"}]}
    reader = Script({"claims": [proposal], "disputes": []}, {"answers": [vote("expansion-1-1", ["e1"])]})
    out = compare_evidence(text, task, prior, review_observations=True, backend=reader)
    assert [(r["field"], r["value"]) for r in out["arms"]["C"]] == [("tool", "Atlas"), ("format", "CSV")]


def test_unrequested_and_unlocated_claims_never_go_to_a_vote():
    text, prior, claim = shared()
    reader = Script({"claims": [{**claim, "field": "missing"}, {**claim, "source": "e77"}], "disputes": []})
    out = compare_evidence(text, TASK, prior, review_observations=True, backend=reader)
    assert len(reader.requests) == 1 and out["arms"]["B"] == out["arms"]["C"]
    assert len(out["decisions"]) == 4


def test_reviewer_cannot_omit_or_repeat_a_decision():
    text, prior, claim = shared()
    with pytest.raises(InvalidResponseError):
        compare_evidence(text, TASK, prior, review_observations=True,
                         backend=Script({"claims": [claim], "disputes": []}, {"answers": []}))


def test_ledger_is_pinned_and_reread_requires_an_explicit_option():
    text, prior, _ = shared()
    with pytest.raises(ConfigurationError):
        compare_evidence(text, TASK, prior, backend=Script(), reread=True)
    prior["audit"]["jobs"][0]["observations"][0]["fields"]["value"]["quote"] = "Invented."
    with pytest.raises(ConfigurationError):
        compare_evidence(text, TASK, prior, review_observations=True)


def test_check_mode_makes_zero_calls_and_never_truncates():
    text, prior, _ = shared()
    adapter = Script()
    args = dict(review_observations=True, backend=adapter, check=True, reread=True)
    assert compare_evidence(text, TASK, prior, **args)["invocations"] == 0
    with pytest.raises(InvalidResponseError):
        compare_evidence(text, TASK, prior, context_tokens=5, **args)
    assert not adapter.requests


def test_table_aliases_respect_identity_and_spans():
    cell = dict(kind="cell", table="t", row=0, column=2, ref="c", rowspan=1, colspan=3,
                start=10, end=15, quote="Score")
    refs = {"x": dict(cell, panel=[0, 0]), "y": dict(cell, certainty="possible"),
            "z": dict(cell, ref="d"), "w": dict(cell, end=16), "a": dict(cell, table="u")}
    assert header_aliases(refs) == {"x": "x", "y": "x", "z": "z", "w": "w", "a": "a"}


def test_table_caption_remains_available_on_independent_pass():
    text = "<table><caption>Elapsed time (days)</caption><tr><td>A</td><td>8</td></tr></table>"
    entries = source_index(text)
    assert any("Elapsed time" in v["quote"] for v in entries.values())
    assert all(text[v["start"]:v["end"]] == v["quote"] for v in entries.values())


@pytest.mark.parametrize("classification,remaining", [
    ("fits", 1), ("uncertain", 1), ("misassigned", 0), ("outside_task", 0), ("yes", 1), ("no", 1),
])
def test_classify_the_observation_without_reversing_a_yes_answer(classification, remaining):
    text, prior, _ = shared()
    disputed = {"facts": ["f1"], "evidence": ["e1"], "reason": "Check the proposed owner."}
    replies = Script({"claims": [], "disputes": [disputed]},
                     {"answers": [vote("classify-f1", ["e1"], classification)]})
    result = compare_evidence(text, TASK, prior, review_observations=True, backend=replies)
    question, = replies.requests[-1]["questions"]
    assert question["action"] == "classify" and "remove" not in question["id"]
    assert len(result["arms"]["C"]) == remaining
    assert len(result["observations"]) == 1
    if classification in ("yes", "no"):
        assert result["decisions"][0]["status"] == "unresolved"


def test_invalid_dispute_is_separate_and_an_unsubstantiated_fit_remains_unresolved():
    text, prior, _ = shared()
    disputes = [{"facts": ["f1"], "evidence": [ref], "reason": "Check source."}
                for ref in ("e99", "e1")]
    replies = Script({"claims": [], "disputes": disputes}, {"answers": [vote("classify-f1", [], "fits")]})
    out = compare_evidence(text, TASK, prior, review_observations=True, backend=replies)
    assert [d["status"] for d in out["decisions"]] == ["unavailable_evidence", "unresolved"]
    assert len({d["id"] for d in out["decisions"]}) == 2
    assert out["arms"]["C"] == out["arms"]["B"]


@pytest.mark.parametrize("measurement,expected", [("May", 2), ("June", 3)])
def test_a_shared_header_repeats_only_when_the_reading_and_owner_match(measurement, expected):
    from niceextract.observation_changes import project
    from niceextract.observation_review import _Answer

    refs = {key: dict(column=i, row=2, rowspan=1, colspan=1, ref=key, quote=quote, whole_cell=True)
            for i, (key, quote) in enumerate([("station", "Alto"), ("heading", "Rain"),
                                              ("May", "12"), ("June", "12")])}
    original = dict(id="f1", origin="r1", basis="direct", table="t", subject="Alto",
                    field="property", value="Rain", unit="", conditions="measured in May",
                    start=100, end=104, paired_reading="r2",
                    bindings={"value": ["heading"], "entity": ["station"]})
    reading = dict(id="f2", origin="r2", basis="direct", table="t", subject="Alto", field="depth",
                   value="12", unit="mm", start=120, end=122, bindings={"value": ["May"]})
    addition = {**original, "id": "extra", "basis": "expansion", "conditions": measurement,
                "refs": ["station", "heading", measurement]}
    item = {"id": "extra", "action": "add"}
    answer = _Answer(id="extra", decision="yes", evidence=addition["refs"], reason="Verified.")
    out = project([original, reading], [item], {"extra": addition}, {"extra": answer}, refs)
    assert len(out) == expected
    if measurement == "May":
        assert item["corroborates"] == "f1"
        assert item["additional_evidence"] == ["station", "heading", "May"]
