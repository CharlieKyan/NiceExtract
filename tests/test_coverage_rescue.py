"""Source-bound rescue tests with synthetic prose. No model calls."""

from copy import deepcopy

import pytest

from niceextract.coverage_rescue import revise
from niceextract.errors import InvalidResponseError
from niceextract.observation_sources import source_index


def sample(text, quote, value="15"):
    passages = source_index(text)
    start = text.rindex(quote)
    evidence = {**passages, "e1": dict(start=start, end=start + len(quote), quote=quote)}
    fact = dict(id="f1", field="arbitrary", subject="all", conditions="unverified", table="", scope="",
                value=value, unit="", start=None, end=None, issues=["source_review", "unlocated_value"],
                refs=["e1"], bindings={"value": ["e1"]})
    task = dict(description="Study sites", fields={"arbitrary": "sampling depth"},
                field_types={"arbitrary": {"kind": "numeric", "shapes": ["scalar"], "source": "user"}})
    return dict(facts=[fact], task=task, evidence=evidence), [], [], text, passages


def selected(**kwargs):
    return dict({"id": "f1", "scope": "shared", "option": "v1", "conditions": "winter",
                 "evidence": ["s1"]}, **kwargs)


def confirmed(**kwargs):
    return dict({"id": "rescue-f1", "decision": "yes", "form": "scalar", "evidence": ["s1"], "participation": [],
                 "reason": "Winter depth for every site"}, **kwargs)


def replies(first, second=None):
    def respond(stage, data, schema, prompt):
        assert stage.startswith("rescue-")
        assert data["field_types"]["k1"]["source"] == "user"
        if stage == "rescue-locate-1-1":
            return schema(answers=[first])
        assert second and stage == "rescue-check-1-1"
        return schema(answers=[second])
    return respond


def test_shared_math_stays_internal_and_original_coordinates_survive():
    formula = r"$1 5 ~ \mathrm { c m }$"
    text = f"Pilot {formula}.\nWinter sampling at both sites used {formula}."
    source = sample(text, formula)
    original = deepcopy(source)

    def ask(stage, data, schema, prompt):
        if stage == "rescue-locate-1-1":
            assert data["questions"]["f1"]["options"] == {"v1": ["s2", formula]}
            return schema(answers=[selected(evidence=["s2"])])
        assert "hint" not in data["questions"]["rescue-f1"]
        return schema(answers=[confirmed(evidence=["s2"])])

    rows, checks = revise(*source, ask)
    assert source == original and rows == []
    assert checks[0]["status"] == "shared_parent"
    parent = checks[0]["candidate"]
    assert parent["value"] == formula and parent["unit"] == ""
    assert parent["bindings"]["value"] == ["s2"]
    assert parent["start"] == text.rindex(formula)


def test_condition_is_independently_rebuilt_from_the_actual_caption():
    text = "Fig. A. In winter, East was sampled at 15 cm."
    source = sample(text, "15")
    fact = source[0]["facts"][0]
    fact.update(start=text.index("15"), end=text.index("15") + 2, issues=["source_review"])
    subject = dict(parts=[dict(text="East", ref="s1")], proof=["s1"])
    first = selected(scope="individual", subject=subject, unit="cm", unit_ref="s1")
    ask = replies(first, confirmed(participation=["s1"]))
    rows, checks = revise(*source, ask)
    assert checks[0]["status"] == "supported"
    assert [(r["subject"], r["value"], r["unit"], r["conditions"]) for r in rows] == [
        ("East", "15", "cm", "winter")]
    source[1].extend(rows)
    unchanged, checks = revise(*source, ask)
    assert unchanged == rows and checks[0]["status"] == "covered"


@pytest.mark.parametrize("text", ["Depth −15 cm.", "Depth 115 cm.", "Depth 0.15 cm.", "Depth 15–20 cm."])
def test_partial_values_are_not_options(text):
    rows, checks = revise(*sample(text, "15"), replies(selected()))
    assert not rows and checks[0]["status"] == "unlocated_value"


