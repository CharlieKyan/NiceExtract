"""Original offsets and conservative treatment of rewritten condition terms."""

import json

import pytest

from niceextract.description_review import (
    build_discovery_request, build_review_request, legacy_claims, parse_discovery, parse_review,
)
from niceextract.first_read import _task
from niceextract.models import BackendResponse, GenerationOptions


TASK = _task({"columns": ["sensor", "signal"], "prompt_description": "Compare sensor signals."})
GEN = GenerationOptions()
READING = "Blue signal was stable."


def _review(text, claims, quotes, **scope):
    review = build_review_request(text, TASK, claims, "check", GEN, **scope)
    candidate, = json.loads(review.messages[1]["content"])["candidates"]
    assert "condition_evidence" not in candidate
    assert candidate["conditions"] == claims[0]["conditions"]
    vote = {"id": candidate["id"], "field": "signal", "decision": "supported", "property": "signal",
            "reason": "The observation is stated.", "quotes": quotes}
    reply = BackendResponse(text=json.dumps({"reviews": [vote]}))
    row, = parse_review(reply, review, text, TASK, claims, **scope)
    return row


def _run(text, condition, *, quote=None, review_quote=None, **scope):
    fact = {"field": "signal", "subject": "Blue", "property": "signal", "value": "stable",
            "direction": "", "comparison": False, "comparators": [], "conditions": condition,
            "quotes": [quote or text]}
    request = build_discovery_request(text, TASK, "first", GEN, **scope)
    reply = BackendResponse(text=json.dumps({"facts": [fact]}))
    claims = parse_discovery(reply, request, text, TASK, **scope)
    return _review(text, claims, [review_quote or quote or text], **scope)


@pytest.mark.parametrize("source, condition", [
    (r"通入 $\mathrm { N O } _ { 2 }$ 后", "通入NO2后"),
    (r"通入$\mathrm { N O _ { 2 }}$后", "通入NO₂后"),
    ("under X₂", "under X2"),
    ("at 25\u2009°C", "at 25°C"),
    ("at 11 m²", "at 11 m^2"),
    ("at 11 m⁻²", "at 11 m^-2"),
    ("at 1.2×10⁻³ W", "at 1.2×10^-3 W"),
    ("at $12$ h", "at 12 h"),
    ("at $12$ hours", "at 12 hours"),
    ("运行$12$小时后", "运行12小时后"),
    (r"at $25^{\circ}\mathrm{C}$", "at 25°C"),
    ("at   noon", "at noon"),
    ("at\r\nnoon", "at noon"),
])
def test_unique_rendering_proves_only_the_original_interval(source, condition):
    prefix = "📕 " + source + "\r\n"
    quote = source + ", " + READING
    row = _run(prefix + quote, condition, quote=quote, start=len(prefix))
    expected = {"status": "format_match",
                "spans": [{"start": len(prefix), "end": len(prefix) + len(source), "quote": source}]}
    assert row["status"] == "verified"
    assert row["condition_evidence"] == row["review"]["condition_evidence"] == expected
    assert row["conditions"] == condition and row["quotes"] == [quote]


