"""Synthetic, backend-independent cases for independent description review."""

import json

import pytest

from niceextract.description_review import (
    build_discovery_request,
    build_review_request,
    legacy_claims,
    parse_discovery,
    parse_review,
)
from niceextract.errors import ConfigurationError, InvalidResponseError
from niceextract.first_read import _task
from niceextract.models import BackendResponse, GenerationOptions


TASK = _task({
    "columns": ["device", "signal", "reliability", "cost"],
    "prompt_description": "Collect device signal, reliability and cost.",
    "field_types": {"cost": {"kind": "numeric"}},
})
GEN = GenerationOptions(temperature=0)
QUOTE = "At noon, Blue had a stronger signal than Red."
FACT = {"field": "signal", "property": "signal", "subject": "Blue",
        "conditions": "At noon", "comparison": True, "direction": "stronger",
        "comparators": ["Red"], "value": "stronger", "quotes": [QUOTE]}
VOTE = {"decision": "supported", "property": "signal", "field": "signal",
        "reason": "The sentence compares signal strength.", "quotes": [QUOTE]}


def _reply(**data):
    return BackendResponse(text=json.dumps(data), finish_reason="stop")


def _discover(*facts, text=QUOTE, **interval):
    request = build_discovery_request(text, TASK, "read", GEN, **interval)
    return parse_discovery(_reply(facts=facts), request, text, TASK.model_dump(), **interval)


def _review(claims, *votes, text=QUOTE, **interval):
    request = build_review_request(text, TASK, claims, "judge", GEN, **interval)
    return parse_review(_reply(reviews=votes), request, text, TASK, claims, **interval)


def test_review_hides_proposed_field_and_handles_out_of_order_votes():
    claims = _discover(FACT, dict(FACT, field="reliability"), dict(FACT, field=None))
    request = build_review_request(QUOTE, TASK, claims, "judge", GEN)
    targets = json.loads(request.messages[-1]["content"])["candidates"]
    assert all("field" not in target and "quotes" not in target and "issues" not in target
               for target in targets)
    reply = _reply(reviews=[dict(VOTE, id="read.3", field=None),
                            dict(VOTE, id="read.2"), dict(VOTE, id="read.1")])
    rows = parse_review(reply, request, QUOTE, TASK, claims)
    assert [r["status"] for r in rows] == ["verified", "reclassify", "unassigned"]
    assert rows[1]["field"] == "reliability" and rows[1]["review"]["field"] == "signal"
    assert rows[2]["field"] is None
    assert all(r["status"] == "pending" for r in claims)


def test_status_is_a_recommendation_only():
    claims = _discover(FACT, FACT, dict(FACT, field=None))
    rows = _review(claims, dict(VOTE, id="read.1", decision="uncertain"),
                   dict(VOTE, id="read.2", decision="unsupported"),
                   dict(VOTE, id="read.3"))
    assert [r["status"] for r in rows] == ["needs_review", "rejected", "reclassify"]
    assert rows[2]["field"] is None


def test_original_unicode_offsets_are_scoped_to_the_presented_section():
    quote = "室内，甲的信号\r\n比乙更强。"
    text = quote + "\n# 第二组 🔬\n" + quote
    fact = dict(FACT, subject="甲", property="信号", value="更强", conditions="室内",
                direction="更强", comparators=["乙"], quotes=[quote])
    start = text.rindex(quote)
    assert _discover(fact, text=text)[0]["issues"][0] == "ambiguous_quote"
    claims = _discover(fact, text=text, start=start)
    vote = dict(VOTE, id="read.1", property="信号", quotes=[quote])
    row, = _review(claims, vote, text=text, start=start)
    assert row["status"] == "verified"
    assert row["review"]["spans"] == [{"start": start, "end": len(text), "quote": quote}]
    earlier, = _review(claims, vote, text=text, end=len(quote))
    assert earlier["status"] == "needs_review"
    assert "different_source_occurrence" in earlier["review"]["issues"]
    altered, = _review(claims, dict(vote, quotes=[quote.replace("\r\n", " ")]),
                      text=text, start=start)
    assert altered["status"] == "needs_review"


