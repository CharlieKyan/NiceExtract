"""End-to-end projection tests with hand-authored, synthetic evidence."""
import pytest

from niceextract.bridge import _row
from niceextract.coverage_roles import revise
from niceextract.errors import ConfigurationError, InvalidResponseError
from niceextract.observation_draft import validate_refinements
from niceextract.observation_sources import source_index


def run(issue, verdict=None, *, value="lower", refs=None, edit=None, form="text", second_form="text", rules=None,
        uses=("other_side", "other_side"), kind="text", source="user"):
    text = "Site A was lower than B during winter. East bay had higher waves."
    start = text.index(value)
    row = dict(id="f1", field="feature", subject="A", value=value, unit="", conditions="", occasion="",
               refs=["s1"], bindings={"value": ["s1"]}, start=start, end=start + len(value),
               target="", origin="o1", table="", basis="direct", scope="")
    task = dict(description="Compare sites.", fields={"feature": "Advantages explicitly attributed to the site"},
                field_types={"feature": {"kind": kind, "source": source, "shapes": []}})
    passages = source_index(text)
    calls = []

    def ask(key, data, schema, prompt):
        calls.append(key)
        assert data["fields"]["k1"][1] == task["fields"]["feature"]
        if key == "roles-criteria":
            assert set(data) == {"task", "fields", "field_types"}
            return schema(criteria=rules)
        if rules is not None:
            assert data["criteria"]["k1"]["requirement"] == "Which site is preferred?"
        extra = {} if rules is None else {"use": uses[int(key.endswith("verify"))]}
        assert "selection" not in data["questions"][0]
        if key.endswith("verify"):
            return schema(answers=[dict(id="q1", decision=verdict, actual="B had higher values",
                                        evidence=refs or ["s1"], form=second_form, **extra)])
        return schema(answers=[dict(id="q1", actual="Relative ranking of A and B", issue=issue, form=form,
                                    evidence=["s1"], **extra, **(edit or {}))])

    out, checks = revise(dict(task=task, evidence=passages), [row], [], text, passages, ask,
                         align=rules is None, purpose=rules is not None)
    return row, out, checks[0], calls


RULE = dict(field="k1", expected="winner", requirement="Which site is preferred?", distinction="", preserve="context")


def test_two_positive_trend_readings_conflict_with_explicit_numeric_requirement():
    row, out, item, _ = run("match", "original", rules=[RULE], uses=("trend", "trend"), kind="numeric")
    assert not out and item["type_conflict"] and item["original"] == row


@pytest.mark.parametrize("source,second", [("model", "trend"), ("user", "other")])
def test_advisory_type_or_one_classification_cannot_override_the_claim(source, second):
    row, out, _, _ = run("match", "original", rules=[RULE], uses=("trend", second), kind="numeric", source=source)
    assert out == [row]


def test_written_quantity_cannot_be_removed_as_a_trend_when_review_disagrees():
    row, out, item, _ = run("match", "contradicted", rules=[RULE], uses=("trend", "other"), kind="numeric")
    assert out == [row] and item["status"] == "unconfirmed_form"


@pytest.mark.parametrize("rules", [[], [RULE, RULE], [dict(RULE, field="k2")], [dict(RULE, requirement=" ")]])
def test_partial_or_ambiguous_task_guidance_fails(rules):
    with pytest.raises(InvalidResponseError):
        run("match", rules=rules)


def test_guidance_reused_but_not_sufficient_for_a_change():
    row, out, item, calls = run("direction", "unclear", rules=[RULE])
    assert calls == ["roles-criteria", "roles-align-1", "roles-align-1-verify"]
    assert out == [row] and item["status"] == "disagreement"


def test_comparison_must_not_be_reduced_to_a_name():
    row, out, item, _ = run("attribute", "alternative", rules=[RULE], value="East bay had higher waves",
                            edit={"label": "East bay"}, uses=("other", "other"))
    assert out == [row] and item["status"] == "invalid_repair"


