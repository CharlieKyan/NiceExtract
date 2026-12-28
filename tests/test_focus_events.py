"""Independent checks for the focused event path, using synthetic surveys."""
import pytest

from niceextract.coverage_events import revise
from niceextract.observation_sources import source_index


def _survey():
    text = ("A and B used 12 in March.\nSecond visit in May.\nA and B used 17 in May.\n"
            "A report followed.\nUnrelated locations.\nUnrelated work.")
    passages = source_index(text)
    rows = []
    for ref, value, occasion in [("s1", "12", "March"), ("s3", "17", "May")]:
        start = text.index(value)
        rows.append(dict(id=ref, field="depth", subject="A", value=value, unit="", conditions="",
                         table="", occasion=occasion, start=start, end=start + len(value), refs=[ref],
                         basis="direct", origin=ref, bindings=dict(entity=[ref], value=[ref], unit=[]),
                         scope="individual", issues=[], target=""))
    frozen = dict(task=dict(description="Per site and visit", fields={"depth": "Survey depth"}),
                  facts=rows, evidence=passages)
    return frozen, rows, [dict(status="unresolved", member="B")], text, passages


def _plan(data, schema):
    b = next(k for k, v in data["names_seen"].items() if v[0] == "B")
    return schema(events=[dict(occasion=name, settings=[p], names=[b])
                          for p, name in zip(data["settings"], ["March", "May"], strict=True)], other=[])


def _membership(member, setting):
    return dict(id=member, applies=[setting], participation=["s1" if setting == "p1" else "s3"],
                excluded=[], unknown=[], exception=[])


def _confirm(key, q, **extra):
    return dict(id=key, decision="yes", participation=q["attendance"], evidence=q["required"],
                reason="Confirmed at this visit.", **extra)


def test_merge_repeated_site_with_separate_visits_and_retry_only_the_omission():
    calls = []

    def ask(key, data, schema, prompt):
        calls.append(key)
        if key.startswith("events-plan"):
            return _plan(data, schema)
        questions = data["questions"]
        if key == "events-members-apply-1-1":
            assert [(q["occasion"], q["assigned"]) for q in questions.values()] == [
                ("March", ["p1"]), ("May", ["p2"])]
            return schema(answers=[_membership("m1", "p1")])
        if key == "events-members-apply-1-2":
            assert list(questions) == ["m2"]
            return schema(answers=[_membership("m2", "p2")])
        assert "s6" not in data["evidence"]
        assert [q["source"] for q in questions.values()] == [[["A"], "March"], [["A"], "May"]]
        return schema(answers=[_confirm(k, q, relation="shared") for k, q in questions.items()])

    rows, _ = revise(*_survey(), ask, compact=True)
    assert [(r["value"], r["occasion"]) for r in rows if r["subject"] == "B"] == [
        ("12", "March"), ("17", "May")]
    assert calls == ["events-plan-1", "events-members-apply-1-1",
                     "events-members-apply-1-2", "events-check-1-1"]


@pytest.mark.parametrize("relation", ["comparison", "context", "unknown", "result", None])
def test_yes_cannot_propagate_a_nonshared_property_or_borrow_another_questions_evidence(relation):
    def ask(key, data, schema, prompt):
        if key.startswith("events-plan"):
            return _plan(data, schema)
        if key.startswith("events-members"):
            return schema(answers=[_membership("m1", "p1"), _membership("m2", "p2")])
        (first, a), (second, b) = data["questions"].items()
        assert "s3" in data["evidence"] and "s3" not in a["sources"]
        borrowed = _confirm(first, a, relation="shared")
        borrowed["evidence"] = [*borrowed["evidence"], "s3"]
        return schema(answers=[borrowed, _confirm(second, b, **({"relation": relation} if relation else {}))])

    rows, checks = revise(*_survey(), ask, compact=True)
    assert [row["subject"] for row in rows] == ["A", "A"]
    assert [d["status"] for d in checks if d.get("candidate")] == ["invalid_citation", "unproven_scope"]