@pytest.mark.parametrize("change, issue", [
    ({"field": "missing"}, "unknown_field"),
    ({"field": "cost"}, "numeric_only_field"),
    ({"direction": ""}, "incomplete_comparison"),
    ({"comparators": []}, "incomplete_comparison"),
    ({"comparators": ["Green"]}, "comparator_not_cited"),
    ({"comparison": False}, "unexpected_comparison_parts"),
    ({"conditions": "At night"}, "conditions_not_cited"),
    ({"subject": "Blu"}, "subject_not_cited"),
    ({"value": "strong"}, "value_not_cited"),
    ({"property": ""}, "property_not_cited"),
    ({"quotes": []}, "missing_quote"),
    ({"quotes": [QUOTE, "invented"]}, "unmatched_quote"),
])
def test_discovery_problems_are_retained_even_if_reviewer_agrees(change, issue):
    claims = _discover(dict(FACT, **change))
    row, = _review(claims, dict(VOTE, id="read.1"))
    assert row["status"] == "needs_review" and issue in row["issues"]


@pytest.mark.parametrize("change, issue", [
    ({"field": "missing"}, "unknown_review_field"),
    ({"field": "cost"}, "numeric_only_review_field"),
    ({"reason": " "}, "missing_reason"),
    ({"property": "stability"}, "review_property_not_cited"),
    ({"quotes": ["Blue had a stronger signal than Red."]}, "conditions_not_cited"),
    ({"quotes": [QUOTE, "Red only"]}, "unmatched_quote"),
])
def test_one_bad_proof_cannot_be_saved_by_a_valid_neighbor(change, issue):
    claims = _discover(FACT, FACT)
    good, bad = _review(claims, dict(VOTE, id="read.1"), dict(VOTE, id="read.2", **change))
    assert good["status"] == "verified"
    assert bad["status"] == "needs_review" and issue in bad["review"]["issues"]


@pytest.mark.parametrize("ids", [[], ["read.1"], ["read.1", "read.1"], ["read.1", "secret-id"]])
def test_missing_duplicate_and_foreign_reviews_fail_the_whole_batch(ids):
    with pytest.raises(InvalidResponseError) as error:
        _review(_discover(FACT, FACT), *(dict(VOTE, id=i) for i in ids))
    assert "secret-id" not in str(error.value)


@pytest.mark.parametrize("response", [
    BackendResponse(text='{"facts":[],"facts":[]}'),
    BackendResponse(text='{"facts":[]}', finish_reason="length"),
    BackendResponse(text='{"facts":[]}', attempts=2),
    _reply(facts=[dict(FACT, comparison="true")]),
    _reply(facts=[dict(FACT, hidden="private-model-text")]),
])
def test_invalid_model_reply_is_not_an_empty_success(response):
    request = build_discovery_request(QUOTE, TASK, "read", GEN)
    with pytest.raises(InvalidResponseError) as error:
        parse_discovery(response, request, QUOTE, TASK)
    assert "private-model-text" not in str(error.value)


def test_source_task_candidates_and_request_must_agree():
    claims = _discover(FACT)
    changed = _task({"columns": ["signal"], "prompt_description": "Collect signal."})
    for text, task, batch in [(QUOTE + " ", TASK, claims), (QUOTE, changed, claims),
                              (QUOTE, TASK, claims * 2), (QUOTE, TASK, []),
                              (QUOTE, TASK, [dict(claims[0], field="cost")])]:
        with pytest.raises(ConfigurationError):
            build_review_request(text, task, batch, "judge", GEN)
    request = build_review_request(QUOTE, TASK, claims, "judge", GEN)
    with pytest.raises(ConfigurationError):
        parse_review(_reply(reviews=[]), request, QUOTE, TASK, claims, start=1)


