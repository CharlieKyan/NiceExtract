"""Synthetic evidence-boundary regressions, independent of named disciplines."""

import pytest

from niceextract.coverage_claims import assemble
from niceextract.coverage_review import Gap, LedgerEntry, Member, Slice
from niceextract.observation_integrity import repair
from niceextract.observation_sources import source_index


def attempt(text, value="8", unit="", names=("North",), proof=("s1",), support=(), within=""):
    refs = source_index(text)
    parts = [Slice(text=name, ref="s1") if isinstance(name, str) else name for name in names]
    member = Member(parts=parts, proof=list(proof))
    claim = Gap(parent="p", field="k1", value=Slice(text=value, ref="s1", within=within),
                unit=unit, unit_ref="s1" if unit else "", relation="individual", members=[member],
                conditions="", support=list(support))
    item = dict(id="i", member=member.model_dump(), proposed=claim.model_dump(exclude={"members"}))
    parents = {"p": LedgerEntry(field_name="attribute", sources=["s1"])}
    args = claim, member, {"k1": "attribute"}, parents, refs, {}, text
    assemble(item, *args)
    repair(item, *args)
    return item


def test_repeated_unit_and_misplaced_member_keep_original_sources_without_approval():
    text = "First at 3 ms, second at 8 ms.\nNorth joined the second test. North withdrew later."
    item = attempt(text, unit="ms", proof=("s1", "s2"))
    assert "status" not in item
    assert item["integrity"]["status"] == "unlocated_unit"
    assert item["integrity"]["member"]["parts"][0]["ref"] == "s1"
    assert item["member"]["parts"][0]["ref"] == "s2"
    assert item["candidate"]["bindings"]["entity"] == ["s2"]
    assert item["candidate"]["bindings"]["participation"] == ["s1", "s2"]
    assert [(s["ref"], s["start"]) for s in item["spans"]] == [
        ("s1", text.index("8")), ("s1", text.rindex("ms")),
        ("s2", text.index("North")), ("s2", text.rindex("North"))]


def test_parenthesized_points_with_unit_in_another_formula_keep_the_exact_position():
    text = r"北站曾测 $9\mathrm{Hz}$，本次（8、10 和 $12\mathrm{Hz}$）。"
    item = attempt(text, unit="Hz", names=("北站",))
    assert item["candidate"]["value"] == "8"
    assert item["candidate"]["unit"] == "Hz"
    assert item["spans"][1] == dict(role="unit", ref="s1", start=text.rindex("Hz"), end=text.rindex("Hz") + 2)


def test_unique_supplied_context_can_distinguish_shared_unit_and_repeated_value():
    text = "North measured 8 and 10 ms then 8 and 11 ms."
    item = attempt(text, unit="ms", within="8 and 11 ms")
    assert [s["start"] for s in item["spans"][:2]] == [text.rindex("8"), text.rindex("ms")]


def test_single_unit_cannot_also_be_part_of_the_value_for_a_single_name():
    text = "A measured 8 ms."
    item = attempt(text, value="8 ms", unit="ms", names=("A",))
    assert item["status"] == "unlocated_unit"
    assert "candidate" not in item
    assert item["integrity"]["proposed"]["value"]["text"] == "8 ms"
    assert attempt(text, value="8", unit="ms", names=("A",))["candidate"]["unit"] == "ms"


@pytest.mark.parametrize("text,value,unit", [
    ("North measured 8 and 10 ms then 11 ms.", "8", "ms"),
    ("North (8, 9 ms, 10 ms), again 11 ms.", "8", "ms"),
    ("North 8 ms, then 11 ms.", "8 ms", "ms"),
    ("North 8 m s and 11 m s.", "8", "ms"),
    ("North 8 kg m⁻² and 11 kg m⁻².", "8", "kg"),
    ("North −8 ms then 11 ms.", "8", "ms"),
    (r"North 9 ms; (8, $10\mathrm{ms}$).", "8, $10", "ms"),
])
def test_ambiguous_duplicate_or_truncated_units_and_clipped_values_stay_unresolved(text, value, unit):
    assert "candidate" not in attempt(text, value, unit)


def test_unreferenced_or_multiple_alternative_name_passages_are_not_chosen():
    text = "Outcome 8.\nNorth joined trial A.\nNorth joined trial B."
    assert attempt(text)["status"] == "unlocated_name"
    assert attempt(text, proof=("s2", "s3"))["status"] == "unlocated_name"
    assert attempt(text, support=("s2",))["candidate"]["bindings"]["entity"] == ["s2"]


def test_text_crossing_math_is_a_single_real_interval_even_when_name_also_needs_repair():
    text = "Response was $β$ \t-band.\nNorth was observed."
    item = attempt(text, "β-band", proof=("s2",))
    row = item["candidate"]
    assert item["integrity"]["proposed"]["value"]["text"] == "β-band"
    assert row["value"] == text[row["start"]:row["end"]] == "$β$ \t-band"
    assert row["refs"] == ["s1", "s2"]


@pytest.mark.parametrize("raw,value", [
    ("$−β$ -band", "β-band"), ("$β$ -band and $β$ -band", "β-band"),
    ("$m$ s", "ms"), ("$2$ -day", "2-day"), (r"$\sqrt{β}$ -band", "β-band"),
    ("$β$ -25", "β-25"), ("$β$ ,band", "β,band"), ("$β$ –band", "β-band"),
    ("− $β$ -band", "β-band"), ("prefix$β$ -band", "β-band"),
])
def test_do_not_discard_math_operators_guess_locations_or_join_whitespace(raw, value):
    assert attempt(f"North observed {raw}.", value)["status"] == "unlocated_value"


@pytest.mark.parametrize("raw,value", [
    ("$β$ –band", "β–band"), ("$β$ ‿band", "β‿band"), ("$β／$ band", "β／band"),
])
def test_connectors_must_be_present_in_the_original_spelling(raw, value):
    assert attempt(f"North observed {raw}.", value)["candidate"]["value"] == raw


def test_composite_label_retains_which_real_substrings_prove_each_part():
    text = r"Sites $\mathrm{Q}/$ D-x (x = 2) registered 8."
    item = attempt(text, names=("Q/D-", "2"))
    assert item["candidate"]["subject"] == "Q/D-2"
    pieces = [(s["part"], s["piece"], text[s["start"]:s["end"]])
              for s in item["spans"] if s["role"] == "part"]
    assert pieces == [(0, 0, "Q"), (0, 1, "/"), (0, 2, "D-"), (1, 0, "2")]


def test_forced_piece_removes_overlapping_occurrences_from_other_fragments():
    text = "Q2-x (x = 2) registered 8."
    item = attempt(text, names=("Q2-", "2"))
    assert item["candidate"]["subject"] == "Q2-2"
    assert [s["start"] for s in item["spans"][1:]] == [0, text.rindex("2")]


def test_two_occurrences_cannot_be_used_as_three_name_components():
    item = attempt("Q Q registered 8.", names=("Q", "Q", "Q"))
    assert item["status"] == "overlapping_name_parts"
    assert "candidate" not in item


def test_identical_fragments_retain_both_possible_assignments_without_reuse():
    item = attempt("Q Q registered 8.", names=("Q", "Q"))
    assert item["candidate"]["subject"] == "QQ"
    for option in (0, 1):
        assert {s["start"] for s in item["spans"] if s.get("option") == option} == {0, 2}
