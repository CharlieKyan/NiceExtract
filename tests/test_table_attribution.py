"""Synthetic first readings: structural candidates, never semantic approval."""
import json
from copy import deepcopy

import pytest

from niceextract import BackendResponse, compare_evidence, first_read
from niceextract.errors import ConfigurationError


TASK = {"columns": ["Station", "month", "rain"],
        "prompt_description": "Collect each station's rainfall and the month of each reading."}
GRID = "|Station|Jan|Feb|\n|---|---|---|\n|Hill|7|7|\n"
AXES = "|Month|Hill|Bay|\n|---|---|---|\n|Jan|7|7|\n"
NOTE = "During run A. Station 2 excluded. Values in mm."


class Replay:
    name = "synthetic"

    def __init__(self, rows):
        self.rows = rows

    def generate(self, request):
        records = self.rows if request.chunk_id == "table-0001" else []
        return BackendResponse(text=json.dumps({"records": records}))


def binding(row, col, value, axis):
    source = {"ref": f"table-0001-r{row:04}-c{col:04}", "quote": value}
    return {"value": value, "sources": [source], "relation": axis}


def claim(role, *, transpose=False, column=1):
    empty = {"value": None, "sources": [], "relation": None}
    data = binding(1, column, "7", "anchor")
    month = binding(1, 0, "Jan", "row") if transpose else binding(0, column, "Jan" if column == 1 else "Feb", "column")
    station = binding(0, 1, "Hill", "column") if transpose else binding(1, 0, "Hill", "row")
    return {"record_id": f"{role}-{column}", "record_type": "month" if role == "label" else "rain",
            "fields": {"entity": station, "value": month if role == "label" else data,
                       "unit": empty, "conditions": empty},
            "value_role": role, "anchors": data["sources"], "scope": "individual", "scope_sources": []}


def read(text, *claims):
    return first_read(text, TASK, table_data_rows=5, backend=Replay(claims))


@pytest.mark.parametrize("text,transpose", [(GRID, False), (AXES, True)])
def test_same_intersection_different_source_spans(text, transpose):
    prior = read(text, claim("label", transpose=transpose), claim("quantity", transpose=transpose))
    label, reading = prior["audit"]["records"]
    assert label["paired_reading"] == reading["id"]
    result = compare_evidence(text, TASK, prior)
    tag, value = result["arms"]["B"]
    assert tag["paired_reading"] == value["origin"]
    assert text[tag["start"]:tag["end"]] == tag["value"] == "Jan"
    assert value["start"] == text.index("7") and value["value"] == "7"
    assert tag["subject"] == value["subject"] == "Hill"
    assert result["status"] == "research_only"


def test_repeated_readings_use_their_own_columns_in_either_order():
    prior = read(GRID, claim("quantity", column=2), claim("label"), claim("quantity"), claim("label", column=2))
    feb, jan_tag, jan, feb_tag = compare_evidence(GRID, TASK, prior)["arms"]["B"]
    assert feb_tag["paired_reading"] == feb["origin"] and feb_tag["value"] == "Feb"
    assert jan_tag["paired_reading"] == jan["origin"] and jan_tag["value"] == "Jan"
    assert feb["start"] != jan["start"]


def test_shared_misreading_of_a_sibling_quantity_is_not_an_axis_label():
    rows = [claim("label", column=2), claim("quantity", column=2)]
    for row in rows:
        row["fields"]["entity"] = binding(1, 1, "7", "row")
    prior = read(GRID, *rows)
    assert "paired_reading" not in prior["audit"]["records"][0]
    assert not any(r["field"] == "month" for r in compare_evidence(GRID, TASK, prior)["arms"]["B"])


