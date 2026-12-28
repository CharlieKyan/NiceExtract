"""Task roles are model judgements. Evidence and projection safety are program checks."""

from copy import deepcopy

import pytest

from niceextract.coverage_roles import revise
from niceextract.errors import InvalidResponseError
from niceextract.observation_sources import source_index


def _row(text, value="7", **extra):
    start = text.index(value)
    row = dict(id="f1", field="level", subject="A", value=value, unit="", conditions="", occasion="",
               refs=["s1"], bindings={"value": ["s1"]}, start=start, end=start + len(value),
               target="", origin="o1", table="", basis="direct")
    return {**row, **extra}


def _answer(decision, key="q1", **extra):
    return {"id": key, "decision": decision, "evidence": ["s1"], "reason": "relative change", **extra}


def _run(text, rows, first, verify=(), *, facts=(), refs=None):
    task = dict(description="Report the level and change for each location.",
                fields={"level": "Absolute signal", "change": "Increment", "place": "Location label"},
                field_types={"level": {"kind": "numeric", "source": "user", "shapes": ["scalar"]}})
    passages = source_index(text) if refs is None else refs
    frozen = dict(task=task, evidence=passages, facts=list(facts))
    calls = []

    def ask(stage, data, schema, prompt):
        assert stage.startswith("roles-")
        assert data["field_types"]["k1"]["source"] == "user"
        assert "decisions" not in data and "prior vote" not in str(data)
        calls.append(data)
        return schema(answers=verify if stage.endswith("-verify") else first)

    original = deepcopy(rows)
    out, checks = revise(frozen, rows, [{"review": "prior vote"}], text, passages, ask)
    assert rows == original
    return out, checks, calls


@pytest.mark.parametrize("basis", ["direct", "expansion", "reread"])
def test_independent_review_can_reassign_a_wrong_column_in_place(basis):
    text = "A went up by 7."
    row = _row(text, basis=basis)
    out, checks, calls = _run(text, [row], [_answer("repair", field="k2")], [_answer("repair")])
    assert out == [dict(row, field="change")]
    assert checks[0]["original"] == row
    assert calls[1]["questions"][0]["alternative"]["field"] == "k2"
    assert "relative change" not in str(calls[1])


@pytest.mark.parametrize(("answers", "status"), [
    ([], "unanswered"),
    ([_answer("wrong"), _answer("wrong")], "unanswered"),
    ([_answer("uncertain")], "disagreement"),
    ([_answer("fits")], "disagreement"),
    ([_answer("outside", reason="")], "missing_reason"),
    ([_answer("wrong", evidence=["s2"])], "missing_evidence"),
    ([_answer("wrong", evidence=["s1", "s99"])], "invalid_citation"),
])
def test_disagreement_missing_or_invalid_proof_cannot_remove(answers, status):
    text = "A rose by 7.\nB stayed constant."
    row = _row(text)
    out, checks, _ = _run(text, [row], [_answer("wrong")], answers)
    assert out == [row]
    assert checks[0]["status"] == status


@pytest.mark.parametrize("link", [{"target": "f1"}, {"paired_reading": "o1"}])
def test_label_supported_in_its_own_right_survives_a_wrong_reading(link):
    text = "At West, A went up by 7."
    main = _row(text)
    descriptor = _row(text, "West", id="f2", field="place", origin="o2", **link)
    out, checks, calls = _run(text, [main, descriptor], [_answer("wrong"), _answer("fits", "q2")],
                              [_answer("wrong")])
    assert [r["id"] for r in out] == ["f2"]
    assert not out[0]["target"] and "paired_reading" not in out[0]
    assert checks[0]["original"] == main
    assert checks[1]["detached_from"] == "f1"
    assert len(calls[1]["questions"]) == 1


def test_ambiguous_dependent_is_not_silently_promoted_to_standalone():
    text = "At West, A went up by 7."
    rows = [_row(text), _row(text, "West", id="f2", field="place", origin="o2", target="f1")]
    out, checks, _ = _run(text, rows, [_answer("wrong"), _answer("uncertain", "q2")], [_answer("wrong")])
    assert out == rows
    assert checks[0]["status"] == "unresolved_dependency"


