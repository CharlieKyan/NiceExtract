"""Synthetic anchor contracts, independent of proposal and review behavior."""
import pytest

from niceextract.coverage_spans import locate_span


def _ref(text, quote=None):
    quote = text if quote is None else quote
    start = text.index(quote)
    return {"start": start, "end": start + len(quote), "quote": quote}


def test_repeated_measurements_need_a_unique_original_excerpt():
    text = "附录 🍃\r\nNorth: −4 µs. South: −4 µs."
    ref = _ref(text, text.splitlines()[1])
    assert locate_span(text, ref, "−4") is None
    assert locate_span(text, ref, "−4", "−4 µs") is None
    assert locate_span(text, ref, "−4", "South: -4 µs") is None
    assert locate_span(text, ref, "−4", "South: −4") == text.rindex("−4")
    assert locate_span(text, dict(ref, start=0), "North") is None
    assert locate_span(text, ref, "附录") is None


def test_name_parts_are_not_whole_names_and_may_include_typographical_spaces():
    text = "Models 8Q-X and 9Q-X ran in test 2."
    ref = _ref(text)
    assert locate_span(text, ref, "8Q", role="name") is None
    assert locate_span(text, ref, "8Q-X", role="name") == 7
    assert locate_span(text, ref, "8Q", role="part") == 7
    assert locate_span(text, ref, "Models ", role="part") == 0
    assert locate_span(text, ref, "Q-X", role="part") is None
    assert locate_span(text, ref, "test 2", role="context") == text.index("test")
    assert locate_span(text, ref, " ", role="part") is None
    with pytest.raises(ValueError):
        locate_span(text, ref, "8Q", role="unknown")


@pytest.mark.parametrize("text,points", [
    ("点位为−100、200、+300。", ["−100", "200", "+300"]),
    ("Durations 100; 200; 300 ms.", ["100", "200", "300"]),
    (r"Values 120, 240, and $360\mathrm{ms}$.", ["120", "240", r"$360\mathrm{ms}$"]),
    ("| Raw | 1,200 | 4.5 ± 0.7 | ≤ 0.03 | −2–5 |", ["1,200", "4.5 ± 0.7", "≤ 0.03", "−2–5"]),
    ("<td>0.05</td>", ["0.05"]),
    (r"$ - 1 2 ~ ^ { \circ } \mathrm { F }$", [r"$ - 1 2 ~ ^ { \circ } \mathrm { F }$"]),
    ("Noise did not increase.", ["did not increase"]),
])
def test_supported_points_and_full_expressions_keep_source_offsets(text, points):
    for point in points:
        assert locate_span(text, _ref(text), point) == text.index(point)


@pytest.mark.parametrize("text,clip", [
    ("Level − 14", "14"), (r"$ {-}14$", "14"), ("Limit ≤ 14", "14"),
    ("Level 1.4", "4"), ("Level 114", "14"), ("Level .14", "14"),
    ("Cycle −3–14", "14"), ("Cycle 3-14", "-14"), ("Cycle 14–17", "14"),
    ("Interval [3, 14]", "14"), ("Interval [14, 17]", "14"),
    ("Count 1,400", "1"), ("Count 1,400", "400"), ("Count 1 400", "400"),
    ("Scale 14 ± 3", "14"), (r"Scale $14 \times 10^{-1}$", "14"),
    (r"Scale $14 \times 10^{-1}$", "10"), ("Scale 14e-3", "-3"),
    ("Fraction 14/15", "14"), ("Ratio 15:14", "14"), ("Level 14²", "14"),
    (r"$2\mathrm{m}^{-1}$", r"2\mathrm{m}"), ("Level 14 m/s", "14 m"),
])
def test_a_clipped_ref_or_excerpt_never_hides_neighbors(text, clip):
    assert locate_span(text, _ref(text, clip), clip) is None
    assert locate_span(text, _ref(text), clip, clip) is None


@pytest.mark.parametrize("unit,fragment", [
    ("m/s", "m"), ("m/s", "s"), ("m²", "m"), ("µs", "s"), ("kg m⁻²", "kg"),
    ("kg m⁻²", "m⁻²"), (r"\mathrm{m}/\mathrm{s}", "s"), (r"\mathrm{m}^{2}", "m"),
    (r"\mathrm{kg}\,\mathrm{m}^{-2}", "kg"),
])
def test_neither_a_prefix_nor_a_denominator_proves_the_unit(unit, fragment):
    text = f"Signal: 5 {unit}."
    assert locate_span(text, _ref(text), fragment, role="unit") is None
    assert locate_span(text, _ref(text), unit, role="unit") == len("Signal: 5 ")


def test_do_not_join_distinct_units_or_retype_tex():
    text = r"| $6\mathrm{m}$ | m s |"
    assert locate_span(text, _ref(text), "6 m") is None
    assert locate_span(text, _ref(text), "ms", role="unit") is None
    assert locate_span(text, _ref(text), "m s", role="unit") == text.index("m s")
    assert locate_span(text, _ref(text), "m", "6\\mathrm{m}", role="unit") == text.index("m}")