@pytest.mark.parametrize("cell", ["7 (run A), 8 (run B)", "7–8"])
@pytest.mark.parametrize("cite_full", [True, False])
def test_month_cannot_be_paired_with_an_unexplained_partial_reading(cell, cite_full):
    rows = [claim("label"), claim("quantity")]
    for row in rows:
        row["anchors"] = binding(1, 1, cell, "anchor")["sources"]
    if cite_full:
        rows[1]["fields"]["value"]["sources"][0]["quote"] = cell
    text = GRID.replace("|7|", f"|{cell}|", 1)
    prior = read(text, *rows)
    assert "paired_reading" not in prior["audit"]["records"][0]
    assert not any(r["field"] == "month" for r in compare_evidence(text, TASK, prior)["arms"]["B"])


@pytest.mark.parametrize("case", ["missing", "different_column", "ambiguous", "invalid_unit", "other_owner"])
def test_header_is_not_a_reading_on_its_own(case):
    rows = [claim("label")]
    if case != "missing":
        rows.append(claim("quantity", column=2 if case == "different_column" else 1))
    if case == "ambiguous":
        rows.append({**claim("quantity"), "record_id": "another"})
    if case == "invalid_unit":
        rows[-1]["fields"]["unit"] = binding(0, 1, "absent", "column")
    if case == "other_owner":
        rows[-1]["fields"]["entity"]["value"] = "Bay"
    prior = read(GRID, *rows)
    assert prior["audit"]["records"][0]["review"]
    assert not any(r["field"] == "month" for r in compare_evidence(GRID, TASK, prior)["arms"]["B"])


def annotated(note, citation, offset=None):
    text = GRID + "\n" + note
    observation = claim("quantity")
    ref = {"ref": f"neighbor_after-{text.index(note)}", "quote": citation, "offset": offset}
    observation["fields"]["conditions"] = {"value": "run A", "relation": "context", "sources": [ref]}
    return text, read(text, observation, claim("label"))


def test_keep_original_source_error_and_expose_omitted_context_for_verification():
    text, prior = annotated(NOTE, "During run A. Values in mm.")
    backup = deepcopy(prior)
    result = compare_evidence(text, TASK, prior)
    assert prior == backup
    assert prior["result"]["table_results"][0]["candidates"][0]["issues"][0]["code"] == "source_quote_missing"
    assert all(row["review"] for row in prior["audit"]["records"])
    reading, label = result["arms"]["B"]
    assert label["paired_reading"] == reading["origin"]
    notes = [result["evidence"][k] for k in reading["bindings"]["conditions"]]
    gap, = [result["evidence"][k] for k in reading["bindings"]["intervening_context"]]
    assert [n["quote"] for n in notes] == ["During run A.", "Values in mm."]
    assert gap["quote"] == " Station 2 excluded. "
    for part in [*notes, gap]:
        assert text[part["start"]:part["end"]] == part["quote"]
    prior["audit"]["records"][0]["split_note"][1]["quote"] = "All stations."
    with pytest.raises(ConfigurationError):
        compare_evidence(text, TASK, prior)


@pytest.mark.parametrize("source,offset", [
    (NOTE, 0), (NOTE + " Values in mm.", None), ("Values in mm. During run A.", None),
    ("During run A. Units changed. Values in m.", None),
])
def test_ambiguous_reordered_or_unverifiable_fragment_is_not_recovered(source, offset):
    text, prior = annotated(source, "During run A. Values in mm.", offset)
    assert "split_note" not in prior["audit"]["records"][0]
    assert compare_evidence(text, TASK, prior)["arms"]["B"] == []


@pytest.mark.parametrize("reported,truncated", [
    ("−3 mm.", "3 mm"), ("− 3 mm.", "3 mm"), ("3 mm².", "3 mm"), ("13 mm.", "3 mm"),
    ("3 m/s.", "3 m"), ("3 m s⁻¹.", "3 m"), ("3.5 mm.", "3"), ("3,500 mm.", "3"),
])
def test_a_split_cannot_drop_a_sign_or_cut_a_literal(reported, truncated):
    text, prior = annotated("During run A. Station 2 excluded. " + reported, "During run A. " + truncated)
    assert compare_evidence(text, TASK, prior)["arms"]["B"] == []
