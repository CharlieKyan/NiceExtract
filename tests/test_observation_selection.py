"""Original-span selection remains subject to independent reading and final review."""

import pytest

from niceextract.coverage_review import Gap, LedgerEntry, _evaluate
from niceextract.observation_grounding import Assessments, Choices, Readings
from niceextract.observation_selection import HeaderChecks, Selections
from niceextract.observation_sources import source_index


RAW = r"$4 \times 10 ^ { - 3 } \mu \mathrm { s }$"
REPRINT = r"$4 \times 10 ^ { - 3 } { \mu } \mathrm { s }$"
TABLE = "| North speed/m/s | Loss ratio |\n|---|---|\n| 12 | 12 |"


def evaluate(text, value, *, unit="", value_ref="s1", option="v1", kind=None, verdict="fits",
             header_role="separator"):
    refs = source_index(text)
    proof = ["s1", value_ref] if unit else ["s1"]
    member = dict(parts=[dict(text="North", ref=value_ref)], proof=proof)
    claim = Gap(parent="parent", field="k1", relation="individual", members=[member],
                value=dict(ref=value_ref, text=value), unit=unit, unit_ref="s1" if unit else "",
                conditions="", support=proof)
    task = dict(fields={"reading": "speed" if unit else "delay"}, description="Report per station")
    calls = []

    def ask(key, data, schema, prompt):
        question, = data["questions"]
        calls.append((schema, question))
        if schema is HeaderChecks:
            assert not {"proposed", "unit", "options", "member"}.intersection(question)
            answer = dict(role=header_role, reason="Independent reading of the header.")
        elif schema is Selections:
            answer = dict(kind=kind or ("header_unit" if unit else "same_expression"),
                          option=option, reason="Selected from source.")
        elif schema is Readings:
            link = dict(subjects=["North"], role="station", extent="direct", evidence=proof,
                        witness="s1", quote=refs["s1"]["quote"], reason="The station is named.")
            answer = dict(links=[link], meaning="station reading", limits="current observation")
        elif schema is Choices:
            answer = dict(fields=["k1"], reason="Explicit station reading.")
        else:
            assert schema is Assessments
            answer = dict(decision=verdict, applicability="exact", level="individual",
                          evidence=proof, participation=proof, reason="Final independent review.")
        return schema(answers=[dict(id=question["id"], **answer)])

    parents = {"parent": LedgerEntry(field_name="reading", sources=proof)}
    rows, items = _evaluate(task, [(claim, refs, {"parent"})], parents,
                            [], [], refs, text, ask, grounded=True, reconcile=True)
    return rows, items, calls


def test_whole_formula_picked_verbatim_and_initial_failed_quote_retained():
    text = f"北区 North measured {RAW}. South measured $4$."
    rows, items, calls = evaluate(text, REPRINT)
    assert [schema for schema, _ in calls] == [Selections, Readings, Choices, Assessments]
    assert items[0]["status"] == "unlocated_value"
    assert items[0]["proposed"]["value"]["text"] == REPRINT
    row, = rows
    assert row["value"] == calls[1][1]["text"] == text[row["start"]:row["end"]] == RAW
    assert row["start"] == text.index(RAW)
    assert row["subject"] == "North"


@pytest.mark.parametrize("source,proposal", [
    (RAW, REPRINT.replace("- 3", "3")),
    (RAW, REPRINT.replace("- 3", "- 2")),
    (RAW, REPRINT.replace("4", "5")),
    (RAW, REPRINT.replace(r"\mu", "m")),
    (r"$10^{23}$", r"$10^{2}3$"),
])
def test_changed_quantity_never_offered_as_a_typesetting_fix(source, proposal):
    rows, items, calls = evaluate(f"North measured {source}.", proposal)
    assert not rows and not calls
    assert items[0]["status"] == "unlocated_value"


def test_repeated_formula_without_context_is_not_resolved_by_source_order():
    rows, _, calls = evaluate(f"North measured {RAW}. South measured {RAW}.", REPRINT)
    assert not rows and not calls


@pytest.mark.parametrize("choice", [dict(option="unknown"), dict(kind="header_unit"),
                                    dict(kind="unresolved", option="")])
def test_invalid_selections_and_abstentions_do_not_trigger_review(choice):
    rows, items, calls = evaluate(f"North measured {RAW}.", REPRINT, **choice)
    assert not rows and [s for s, _ in calls] == [Selections]
    assert items[-1]["status"] == "unresolved_selection"


def test_header_separator_preserves_entire_compound_unit_and_correct_data_cell():
    rows, items, calls = evaluate(TABLE, "12", unit="m/s", value_ref="s3")
    assert [s for s, _ in calls] == [HeaderChecks, Selections, Readings, Choices, Assessments]
    row, = rows
    assert (row["subject"], row["value"], row["unit"]) == ("North", "12", "m/s")
    assert row["start"] == TABLE.index("12")
    assert row["bindings"]["value"] == ["s3"]
    assert row["bindings"]["entity"] == row["bindings"]["unit"] == ["s1"]
    unit, = [s for s in items[-1]["spans"] if s["role"] == "unit"]
    assert TABLE[unit["start"]:unit["end"]] == "m/s"


@pytest.mark.parametrize("role", ["division", "unclear"])
def test_ambiguous_slash_in_a_header_cannot_turn_a_denominator_into_the_unit(role):
    table = "| North velocity m/s | Loss ratio |\n|---|---|\n| 12 | 12 |"
    rows, _, calls = evaluate(table, "12", unit="s", value_ref="s3", header_role=role)
    assert not rows and [s for s, _ in calls] == [HeaderChecks]


@pytest.mark.parametrize("unit,cell", [("s", "s3"), ("m", "s3"), ("m/s", "s4")])
def test_neither_a_denominator_nor_an_equal_number_in_the_next_column_can_supply_the_unit(unit, cell):
    rows, _, calls = evaluate(TABLE, "12", unit=unit, value_ref=cell)
    assert not rows and not calls


def test_successful_selection_cannot_override_a_negative_semantic_verdict():
    rows, items, calls = evaluate(TABLE, "12", unit="m/s", value_ref="s3", verdict="conflict")
    assert not rows and calls[-1][0] is Assessments
    assert items[-1]["status"] == "conflicting_basis"