def test_literal_label_and_qualifier_remain_locatable():
    text = "At North station A reached 7.\nThis was the morning session."
    row = _row(text, "North station", field="place", conditions="A reached 7")
    fix = _answer("repair", label="North", detail="morning session", detail_ref="s2", evidence=["s1", "s2"])
    out, checks, _ = _run(text, [row], [fix], [_answer("repair", evidence=["s1", "s2"])])
    new = out[0]
    assert new["value"] == text[new["start"]:new["end"]] == "North"
    assert new["conditions"] == "A reached 7；morning session"
    assert new["refs"] == ["s1", "s2"]
    assert checks[0]["status"] == "supported"


@pytest.mark.parametrize("repair", [
    {"field": "k99"}, {"label": "Nort"}, {"label": "South"},
    {"detail": "7", "detail_ref": "s1"}, {"detail": "noon", "detail_ref": "s1"},
])
def test_do_not_accept_clipped_sign_or_name_or_invented_repair(repair):
    text = "At North station A reached −7."
    row = _row(text, "North station", field="place")
    out, checks, calls = _run(text, [row], [_answer("repair", **repair)])
    assert out == [row]
    assert checks[0]["status"] == "invalid_repair"
    assert len(calls) == 1


def test_pinned_first_read_span_can_differ_from_display_without_rewriting():
    text = "A reached $7$."
    row = _row(text, start=text.index("$"), end=text.rindex("$") + 1)
    out, _, calls = _run(text, [row], [_answer("fits")], facts=[row])
    assert out == [row]
    assert calls[0]["questions"][0]["source_literal"] == "$7$"
    _, checks, calls = _run(text, [row], [])
    assert checks[0]["status"] == "unlocated_value"
    assert not calls


def test_tampered_evidence_stops_before_sending():
    text = "A reached 7."
    with pytest.raises(InvalidResponseError):
        _run(text, [_row(text)], [], refs=source_index("A reached 9."))


def test_structure_dependency_keeps_both_basis_rows_if_still_needed():
    text = "A rose by 7, B by 6 and C by 9."
    rows = [_row(text), _row(text, "6", id="f2", subject="B"),
            _row(text, "9", id="f3", subject="C", basis="structure", basis_ids=["f1", "f2"])]
    out, checks, _ = _run(text, rows, [_answer("wrong")], [_answer("wrong")])
    assert out == rows
    assert checks[0]["status"] == "unresolved_dependency"


def test_detaching_a_label_requires_citing_the_actual_observation():
    text = "A rose by 7.\nA was at West."
    rows = [_row(text), _row(text, "West", id="f2", field="place", origin="o2", target="f1",
                             refs=["s2"], bindings={"value": ["s2"]})]
    out, checks, _ = _run(text, rows, [_answer("wrong"), _answer("fits", "q2", evidence=["s2"])],
                          [_answer("wrong")])
    assert out == rows
    assert checks[0]["status"] == "unresolved_dependency"


@pytest.mark.parametrize(("field", "value"), [("place", "$North$ station"), ("level", "North station")])
def test_no_partial_formula_or_textual_replacement_in_a_numeric_column(field, value):
    text = f"At {value} A reached 7."
    row = _row(text, value, field=field)
    out, checks, _ = _run(text, [row], [_answer("repair", label="North")], [_answer("repair")])
    assert out == [row]
    assert checks[0]["status"] == "invalid_repair"


def test_reassignment_requires_an_independent_matching_form():
    text = "North reported a change."
    row = _row(text, "North", field="place")
    out, checks, _ = _run(text, [row], [_answer("repair", field="k1")], [_answer("repair", form="text")])
    assert out == [row]
    assert checks[0]["status"] == "invalid_repair"