def test_neighboring_value_cannot_replace_the_cited_one():
    first = selected(option="", literal={"ref": "s1", "text": "21"})
    rows, checks = revise(*sample("Winter 15 cm, summer 21 cm.", "15"), replies(first))
    assert not rows and checks[0]["status"] == "unlocated_value"


@pytest.mark.parametrize(("review", "expected"), [
    (confirmed(decision="no"), "rejected"),
    (confirmed(decision="uncertain"), "unresolved"),
    (confirmed(evidence=["s9"]), "invalid_citation"),
    (confirmed(evidence=[]), "missing_evidence"),
    (confirmed(decision="duplicate", duplicate_id="absent"), "unproven_scope"),
])
def test_rejected_or_incomplete_answer_does_not_release_a_parent(review, expected):
    rows, checks = revise(*sample("Winter depth 15 cm.", "15"), replies(selected(), review))
    assert not rows and checks[0]["status"] == expected


@pytest.mark.parametrize(("proof", "status"), [(False, "unconfirmed_subject"), (True, "shared_parent")])
def test_only_a_verified_literal_name_can_use_a_formula_component(proof, status):
    label = r"P\mathrm{X}_{4}"
    formula = "$X / " + label + "$"
    source = sample("Both trials used " + formula + ".", formula, value="PX4")
    task = source[0]["task"]
    task["fields"]["arbitrary"] = "reference material in the denominator"
    task["field_types"]["arbitrary"].update(kind="text", shapes=[])
    first = selected(option="", literal={"ref": "s1", "text": label}, literal_name=True)
    rows, checks = revise(*source, replies(first, confirmed(literal_name=proof, form="text")))
    assert not rows and checks[0]["status"] == status
    assert checks[0]["candidate"]["value"] == label


def test_only_missing_answers_are_retried():
    source = sample("Winter trial at 15 cm.", "15")
    source[0]["facts"].append(dict(source[0]["facts"][0], id="f2"))
    calls = []

    def ask(stage, data, schema, prompt):
        calls.append(list(data["questions"]))
        return schema(answers=[selected(scope="uncertain")] if len(calls) == 1 else [])

    rows, checks = revise(*source, ask)
    assert calls == [["f1", "f2"], ["f2"]]
    assert not rows and [c["status"] for c in checks] == ["insufficient", "unanswered"]


def test_no_guess_for_a_missing_citation_and_no_forged_quote():
    source = sample("Winter 15 cm.", "15")
    frozen = source[0]
    frozen["facts"][0]["bindings"] = {"context": ["e1"]}
    rows, checks = revise(*source, None)
    assert not rows and checks[0]["status"] == "unavailable_evidence"
    frozen["facts"][0]["bindings"] = {"value": ["e1"]}
    frozen["evidence"]["e1"]["quote"] = "51"
    with pytest.raises(InvalidResponseError):
        revise(*source, None)


@pytest.mark.parametrize(("text", "unit"), [("15 cm.", "km"), ("15 cm and 21 cm.", "cm")])
def test_separate_unit_requires_one_matching_source_span(text, unit):
    rows, checks = revise(*sample(text, "15"), replies(selected(unit=unit, unit_ref="s1")))
    assert not rows and checks[0]["status"] == "unlocated_unit"


@pytest.mark.parametrize(("text", "quote", "literal"), [
    ("Depth $15$.", "$15$", "$15"), ("Depth $15$.", "$15$", "15$"),
    ("Depth 15 cm, summer 21 cm.", "15", "15 cm, summer 21 cm"),
])
def test_literal_cannot_bridge_values_or_cut_math(text, quote, literal):
    rows, checks = revise(*sample(text, quote), replies(selected(option="", literal={"ref": "s1", "text": literal})))
    assert not rows and checks[0]["status"] in ("unlocated_value", "unlocated_formula")


def test_user_type_blocks_verified_incompatible_form():
    rows, checks = revise(*sample("Depth 15.", "15"), replies(selected(), confirmed(form="text")))
    assert not rows and checks[0]["status"] == "unconfirmed_form"
