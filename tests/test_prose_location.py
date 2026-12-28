"""Synthetic first-read replay. Finding a location is not a semantic vote."""
from copy import deepcopy

import pytest

from niceextract import first_read
from niceextract.frozen_reading import freeze_reading
from test_compare_evidence import TASK, Mock, reading


def project(text, record):
    run = first_read(text, TASK, backend=Mock({"records": [record]}))
    original = deepcopy(run)
    old = freeze_reading(text, TASK, run)
    new = freeze_reading(text, TASK, run, restore=True)
    assert run == original
    assert old["facts"][0]["issues"]
    assert "prose_recovery" not in old["facts"][0]
    for e in new["evidence"].values():
        assert e["quote"] == text[e["start"]:e["end"]]
    return new["facts"][0], new["evidence"]


def test_one_longer_citation_identifies_the_second_repeated_measurement_and_unit():
    first = "AX used 14 days."
    second = "BX used 14 days."
    text = first + " " + second
    record = reading("duration", "14", "used 14 days", subject="BX", unit="days")
    record["quotes"]["entity"] = second
    fact, refs = project(text, record)
    assert fact["start"] == text.rindex("14") and not fact["issues"]
    assert fact["bindings"]["unit"] == fact["bindings"]["value"]
    assert refs[fact["bindings"]["value"][0]]["quote"] == "used 14 days"
    assert fact["prose_recovery"]["original_issues"] == ["source_review", "unlocated_value"]


@pytest.mark.parametrize("unit,phrase,ambiguous", [
    ("days", "14 days", True),
    ("minutes", "14 days", False),
    ("m", "14 m/s", False),
    ("days", "-14 days", False),
])
def test_competing_positions_or_an_incomplete_measurement_stay_pending(unit, phrase, ambiguous):
    text = f"AX used {phrase}. BX used {phrase}."
    record = reading("duration", "14", phrase, subject="BX", unit=unit)
    record["quotes"]["entity"] = text if ambiguous else f"BX used {phrase}."
    fact, _ = project(text, record)
    assert fact["issues"] and fact["start"] is None


def test_capitalization_can_locate_a_sentence_but_never_change_an_identifier():
    text = "the device at fixture AZ remains stable."
    fact, refs = project(text, reading("name", "AZ", "The" + text[3:]))
    assert fact["start"] == text.index("AZ") and not fact["issues"]
    assert refs[fact["bindings"]["value"][0]]["quote"] == text
    fact, _ = project("az is stable.", reading("name", "Az", "Az is stable."))
    assert fact["issues"] and fact["start"] is None


@pytest.mark.parametrize("report,unit", [
    ("− 3 kg", "kg"), ("3 kg m⁻²", "kg"), ("3–5", None),
    ("3 × 10⁻²", None), ("3 ± 15", None),
])
def test_initial_case_never_approves_an_incomplete_quantity(report, unit):
    text = "received a " + report + " reading."
    fact, refs = project(text, reading("duration", "3", text.capitalize(), unit=unit))
    assert fact["issues"] and fact["start"] is None
    assert refs[fact["prose_recovery"]["context"]]["quote"] == text


@pytest.mark.parametrize("report", ["− 3 kg", "3 kg m⁻²", "3 kg/s", "3 kg ± 5 kg"])
def test_repeated_measurement_may_hide_a_sign_or_compound_unit_outside_short_quote(report):
    sentence = f"BX received {report}."
    record = reading("duration", "3", "3 kg", subject="BX", unit="kg")
    record["quotes"]["entity"] = sentence
    fact, _ = project("AX received 3 kg. " + sentence, record)
    assert fact["issues"] and fact["start"] is None


@pytest.mark.parametrize("text,word,literal", [
    ("Use blue instead of bluebells.", "blue", "blue"),
    ("Read preAX then AX.", "AX", "AX"),
    ("The $p$ -channel was selected.", "p-channel", "$p$ -channel"),
])
def test_word_boundaries_and_typesetting_return_original_unicode_ranges(text, word, literal):
    fact, _ = project(text, reading("name", word, text))
    assert not fact["issues"]
    assert text[fact["start"]:fact["end"]] == literal


@pytest.mark.parametrize("text,value", [
    ("AX replaces AX.", "AX"),
    ("The $p$ -channel replaces the $p$ -channel.", "p-channel"),
    ("The $p$ -channel is in use.", "q-channel"),
    ("The $p$ -channelled surface.", "p-channel"),
])
def test_unresolved_or_mismatched_names_have_no_invented_location(text, value):
    fact, _ = project(text, reading("name", value, text))
    assert fact["issues"] and fact["start"] is None


@pytest.mark.parametrize("formula,hint", [
    (r"$4 2 \%$", True),
    (r"$\left(4 2 \%\right)$", True),
    (r"$-4 2 \%$", False),
    (r"$<4 2 \%$", False),
    (r"$4 2 ^2 \%$", False),
    (r"$4 2 \mathrm{m}$", False),
    (r"$4 2 \%$ and $4 2 \%$", False),
])
def test_formula_hints_preserve_signs_units_and_uncertainty(formula, hint):
    text = "Stage A reported " + formula + "."
    fact, _ = project(text, reading("duration", "42", text, unit="%"))
    assert fact["issues"] and fact["start"] is None
    if hint:
        span = fact["prose_recovery"]["possible_span"]
        assert text[span["start"]:span["end"]] == formula
    else:
        assert "prose_recovery" not in fact


@pytest.mark.parametrize("finished", [False, True])
def test_two_returned_halves_are_available_for_review_without_changing_ownership(finished):
    prefix = "Stage X reported a marked change" + ("." if finished else "")
    suffix = "of 23 days in duration at station AX."
    text = prefix + "\n\n" + suffix
    mock = Mock({"records": [reading("duration", "23", suffix, unit="days")]},
                {"records": [reading("name", "AX", suffix)]})
    run = first_read(text, TASK, max_chunk_chars=80, backend=mock)
    new = freeze_reading(text, TASK, run, restore=True)
    first = new["facts"][0]
    assert first["issues"] == ["source_review"]
    excerpts = {new["evidence"][key]["quote"] for key in first["refs"]}
    assert excerpts == ({suffix} if finished else {prefix, suffix})
    assert new["facts"][1]["start"] == text.index("AX")