def test_table_heading_required_even_if_another_sentence_is_cited():
    from niceextract.coverage_roles import _proof

    text = "Prior note.\n\n<table><tr><th>Site</th><th>Level</th></tr><tr><td>A</td><td>7</td></tr></table>"
    from niceextract.coverage_claims import panels
    from niceextract.coverage_roles import Finding
    refs = source_index(text)
    keys = {r["quote"]: k for k, r in refs.items()}
    q = dict(focus=[keys["7"]], required_cells=[keys["Level"], keys["A"]])
    wrong = Finding(**_answer("wrong", evidence=[keys["7"], keys["Prior note."]]))
    assert _proof(wrong, q, refs, panels(text)) == "missing_evidence"


def test_independent_mapping_has_no_old_column_and_requires_verification():
    text = "Station A rose by 7."
    task = {"fields": {"level": "Absolute level", "change": "Increment"}, "description": "Measure each site."}
    passages = source_index(text)
    row = _row(text)
    calls = []

    def ask(key, data, schema, prompt):
        q, = data["questions"]
        calls.append(key)
        if key == "roles-1":
            assert "field" not in q and "related" not in q
            return schema(answers=[_answer("fits", field="k2", form="scalar")])
        assert q["field"] == "k1" and q["alternative"]["field"] == "k2"
        return schema(answers=[_answer("repair", form="scalar")])

    out, _ = revise(dict(task=task, evidence=passages), [row], [], text, passages, ask, blind=True)
    assert out == [dict(row, field="change")] and calls == ["roles-1", "roles-1-verify"]


def test_batched_reviews_cannot_borrow_another_sites_only_witness():
    text = "At A the value was 7.\nBlank\nBlank\nBlank\nAt B in summer it was 10."
    rows = [_row(text), _row(text, value="10", id="f2", subject="B", bindings={"value": ["s5"]}, refs=["s5"])]
    edit = _answer("repair", detail="summer", detail_ref="s5", evidence=["s1", "s5"], form="scalar")
    result, checks, calls = _run(text, rows, [edit], [edit])
    assert result == rows and checks[0]["status"] == "invalid_citation" and len(calls) == 1


@pytest.mark.parametrize(("literal", "form", "second_ref", "expected"), [
    ("low", "text", "s1", "counterevidence"),
    ("low", "range", "s1", "disagreement"),
    ("low", "text", "s99", "disagreement"),
    ("7", "text", "s1", "disagreement"),
    ("ow", "text", "s1", "disagreement"),
])
def test_resolve_requires_consistent_form_and_intact_source(literal, form, second_ref, expected):
    text = "Station A reports a low level compared to −7."
    row = _row(text, "low")
    passages = source_index(text)
    task = dict(description="Reported readings", fields={"level": "Measured level"},
                field_types={"level": {"kind": "numeric", "shapes": ["scalar"], "source": "user"}})

    def ask(key, data, schema, prompt):
        if key.endswith("-resolve"):
            assert all("selection" not in q and "review" not in q for q in data["questions"])
            return schema(answers=[_answer("excluded_form", form=form, ref="s1", literal=literal)])
        ref = second_ref if key.endswith("-verify") else "s1"
        return schema(answers=[_answer("fits", evidence=[ref], form="text")])

    out, checks = revise(dict(task=task, evidence=passages), [row], [], text, passages, ask, resolve=True)
    assert checks[0]["status"] == expected
    assert out == ([] if expected == "counterevidence" else [row])


def test_resolution_cannot_overrule_both_forms_to_remove_a_reading():
    text = "Station A reports 7 for level."
    row = _row(text)
    passages = source_index(text)
    task = dict(description="Reported readings", fields={"level": "Measured level"},
                field_types={"level": {"kind": "numeric", "shapes": ["scalar"], "source": "user"}})

    def ask(key, data, schema, prompt):
        if key.endswith("-resolve"):
            return schema(answers=[_answer("excluded_form", form="text", ref="s1", literal="level")])
        return schema(answers=[_answer("fits" if key.endswith("-verify") else "wrong", form="scalar")])

    out, checks = revise(dict(task=task, evidence=passages), [row], [], text, passages, ask, resolve=True)
    assert out == [row]
    assert checks[0]["resolution_status"] == "unconfirmed_form"
