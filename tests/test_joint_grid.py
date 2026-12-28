"""Synthetic table fixtures. No archived examples, aliases, or answer sheets."""

import pytest

from niceextract.joint_evidence import Source


TABLE = (
    '<table><tr><td rowspan="2">Device</td><td rowspan="2">Capture (%)a</td>'
    '<td colspan="2">Output (%)a</td></tr><tr><td>X</td><td>Y</td></tr>'
    '<tr><td>AX</td><td>87</td><td>24</td><td>19</td></tr>'
    '<tr><td>BX</td><td>81</td><td>19</td><td>24</td></tr></table>')
NOTE = "Air capture was measured at 8 h. X and Y represent blue and green, respectively."
TEXT = TABLE + "\n\n<sup>a</sup>" + NOTE + " <sup>b</sup>Other readings at 9 h."
RULES = {"partner_patterns": {"capture": [r"(?i)\b(\w+)\s+capture\b"]}}


def check(source=TEXT, rows=(0, 1, 2), note="blue and green", unread=(), **changes):
    context = Source(source, {"subjects": [], "experiments": [], "readings": [], "unread_ranges": unread})
    ranges = [context.tables[0].rows[i] for i in rows]
    spans = [{"start": r.start, "end": r.end, "quote": source[r.start:r.end]} for r in ranges]
    if note:
        start = source.index(note)
        spans.append({"start": start, "end": start + len(note), "quote": note})
    item = {"value": "24", "unit": "%", "subject": "AX", "partner": "blue", "field": "output",
            "spans": spans, **changes}
    return context.check(item, RULES)


def test_only_the_printed_path_and_its_attached_note_are_cited():
    proof = check()
    assert proof.reason == ""
    assert [r["quote"] for r in proof.path["headers"]] == ["X", "Output (%)a"]
    assert proof.path["owner"]["quote"] == "AX" and proof.path["value"]["quote"] == "24"
    assert [r["quote"].strip() for r in proof.path["condition_context"]] == [NOTE]
    assert all(TEXT[r["start"]:r["end"]] == r["quote"] for r in proof.refs)
    assert all("9 h" not in r["quote"] and "19" != r["quote"] for r in proof.refs)
    assert check(value="19", partner="green").path
    assert check(value="24", partner="X").path
    assert check(value="87", field="capture", partner="Air", note="Air capture").path


@pytest.mark.parametrize("changes", [
    {"partner": "green"}, {"partner": "Y"}, {"partner": "Air", "field": "capture"},
    {"rows": [0, 2]}, {"rows": [1, 2]}, {"rows": [0, 1, 3]}, {"note": ""},
    {"note": "Other readings"}, {"unit": "‰"}, {"subject": "BX"},
    {"value": "87", "partner": "blue", "field": "capture"},
])
def test_no_nearby_heading_wrong_sample_or_unattached_note_can_supply_a_partner(changes):
    assert check(**changes).reason


def test_unread_duplicate_scoped_and_ambiguous_legends_fail_closed():
    a = TEXT.index("8 h")
    assert check(unread=[{"start": a, "end": a + 3}]).reason
    assert check(TEXT.replace("<sup>b", "<sup>a")).reason
    assert check(TEXT.replace("at 8 h.", "at 8 h except BX.")).reason
    assert check(TEXT.replace("X and Y", "Y and X")).reason
    assert check(TEXT.replace("X and Y", "X and X")).reason
    assert check(TEXT.replace("respectively", "in some order")).reason
    assert check(TEXT.replace("Air capture", "Gas capture and Air capture"), value="87",
                 field="capture", partner="Air").reason


def test_repeated_number_needs_a_distinguishing_column():
    same = TEXT.replace("<td>19</td>", "<td>24</td>")
    assert check(same, partner="").reason
    assert check(same, partner="green").path["headers"][0]["quote"] == "Y"


def test_vertical_axis_and_compound_unit():
    text = "| Label | AX | BX |\n|---|---|---|\n| X (mm) | 24 | 19 |\n"
    good = check(text, rows=(0, 1), note="", partner="X", unit="mm")
    assert good.path and good.path["axis"] == "column"
    assert check(text, rows=(0, 1), note="", partner="X", unit="m").reason
    assert check(text, rows=(0, 1), note="", partner="BX", unit="mm").reason


def test_range_keeps_its_original_endpoints_together():
    text = TEXT.replace("<td>24</td>", "<td>24–26</td>")
    assert check(text, value="24–26").path
    assert check(text, value="24", unit="").reason
    assert check(text, value="26").reason


def test_configured_partner_column_is_distinct_from_an_arbitrary_neighbor():
    text = "| Device | Species | Other | Output (%) |\n|---|---|---|---|\n| AX | blue | green | 24 |\n"
    rules = {"partners": {"output": "species"}}
    context = Source(text, {"subjects": [], "experiments": [], "readings": []})
    item = {"subject": "AX", "field": "output", "unit": "%", "value": "24", "partner": "blue",
            "spans": [{"start": 0, "end": len(text), "quote": text}]}
    proof = context.check(item, rules)
    assert [c["quote"] for c in proof.path["partner_cells"]] == ["Species", "blue"]
    assert context.check({**item, "partner": "green"}, rules).reason
    assert context.check(item).reason


def test_neither_part_of_a_label_nor_a_header_unit_is_a_companion():
    text = "| Device | X-3 (%) |\n|---|---|\n| AX | 24 |\n"
    assert check(text, rows=(0, 1), note="", partner="X-3").path
    assert check(text, rows=(0, 1), note="", partner="X").reason
    assert check(text, rows=(0, 1), note="", partner="%").reason