def test_no_second_vote_without_a_dispute():
    row, out, item, calls = run("match")
    assert calls == ["roles-align-1"]
    assert out == [row] and item["status"] == "confirmed"


def test_unknown_form_cannot_establish_independent_support():
    row, out, item, _ = run("match", form="unknown")
    assert out == [row] and item["status"] == "unconfirmed_form"


def test_accepted_condition_has_explicit_delivery_evidence():
    row, out, item, _ = run("missing", "alternative", edit={"detail": "winter", "detail_ref": "s1"})
    assert item["status"] == "supported" and "conditions" not in row["bindings"]
    text = "Site A was lower than B during winter. East bay had higher waves."
    delivered = _row(text, ["feature"], out[0], source_index(text))
    assert delivered["conditions"] == "winter"
    assert "conditions" in delivered["evidence"][0]["roles"]


def test_verified_reversal_is_retired_with_original_available():
    row, out, item, calls = run("direction", "contradicted")
    assert not out and item["original"] == row
    assert item["status"] == "counterevidence" and len(calls) == 2


@pytest.mark.parametrize("verdict", ["original", "unclear", "alternative"])
def test_disagreement_retains_original(verdict):
    row, out, item, _ = run("owner", verdict)
    assert out == [row] and item["status"] == "disagreement"


def test_wrong_citation_cannot_retire():
    row, out, item, _ = run("owner", "contradicted", refs=["s100"])
    assert out == [row] and item["status"] == "invalid_citation"


def test_text_type_is_not_a_scientific_decision():
    row, out, item, _ = run("form", "contradicted")
    assert out == [row] and item["status"] == "unconfirmed_form"


def test_supported_phrase_has_to_match_original_span():
    row, out, item, _ = run("attribute", "alternative", value="East bay had higher waves", edit={"label": "East bay"})
    assert out[0]["value"] == "East bay" and out[0]["start"] == row["start"]
    assert item["original"] == row and out[0]["end"] == row["start"] + 8


@pytest.mark.parametrize("options", [("roles", "align"), ("interpret", "align"), ("align", "resolve"),
                                     ("events", "focus_events"), ("align", "purpose"), ("roles", "purpose")])
def test_exclusive_modes(options):
    with pytest.raises(ConfigurationError):
        validate_refinements(options)


@pytest.mark.parametrize("detail,status", [
    ("spring", "supported"), ("winter", "table_scope"), ("indoors", "supported"),
])
def test_table_condition_must_apply_to_the_reading(detail, status):
    text = ("| Site | Reading | Season |\n|---|---|---|\n| A | 10 | spring |\n| B | 20 | winter |\n\n"
            "Both sites were measured indoors.")
    passages = source_index(text)
    ref = next(k for k, span in passages.items() if detail in span["quote"])
    row = dict(id="f1", subject="A", field="reading", value="10", unit="", conditions="", occasion="",
               start=text.index("10"), end=text.index("10") + 2, table=passages["s5"]["table"],
               refs=["s2", "s4", "s5"], bindings={"headers": ["s2"], "entity": ["s4"], "value": ["s5"]})
    task = dict(description="Record conditions per site.", fields={"reading": "Site reading"})

    def ask(key, data, schema, prompt):
        vote = dict(id="q1", actual=f"A measured 10 in {detail}", form="scalar", evidence=[*row["refs"], ref])
        if key.endswith("verify"):
            return schema(answers=[dict(vote, decision="alternative")])
        return schema(answers=[dict(vote, issue="missing", detail=detail, detail_ref=ref)])

    out, checks = revise(dict(task=task, evidence=passages), [row], [], text, passages, ask, align=True)
    assert checks[0]["status"] == status
    if status == "table_scope":
        assert out == [row] and out[0]["conditions"] == ""
    else:
        assert out[0]["conditions"] == detail and out[0]["bindings"]["conditions"] == [ref]
