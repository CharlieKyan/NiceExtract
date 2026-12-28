"""Synthetic evidence for requested descriptor fields."""

from copy import deepcopy

import pytest

from niceextract.coverage_links import revise
from niceextract.evidence_options import phrase_tokens
from niceextract.observation_sources import source_index


def _task(text):
    refs = source_index(text)
    return dict(task=dict(description="Report the reading and its direction for each site.",
                          fields={"reading": "Measured signal", "direction": "Signal direction"}), evidence=refs)


def _row(text, *, key="f1", ref="s1", value="7", subject="A"):
    start = text.index(value)
    return dict(id=key, origin=key, field="reading", scope="individual", unit="", subject=subject,
                bindings=dict(value=[ref], entity=[ref]), conditions="first sample", value=value,
                start=start, end=start + len(value), refs=[ref], target="", occasion="")


def _unlocated(ref="s1"):
    return dict(id="prior", status="unlocated_value", parent="f1", proposed=dict(
        field="k2", value=dict(text="N-west", ref=ref), support=[], unit=""))


def _asker(selections, reviews, sent):
    def ask(stage, data, schema, prompt):
        sent.append((stage, data))
        if stage == "links-fields":
            return schema(pairs=[{"reading": "k1", "descriptor": "k2"}])
        return schema(answers=reviews if stage.endswith("-verify") else selections)
    return ask


def _choice(ref="s1", first=2, last=3):
    return dict(id="link-f1-k2", decision="select", ref=ref, first=first, last=last,
                conditions="A, first sample, signal 7", evidence=[ref])


def _check(*refs):
    return dict(id="link-f1-k2", role="descriptor", decision="supported", reason="Same reading", evidence=list(refs))


def _run(text, rows, choose, check, *, proactive=False, decisions=None):
    frozen = _task(text)
    sent = []
    rows_in = deepcopy(rows)
    out, ledger = revise(frozen, rows, [_unlocated()] if decisions is None else decisions,
                         text, frozen["evidence"], _asker(choose, check, sent), proactive=proactive)
    assert rows_in == rows == out[:len(rows)]
    return out, ledger, sent


def test_repeated_mixed_math_retains_every_source_character_and_parent():
    text = "B $N$ -west 2, A $N$ -west 7."
    out, ledger, sent = _run(text, [_row(text)], [_choice(first=6, last=7)], [_check("s1")])
    assert len(out) == 2
    link = out[1]
    assert link["value"] == text[link["start"]:link["end"]] == "$N$ -west"
    assert link["start"] == text.rindex("$N$")
    assert link["bindings"]["value"] == ["s1"]
    assert link["target"] == "f1"
    assert ledger[-1]["originals"] == ["prior"]
    assert sent[-1][0] == "links-locate-1-verify"
    assert "hints" not in sent[-1][1]["questions"][0]


def test_no_hints_use_only_the_proactive_arm_and_preserve_missing_response():
    text = "A $N$ -west 7. B south 9."
    rows = [_row(text), _row(text, key="f2", value="9", subject="B")]
    out, ledger, sent = _run(text, rows, [], [], decisions=[])
    assert len(sent) == 1 and out == rows
    out, ledger, sent = _run(text, rows, [_choice()], [_check("s1")], proactive=True, decisions=[])
    assert [d["status"] for d in ledger[1:]] == ["supported", "unanswered"]
    assert len(out) == 3
    assert sent[1][0] == "links-missing-1"


@pytest.mark.parametrize("choices,checks,status", [
    ([_choice()], [], "unanswered"),
    ([_choice()], [_check("s2")], "invalid_citation"),
    ([_choice()], [{**_check("s1"), "decision": "contradicted"}], "contradicted"),
    ([_choice()], [{**_check("s1"), "decision": "insufficient"}], "insufficient"),
    ([_choice()], [{**_check("s1"), "decision": "covered"}], "covered"),
    ([_choice(last=90)], [_check("s1")], "unlocated_value"),
    ([_choice(ref="s99")], [_check("s1")], "unlocated_value"),
    ([_choice(first=4, last=4)], [_check("s1")], "unlocated_value"),
    ([_choice(first=2, last=4)], [_check("s1")], "includes_reading"),
    ([_choice(), _choice()], [_check("s1")], "unanswered"),
])
def test_reject_unverified_or_numeric_link_without_removing_reading(choices, checks, status):
    text = "A $N$ -west 7."
    rows = [_row(text)]
    out, ledger, _ = _run(text, rows, choices, checks)
    assert out == rows
    assert ledger[-1]["status"] == status