def test_a_valid_quote_does_not_reconcile_different_properties():
    text = QUOTE + " Their reliability was equal."
    claims = _discover(dict(FACT, quotes=[text]), text=text)
    vote = dict(VOTE, id="read.1", property="reliability", quotes=[text])
    row, = _review(claims, vote, text=text)
    assert row["status"] == "needs_review"
    assert "property_disagreement" in row["review"]["issues"]


def _historical():
    evidence = {"quote": QUOTE, "start": 0, "end": len(QUOTE), "status": "matched"}
    return {"candidate_id": "old-1", "record_type": "signal", "chunk_ids": ["p1"],
            "checks": [], "needs_review": False, "fields": {
                "entity": {"value": "Blue", "evidence": dict(evidence)},
                "value": {"value": "stronger", "evidence": dict(evidence)},
                "unit": {"value": None, "evidence": {"status": "missing", "quote": ""}},
            }}


def test_dev9_candidate_review_retains_existing_problems_and_does_not_invent_comparisons():
    old = _historical()
    flagged = dict(old, candidate_id="old-2", needs_review=True)
    damaged = _historical()
    damaged["candidate_id"] = "old-3"
    damaged["fields"]["value"]["evidence"]["start"] = 1
    claims = legacy_claims(QUOTE, TASK, [old, flagged, damaged])
    request = build_review_request(QUOTE, TASK, claims, "judge", GEN)
    assert "comparison" not in json.loads(request.messages[1]["content"])["candidates"][0]
    rows = _review(claims, *(dict(VOTE, id=f"old-{i}") for i in range(1, 4)))
    assert [r["status"] for r in rows] == ["verified", "needs_review", "needs_review"]
    assert "legacy_needs_review" in rows[1]["issues"]
    assert "legacy_evidence_invalid" in rows[2]["issues"]
    assert old == _historical()
    with pytest.raises(ConfigurationError):
        legacy_claims(QUOTE, TASK, [{"table_id": "t"}])


def test_legacy_unit_prefix_and_table_origin_cannot_be_silently_lost():
    text = QUOTE + " The unit was mV."
    old = _historical()
    old["fields"]["unit"] = {
        "value": "V", "evidence": {"quote": text, "status": "matched", "start": 0, "end": len(text),
                                   "table_refs": [{"table_id": "t1", "cell_id": "c1",
                                                   "rowspan": 1, "colspan": 1,
                                                   "row": 1, "column": 2, "role": "data"}]},
    }
    claims = legacy_claims(text, TASK, [old])
    row, = _review(claims, dict(VOTE, id="old-1", quotes=[text]), text=text)
    assert row["status"] == "needs_review"
    assert {"legacy_table_evidence", "unit_not_cited"}.issubset(row["issues"])
    assert "review_unit_not_cited" in row["review"]["issues"]


def test_old_value_cannot_borrow_the_entity_evidence_for_a_second_occurrence():
    text = QUOTE + " Later, Blue again had a stronger signal than Red."
    old = _historical()
    old["fields"]["entity"]["evidence"].update(quote=text, end=len(text))
    claims = legacy_claims(text, TASK, [old])
    vote = dict(VOTE, id="old-1", quotes=[text[len(QUOTE):]])
    row, = _review(claims, vote, text=text)
    assert row["status"] == "needs_review"
    assert "different_source_occurrence" in row["review"]["issues"]


def test_truncated_word_and_unsigned_decimal_fragment_do_not_count():
    text = "Blue signal above -4.6 became higher."
    end = text.index("higher") + 4
    claim = dict(FACT, conditions="4", value="high", quotes=[text[:end]])
    row, = _discover(claim, text=text, end=end)
    assert {"conditions_not_cited", "value_not_cited"}.issubset(row["issues"])
    request = build_discovery_request(text, TASK, "read", GEN, end=end)
    assert "higher" not in request.messages[1]["content"]
