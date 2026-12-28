"""Synthetic counterfactuals for independent evidence, role and application checks."""

import pytest

from niceextract.coverage_review import Gap, Gaps, LedgerEntry, _evaluate
from niceextract.errors import InvalidResponseError
from niceextract.observation_grounding import Assessments, Choices, Readings, read_occurrences
from niceextract.observation_sources import source_index


def proposal(*names, value="8 ms", relation="individual", source="s1", proof=None):
    members = [dict(parts=[dict(text=p, ref=source) for p in parts], proof=proof or [source])
               for parts in names]
    return Gap(parent="p", field="k1", members=members, relation=relation, conditions="prior hypothesis",
               value=dict(ref="s1", text=value), support=[])


def evaluate(text, claim, *, facts=None, choice=None, answer=None, corrupt=None, alignment=None):
    refs = source_index(text)
    task = dict(fields={"requested": "duration", "alternative": "reference value"},
                description="test task with description")
    calls = []

    def ask(key, data, schema, prompt):
        if schema is Gaps:
            return schema(claims=[])
        calls.append((key, data))
        replies = []
        for q in data["questions"]:
            if schema is Readings:
                link = dict(subjects=["A"], role="measured system", extent="direct", evidence=["s1"],
                            witness="s1", quote=text, reason="direct observation")
                fact = {**link, **(facts or {})}
                if key.startswith("ground-read-align-") and alignment:
                    fact.update(alignment)
                reply = dict(meaning="time measured", limits="this run", links=[fact])
            elif schema is Choices:
                reply = dict(fields=["k1"] if choice is None else choice, reason="the stated duration")
            else:
                reply = dict(decision="fits", applicability="exact", level="individual", evidence=["s1"],
                             participation=["s1"], reason="measured here")
                reply.update(answer or {})
            replies.append(dict(id=q["id"], **reply))
        return schema(answers=replies * 2 if corrupt == schema else replies)

    parents = {"p": LedgerEntry(field_name="requested", sources=list(refs))}
    rows, items = _evaluate(task, [(claim, refs, {"p"})], parents, [], [], refs, text, ask, grounded=True)
    return rows, items, calls


def test_common_reading_and_field_selection_receive_no_old_answer():
    text = "A and B measured 8 ms. C withdrew."
    claim = proposal(["A"], ["B"], ["C"], relation="shared")
    rows, items, calls = evaluate(text, claim, facts={"subjects": ["A", "B"], "extent": "shared"})
    assert [r["subject"] for r in rows] == ["A", "B"]
    assert items[-1]["status"] == "unconfirmed_subject"
    assert [key for key, _ in calls] == ["ground-read-1", "ground-map-field-1", "ground-map-1"]
    read, choose, decide = [data for _, data in calls]
    assert set(read) == {"questions", "evidence"}
    assert read["questions"] == choose["questions"] == [
        dict(id="q1", ref="s1", offset=text.index("8"), text="8 ms", context=["s1"])]
    assert choose["fields"]["k1"] == ["requested", "duration"]
    assert len(decide["questions"]) == 2
    assert all(row["value"] == text[row["start"]:row["end"]] for row in rows)


@pytest.mark.parametrize("choices,status", [
    (["k2"], "misassigned"), ([], "outside_task"), (["k1", "fake"], "invalid_field")])
def test_wrong_role_or_unknown_field_is_retained_without_a_release_question(choices, status):
    rows, items, calls = evaluate("A has a reference of 8 ms.", proposal(["A"]), choice=choices)
    assert not rows and items[0]["status"] == status and len(calls) == 2
    assert items[0]["candidate"]["value"] == "8 ms"


@pytest.mark.parametrize("change,status", [
    ({"evidence": ["s7"]}, "invalid_citation"), ({"applicability": "group_only"}, "unproven_scope"),
    ({"participation": []}, "missing_participation"), ({"decision": "conflict"}, "conflicting_basis"),
    ({"decision": "uncertain"}, "unresolved"), ({"decision": "duplicate"}, "covered")])
def test_final_proof_does_not_override_an_explicit_doubt(change, status):
    rows, items, _ = evaluate("A takes 8 ms.", proposal(["A"]), answer=change)
    assert not rows and items[0]["status"] == status


def test_membership_is_not_participation_even_with_a_shared_value():
    text = "A was listed. The group mean was 8 ms."
    assert not evaluate(text, proposal(["A"]), facts=dict(extent="collective"))[0]
    assert not evaluate(text, proposal(["A"]), facts=dict(extent="unknown"))[0]
    assert not evaluate(text, proposal(relation="document"), facts=dict(extent="collective"))[0]
    rows, _, _ = evaluate("The overall mean was 8 ms.", proposal(relation="aggregate"),
                          facts=dict(extent="collective", subjects=[]), answer=dict(level="aggregate"))
    assert rows[0]["scope"] == "aggregate"


def test_incomplete_identifier_and_purely_printed_wrapper_have_different_evidence():
    text = "Sector-xF (x = 2) had duration 8 ms."
    facts = dict(subjects=["Sector-2F"])
    assert not evaluate(text, proposal(["Sector-", "2"]), facts=facts)[0]
    rows, _, _ = evaluate(text, proposal(["Sector-", "2", "F"]), facts=facts)
    assert rows[0]["subject"] == "Sector-2F"
    facts = dict(subjects=[r"$\mathrm{A}$"])
    assert not evaluate("A measured 8 ms.", proposal(["A"]), facts=facts)[0]
    rows, _, _ = evaluate(r"$\mathrm{A}$ measured 8 ms.", proposal(["A"]), facts=facts)
    assert rows[0]["subject"] == "A"