def test_already_paired_reading_is_never_asked_or_duplicated():
    text = "A $N$ -west 7."
    rows = [_row(text), {**_row(text, value="$N$ -west", key="f2"), "field": "direction", "paired_reading": "f1"}]
    out, ledger, sent = _run(text, rows, [], [], proactive=True)
    assert len(sent) == 1 and out == rows
    assert ledger[-1]["status"] == "covered"


def test_same_label_different_readings_have_separate_targets_and_only_reviewed_extra_refs():
    text = "A $N$ -west 7 and 9.\nOther site."
    rows = [{**_row(text), "occasion": "morning"},
            {**_row(text, key="f2", value="9"), "occasion": "evening"}]
    choices = [{**_choice(), "evidence": ["s1", "s2"]}, {**_choice(), "id": "link-f2-k2"}]
    checks = [_check("s1"), {**_check("s1"), "id": "link-f2-k2"}]
    out, ledger, sent = _run(text, rows, choices, checks, proactive=True, decisions=[])
    assert [r["target"] for r in out[2:]] == ["f1", "f2"]
    assert all(r["refs"] == r["bindings"]["context"] == ["s1"] for r in out[2:])
    assert ledger[1]["selection"]["evidence"] == ["s1", "s2"]
    assert [q["reading"][-1] for q in sent[-1][1]["questions"]] == ["morning", "evening"]


def test_missing_parent_reference_is_quarantined():
    text = "A $N$ -west 7."
    rows = [{**_row(text), "refs": ["s1", "missing"]}]
    out, ledger, _ = _run(text, rows, [_choice()], [_check("s1")])
    assert out == rows and ledger[-1]["status"] == "table_scope"


def test_table_requires_alignment_with_measurement_not_diagonal_owner():
    text = "| Site | West | East |\n|---|---|---|\n| A | 7 | 8 |\n"
    row = _row(text, ref="s5")
    row.update(bindings={"value": ["s5"], "entity": ["s4"]}, refs=["s4", "s5"])
    out, ledger, _ = _run(text, [row], [_choice("s2", 1, 1)], [_check("s2", "s5")])
    assert out[1]["value"] == "West"
    out, ledger, _ = _run(text, [row], [_choice("s3", 1, 1)], [_check("s3", "s5")])
    assert out == [row] and ledger[-1]["status"] == "table_scope"


def test_formula_never_offers_signless_or_partial_options():
    text = "sample $-3.5 \\, x$ group"
    assert [text[a:b] for a, b in phrase_tokens(source_index(text)["s1"])] == ["sample", "$-3.5 \\, x$", "group"]
    assert phrase_tokens(source_index("broken $-3.5 x")["s1"]) == []


@pytest.mark.parametrize("role", ["other_study", "ratio", "metric", "other", None])
def test_positive_verdict_without_independent_descriptor_role_is_not_enough(role):
    text = "A east velocity 7."
    answer = _check("s1")
    if role:
        answer["role"] = role
    else:
        del answer["role"]
    out, ledger, _ = _run(text, [_row(text)], [_choice()], [answer])
    assert len(out) == 1 and ledger[-1]["status"] == "inapplicable"


def test_descriptor_subselection_only_within_the_first_raw_phrase():
    text = "A $N$ -west velocity 7."
    review = {**_check("s1"), "first": 1, "last": 2}
    out, _, sent = _run(text, [_row(text)], [_choice(last=4)], [review])
    assert sent[-1][1]["questions"][0]["proposed"]["parts"] == [[1, "$N$"], [2, "-west"], [3, "velocity"]]
    assert out[1]["value"] == text[out[1]["start"]:out[1]["end"]] == "$N$ -west"
    out, _, _ = _run(text, [_row(text)], [_choice(last=4)], [{**review, "last": 4}])
    assert len(out) == 1


@pytest.mark.parametrize("occasion,distinct,count", [("", False, 1), ("evening", False, 2), ("", True, 2)])
def test_unit_suffix_on_the_same_reading_is_not_a_new_point(occasion, distinct, count):
    text = "A $N$ -west 7 m."
    rows = [{**_row(text), "unit": "m"},
            {**_row(text, key="f2", value="7 m"), "unit": "m", "conditions": "more detail", "occasion": occasion}]
    choices = [_choice(), {**_choice(), "id": "link-f2-k2"}]
    checks = [_check("s1"), {**_check("s1"), "id": "link-f2-k2", "different_point": distinct}]
    out, ledger, sent = _run(text, rows, choices, checks, proactive=True, decisions=[])
    assert len(out) == len(rows) + count
    if count == 1:
        assert ledger[-1]["corroborates"] == "link-f1-k2"
        assert sent[-1][1]["questions"][1]["same_site"][0][0] == "f1"