@pytest.mark.parametrize("cite", [False, True])
def test_frozen_condition_must_be_located_cited_and_passed_to_the_new_member(cite):
    frozen, rows, hints, text, passages = _survey()
    rows = rows[:1]
    rows[0]["bindings"]["conditions"] = ["e30"]
    rows[0]["refs"].append("e30")
    # The field excerpt has its own frozen ID; only the indexed passage is citable.
    text += "\nThe March observations refer only to the morning."
    passages = source_index(text)
    rows[0]["conditions"] = "March, morning only"
    start = text.index("morning")
    frozen["evidence"] = dict(passages, e30=dict(start=start, end=start + 7, quote="morning"))

    def ask(key, data, schema, prompt):
        if key.startswith("events-plan"):
            b = next(k for k, v in data["names_seen"].items() if v[0] == "B")
            return schema(events=[dict(occasion="March", settings=["p1"], names=[b])], other=[])
        if key.startswith("events-members"):
            return schema(answers=[_membership("m1", "p1")])
        qid, question = next(iter(data["questions"].items()))
        assert "s7" in question["required"]
        assert data["evidence"]["s7"] == passages["s7"]["quote"]
        if key.endswith("-1"):
            assert prompt.count('"relation":"shared","decision":"yes"') == 1
            return schema(answers=[])
        assert prompt.count('"relation":"shared","decision":"yes"') == 2
        answer = _confirm(qid, question, relation="shared")
        if not cite:
            answer["evidence"] = ["s1"]
        return schema(answers=[answer])

    out, checks = revise(frozen, rows, hints, text, passages, ask, compact=True)
    if cite:
        assert out[-1]["subject"] == "B"
        assert out[-1]["conditions"] == "March, morning only"
        assert out[-1]["bindings"]["conditions"] == ["s7"] and "s7" in out[-1]["refs"]
    else:
        assert out == rows
        assert checks[-1]["status"] == "missing_evidence"


def test_one_unlocated_bound_qualifier_prevents_assignment_even_if_another_is_known():
    frozen, rows, hints, text, passages = _survey()
    rows[0]["bindings"]["conditions"] = ["s1", "missing"]
    rows[0]["conditions"] = "March, morning only"
    out, checks = revise(frozen, rows[:1], hints, text, passages, pytest.fail, compact=True)
    assert out == rows[:1]
    assert checks[0]["status"] == "unlocated_condition"


def test_missing_attendance_is_rechecked_only_for_that_member():
    def ask(key, data, schema, prompt):
        if key.startswith("events-plan"):
            return _plan(data, schema)
        if key.startswith("events-members"):
            return schema(answers=[_membership("m1", "p1"), _membership("m2", "p2")])
        answers = [_confirm(k, q, relation="shared") for k, q in data["questions"].items()]
        if key.endswith("-1"):
            assert len(answers) == 2
            answers[0]["participation"] = []
        else:
            assert len(answers) == 1 and answers[0]["participation"] == ["s1"]
        return schema(answers=answers)

    rows, checks = revise(*_survey(), ask, compact=True)
    assert [r["value"] for r in rows if r["subject"] == "B"] == ["12", "17"]
    repeated, = [c for c in checks if "incomplete_review" in c]
    assert repeated["incomplete_review"]["participation"] == []
    assert repeated["review"]["participation"] == ["s1"]


def test_omitting_unrelated_passages_cannot_create_a_fictitious_neighbor():
    frozen, rows, hints, text, _ = _survey()
    text = "\n".join([text.splitlines()[0], "x", "x", "x", "The two sites attended.",
                      *["x"] * 5, "Prior work.", "x", "x", "x", text.splitlines()[2]])
    passages = source_index(text)
    frozen["evidence"] = passages
    rows[1].update(start=text.index("17"), end=text.index("17") + 2, refs=["s15"],
                   bindings=dict(entity=["s15"], value=["s15"], unit=[]))

    def ask(key, data, schema, prompt):
        if key.startswith("events-plan"):
            assert "s5" in data["evidence"] and "s6" not in data["evidence"] and "s11" in data["evidence"]
            return _plan(data, schema)
        if key.startswith("events-members"):
            return schema(answers=[dict(_membership("m1", "p1"), participation=["s5"]),
                                   dict(_membership("m2", "p2"), participation=["s15"])])
        question = next(iter(data["questions"].values()))
        assert "s5" in question["sources"] and "s11" not in question["sources"]
        return schema(answers=[_confirm(k, q, relation="shared") for k, q in data["questions"].items()])

    revise(frozen, rows, hints, text, passages, ask, compact=True)