@pytest.mark.parametrize("source, condition", [
    ("at 1 2 W", "at 12 W"),
    ("at 1$2$ W", "at 12 W"),
    ("at $1$2 W", "at 12 W"),
    (r"at \(1\)\(2\) W", "at 12 W"),
    ("at 1.$2$ W", "at 1.2 W"),
    ("at $1$.2 W", "at 1.2 W"),
    ("at 1.2×10⁻³ W", "10^-3 W"),
    ("at 1.2×-10⁻³ W", "-10^-3 W"),
    (r"at 1.2 \times 10⁻³ W", "10^-3 W"),
    (r"at 1.2 $\times$ 10⁻³ W", "10^-3 W"),
    (r"at $1.2$ $\times$ 10^2 W", "at 1.2"),
    (r"at $1.2$ \times10^2 W", "at 1.2"),
    (r"at $1.2$ \cdot10^2 W", "at 1.2"),
    (r"at $1.2$ \pm0.1 W", "at 1.2"),
    (r"at $12$ $\mathrm{W}$", "at 12"),
    (r"at $12$ \(^{2}\) W", "at 12"),
    ("at $12$ h", "at 12"),
    ("at $12$ hours", "at 12"),
    ("at $12$ min", "at 12"),
    ("运行$12$小时后", "运行12"),
    ("at 12 mW", "at 12 W"),
    ("at 12 μW", "at 12"),
    ("at 12W", "at 12"),
    (r"at 12\%", "at 12"),
    ("at 12 W/h", "at 12 W"),
    ("at 12 W⁻²", "at 12 W"),
    ("at 12 W²", "at 12 W2"),
    ("at - 12 W", "12 W"),
    ("at 12 × 10⁴ W", "at 12"),
    ("at 12–20 W", "at 12"),
    ("at 12–20 W", "20 W"),
    ("at 12.4 W", "at 12"),
    ("at 12 °C", "at 12"),
    ("at 12 m⁻²", "at 12 m^2"),
    ("under X₂", "under X"),
    (r"under $\mathrm{X}_{20}$", "under X2"),
    (r"under $\mathrm{X}^{2}$", "under X2"),
    (r"under $\mathrm{X}_{2}$", "under x2"),
    (r"under $\mathrm{X}_{2}$", "2"),
    (r"at $-12\mathrm{W}$", "at 12W"),
    (r"at $1 2\mathrm{W}$", "at 12W"),
    ("at\n\nnoon", "at noon"),
    ("after another test", "after the test"),
])
def test_signs_digits_labels_units_and_unsupported_edits_are_not_filled(source, condition):
    row = _run(source + ", " + READING, condition)
    assert row["status"] == "needs_review"
    assert "conditions_not_cited" in row["issues"]


def test_ambiguous_spelling_never_chooses_a_convenient_occurrence():
    text = "At noon with X2 and X₂, " + READING
    row = _run(text, "X2")
    assert row["condition_evidence"]["status"] == "ambiguous"
    assert [s["quote"] for s in row["condition_evidence"]["spans"]] == ["X2", "X₂"]
    assert row["status"] == "needs_review"


def test_shared_value_is_not_enough_if_the_two_conditions_refer_to_different_places():
    left, right = "At noon, ", " At noon, again."
    text = left + READING + right
    row = _run(text, "At noon", quote=left + READING, review_quote=READING + right)
    assert row["status"] == "needs_review"
    assert "different_condition_occurrence" in row["review"]["issues"]


def test_nearby_condition_is_a_hint_and_never_replaces_a_missing_quote():
    text = "At noon, " + READING
    row = _run(text, "At noon", quote=READING, review_quote=text)
    assert row["condition_evidence"] == {
        "status": "nearby", "spans": [{"start": 0, "end": 7, "quote": "At noon"}]}
    assert row["review"]["condition_evidence"]["status"] == "literal"
    assert row["status"] == "needs_review"
    assert row["quotes"] == [READING]
    scoped = _run(text, "At noon", quote=READING, start=text.index(READING))
    assert "condition_evidence" not in scoped


def test_fragments_are_separate_suggestions_and_cannot_cross_a_paragraph():
    text = "At noon, during the trial, " + READING
    condition = "At noon; during the trial"
    row = _run(text, condition, quote=READING)
    assert row["condition_evidence"]["status"] == "fragments"
    assert [s["quote"] for s in row["condition_evidence"]["spans"]] == ["At noon", "during the trial"]
    assert row["status"] == "needs_review" and row["conditions"] == condition
    separate = _run("At noon.\r\n\r\n" + READING, "At noon", quote=READING)
    assert "condition_evidence" not in separate


def test_legacy_condition_requires_its_own_evidence_and_a_real_review():
    raw = r"通入 $\mathrm { N O } _ { 2 }$ 后"
    text = raw + ", " + READING
    span = {"status": "matched", "quote": text, "start": 0, "end": len(text)}
    fields = {k: {"value": value, "evidence": span} for k, value in
              [("entity", "Blue"), ("value", "stable"), ("conditions", "通入NO2后")]}
    old = {"candidate_id": "candidate-1", "record_type": "signal", "chunk_ids": ["p1"],
           "checks": [], "needs_review": False, "fields": fields}
    claims = legacy_claims(text, TASK, [old])
    assert claims[0]["status"] == "pending" and not claims[0]["issues"]
    assert _review(text, claims, [text])["status"] == "verified"
    fields["conditions"]["evidence"] = dict(span, start=text.index(READING), quote=READING)
    claims = legacy_claims(text, TASK, [old])
    row = _review(text, claims, [text])
    assert row["status"] == "needs_review" and "legacy_component_not_cited" in row["issues"]