def test_participation_quote_cannot_be_borrowed_from_another_point_or_invented():
    text = "A measured 8 ms. B measured 6 ms."
    for quote in ("B measured 6 ms.", "B measured 8 ms.", "measured", ""):
        assert not evaluate(text, proposal(["B"]), facts=dict(subjects=["B"], quote=quote))[0]
    facts = dict(quote="A completed run R.")
    text = "A completed run R. The duration of R was 8 ms."
    assert not evaluate(text, proposal(["A"]), facts=facts)[0]
    assert evaluate(text, proposal(["A"]), facts=facts, answer=dict(bridge="duration of R was 8 ms"))[0]


def test_another_passage_cannot_replace_the_original_participation_requirement():
    text = "X planned 8 ms.\nB withdrew.\nC measured 7 ms."
    refs = ["s1", "s2", "s3"]
    claim = proposal(["B"], source="s2")
    link = dict(subjects=["B"], witness="s3", quote="C measured 7 ms.", evidence=refs)
    rows, _, _ = evaluate(text, claim, facts=link, answer=dict(evidence=refs, participation=["s3"]))
    assert not rows


def test_repeated_piece_needs_two_locations_inside_the_actual_witnesses():
    text = "Q measured 8 ms. Q measured 6 ms."
    facts = dict(subjects=["QQ"], quote="Q measured 8 ms.")
    assert not evaluate(text, proposal(["Q", "Q"]), facts=facts)[0]
    text = "R Q R measured 8 ms. Q measured 6 ms."
    facts = dict(subjects=["QQR"], quote="R Q R measured 8 ms.")
    assert not evaluate(text, proposal(["Q", "Q", "R"]), facts=facts)[0]


def test_repeated_expression_has_the_original_neighboring_text_without_old_labels():
    text = "A waited 8 ms. B waited 8 ms."
    claim = proposal(["B"])
    claim.value.within = "B waited 8 ms."
    rows, _, calls = evaluate(text, claim, facts=dict(subjects=["B"], quote="B waited 8 ms."))
    assert rows[0]["start"] == text.rindex("8")
    for _, data in calls[:2]:
        question, = data["questions"]
        assert question["immediately_before"] == "A waited 8 ms. B waited "
        assert question["immediately_after"] == "."


@pytest.mark.parametrize("extent", ["paired", "exception"])
def test_shared_proposal_conflicting_with_independent_pairing_is_held(extent):
    text = "A and B measured 8 ms and 6 ms respectively."
    rows, items, calls = evaluate(text, proposal(["A"], ["B"], relation="shared"),
                                  facts=dict(subjects=["A", "B"], extent=extent))
    assert not rows and len(calls) == 2
    assert all(item["status"] == "unproven_scope" for item in items)


def test_direct_comparison_can_name_an_individual():
    rows, _, _ = evaluate("A improved against B.", proposal(["A"], value="improved", relation="comparison"),
                          answer=dict(level="comparison"))
    assert rows[0]["subject"] == "A" and rows[0]["scope"] == "comparison"


def test_group_label_cannot_be_approved_as_an_individual_by_a_positive_answer():
    rows, items, _ = evaluate("Several tools took 8 ms.", proposal(["Several tools"]),
                              facts=dict(subjects=["Several tools"]), answer=dict(level="group"))
    assert not rows and items[0]["status"] == "unproven_scope"


def test_retrieve_one_original_clause_once_for_multiple_names_without_rewriting():
    text = r"A and B measured $8\mathrm{ms}$."
    proposal_ = proposal(["A"], ["B"], value=r"$8\mathrm{ms}$", relation="shared")
    facts = dict(subjects=["A", "B"], extent="shared", quote="A and B measured 8 ms.")
    rows, items, calls = evaluate(text, proposal_, facts=facts, alignment=dict(quote=text))
    assert [r["subject"] for r in rows] == ["A", "B"]
    assert [key for key, _ in calls] == ["ground-read-1", "ground-map-field-1",
                                         "ground-read-align-1", "ground-map-1"]
    assert calls[0][1] == calls[2][1]
    assert items[0]["reading"]["links"][0]["quote"] == facts["quote"]
    assert items[1]["alignment"]["links"][0]["quote"] == text
    assert not evaluate(text, proposal_, facts=facts)[0]


@pytest.mark.parametrize("stage", [Readings, Choices, Assessments])
def test_duplicate_answers_are_a_run_error(stage):
    with pytest.raises(InvalidResponseError, match="duplicate"):
        evaluate("A measured 8 ms.", proposal(["A"]), corrupt=stage)


def test_any_reading_origin_requires_an_exact_original_span_before_model_calls():
    row = dict(start=0, end=1, value="Z", bindings=dict(value=["s1"]))
    with pytest.raises(InvalidResponseError, match="source occurrence"):
        list(read_occurrences([row], [["s1"]], source_index("A"), None, {}))
