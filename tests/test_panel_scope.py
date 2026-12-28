"""Synthetic tables: orientation, restart, candidate provenance and loss of evidence."""
import json

import pytest

from niceextract import BackendResponse, first_read
from niceextract.first_read_audit import audit_pass
from niceextract.joint_evidence import Source
from niceextract.models import ExtractionResult
from niceextract.structure import build_structure
from niceextract.table_panels import PanelLayout
from niceextract.table_routes import build_table_input


TASK = {"columns": ["item", "length"], "prompt_description": "Report each item's length and its printed unit."}
CM = "<tr><th>Device</th><th>Length (cm)</th></tr><tr><td>BY</td><td>12</td></tr>"
MM = "<tr><th>Device</th><th>Length (mm)</th></tr><tr><td>AX</td><td>24</td></tr>"
STACK = "<table>" + CM + MM + "</table>"
SIDE = "| Device | Length (cm) | Device | Length (mm) |\n|---|---|---|---|\n| BY | 12 | AX | 24 |\n"
ROTATED = "| Metric | BY | Metric | AX |\n|---|---|---|---|\n| Length (cm) | 12 | Length (mm) | 24 |\n"


class Reader:
    name = "memory"

    def __init__(self, *answers):
        self.answers = iter(answers)
        self.payloads = []

    def generate(self, request):
        self.payloads.append(json.loads(request.messages[1]["content"]))
        return BackendResponse(text=json.dumps({"records": next(self.answers)}))


def reference(row, column, quote):
    return {"ref": f"table-0001-r{row:04}-c{column:04}", "quote": quote}


def record(subject, value, unit, *, axis="row", conditions=()):
    def binding(source, relation):
        return {"value": source["quote"], "relation": relation, "sources": [source]}

    other = "column" if axis == "row" else "row"
    return {"record_id": "measurement", "record_type": "length",
            "fields": {"entity": binding(subject, axis), "value": binding(value, "anchor"),
                       "unit": binding(unit, other), "conditions": {
                           "value": " ".join(s["quote"] for s in conditions) or None,
                           "relation": axis if conditions else None, "sources": list(conditions)}},
            "scope": "individual", "anchors": [value], "scope_sources": []}


def proof(text, rows, unit="mm", subject="AX", value="24"):
    src = Source(text, {"readings": [], "subjects": [], "experiments": []})
    ranges = [src.tables[0].rows[i] for i in rows]
    spans = [{"start": r.start, "end": r.end, "quote": text[r.start:r.end]} for r in ranges]
    return src.check({"field": "length", "subject": subject, "value": value,
                      "spans": spans, "unit": unit, "partner": ""})


@pytest.mark.parametrize("headers", [(0, 2, 3), (2, 3)])
def test_local_heading_is_required_and_sufficient_even_if_the_prior_heading_was_cited(headers):
    ok = proof(STACK, headers)
    assert ok.path and [h["quote"] for h in ok.path["headers"]] == ["Length (mm)"]
    assert not proof(STACK, headers, "cm").path
    assert not proof(STACK, (0, 3)).path
    assert not proof(STACK.replace("Length (mm)", "Length"), headers, "cm").path


@pytest.mark.parametrize("source,rows", [
    ("<table>" + MM + CM + "</table>", (0, 1, 2, 3)),
    (STACK.replace("<th>", "<td>").replace("</th>", "</td>"), (0, 2, 3)),
    (STACK.replace("Device", "Different", 1), (0, 2, 3)),
    ("| Device | Length (cm) |\n|---|---|\n| BY | 12 |\n| Item | Length (mm) |\n| AX | 24 |", (0, 2, 3)),
    (SIDE, (0, 1)), (ROTATED, (0, 1)), (SIDE.replace("Device", "Instrument", 1), (0, 1)),
])
def test_swaps_and_orientation_do_not_change_the_unit(source, rows):
    assert [c["quote"] for c in proof(source, rows).path["headers"]] == ["Length (mm)"]
    assert not proof(source, rows, "cm").path
    assert not proof(source, rows, "mm", "BY").path


@pytest.mark.parametrize("size", [None, 2, 1])
@pytest.mark.parametrize("header,unit", [(0, "cm"), (2, "mm")])
def test_first_read_retains_the_open_record_and_flags_only_the_crossed_binding(size, header, unit):
    claim = record(reference(3, 0, "AX"), reference(3, 1, "24"), reference(header, 1, unit))
    stub = Reader(*([[], [claim]] if size == 1 else [[claim]]))
    run = first_read(STACK, TASK, backend=stub, table_data_rows=size)
    table = run["result"]["table_results"][-1]
    row, = table["candidates"]
    assert row["values"]["unit"] == unit
    assert row["values"]["value"] == "24"
    if unit == "cm":
        assert table["status"] == "issues_found"
        assert [(i["code"], i["field"]) for i in row["relationship_warnings"]] == [
            ("citation_outside_local_panel", "unit")]
    else:
        assert table["status"] == "checked" and not row["issues"]
    assert row["issues"] == PanelLayout(build_table_input(STACK)).problems(row)
    if size:
        hints = stub.payloads[-1]["output_scope"]["panel_hints"]
        assert hints[-1] == {"start_row": 2, "start_column": 0, "heading_rows": [2]}
        assert all(p["table"]["table_source"] == STACK for p in stub.payloads)


@pytest.mark.parametrize("table,claim,field", [
    (SIDE, record(reference(1, 0, "BY"), reference(1, 3, "24"), reference(0, 3, "mm")), "entity"),
    (ROTATED, record(reference(0, 3, "AX"), reference(1, 3, "24"), reference(1, 0, "cm"),
                     axis="column"), "unit"),
])
def test_side_by_side_overlapping_rows_do_not_prove_identity_or_unit(table, claim, field):
    out = first_read(table, TASK, backend=Reader([claim]))
    issue, = out["result"]["table_results"][0]["issues"]
    assert (issue["code"], issue["field"]) == ("citation_outside_local_panel", field)


def test_an_extra_value_citation_cannot_justify_an_out_of_panel_unit():
    claim = record(reference(3, 0, "AX"), reference(3, 1, "24"), reference(0, 1, "cm"))
    claim["fields"]["value"]["sources"].append({**reference(0, 1, "Length"), "relation": "column"})
    out = first_read(STACK, TASK, backend=Reader([claim]))
    assert any(i["code"] == "citation_outside_local_panel" and i["field"] == "unit"
               for i in out["result"]["table_results"][0]["issues"])


def test_matching_value_in_a_different_panel_cannot_become_a_second_anchor():
    claim = record(reference(3, 0, "AX"), reference(3, 1, "24"), reference(0, 1, "cm"))
    claim["fields"]["value"]["sources"].append(reference(1, 1, "24"))
    claim["anchors"].append(reference(1, 1, "24"))
    out = first_read(STACK.replace("12", "24"), TASK, backend=Reader([claim]))
    assert any(i["code"] == "citation_outside_local_panel" and i["field"] == "value"
               for i in out["result"]["table_results"][0]["issues"])


def test_collective_scope_is_also_local_to_the_panel():
    claim = record(reference(3, 0, "AX"), reference(3, 1, "24"), reference(2, 1, "mm"))
    claim.update(scope="group", scope_sources=[reference(0, 0, "Device")])
    out = first_read(STACK, TASK, backend=Reader([claim]))
    assert any(i["code"] == "citation_outside_local_panel" and i["field"] == "scope_sources"
               for i in out["result"]["table_results"][0]["issues"])


def test_unmarked_grid_first_row_is_not_a_unit_header():
    plain = "<table><tr><td>AX</td><td>24 mm</td></tr><tr><td>BY</td><td>12</td></tr></table>"
    found = proof(plain, (0,))
    assert found.path and not found.path["headers"]
    assert not proof(plain, (0, 1), "mm", "BY", "12").path
    assert not proof(plain, (0, 1), "", "BY", "12").path


def test_flat_second_title_layer_needs_its_own_citation():
    source = "| Device | Before | After |\n|---|---|---|\n| Metric | Length (cm) | Length (mm) |\n| AX | 22 | 24 |"
    assert [e["quote"] for e in proof(source, (0, 1, 2)).path["headers"]] == ["Length (mm)", "After"]
    assert not proof(source, (0, 2)).path
    assert not proof(source, (0, 1, 2), "cm").path


def test_one_merged_owner_with_two_timepoints_and_four_products_each_remains_one_panel():
    rows = ['<tr><th>Device</th><th>Time</th><th>Product</th><th>Length (mm)</th></tr>']
    for i in range(8):
        owner = '<td rowspan="8">AX</td>' if not i else ""
        time = f'<td rowspan="4">{20 + i}</td>' if i % 4 == 0 else ""
        rows.append(f'<tr>{owner}{time}<td>P{i % 4}</td><td>{10 + i}</td></tr>')
    text = "<table>" + "".join(rows) + "</table>"
    claim = record(reference(1, 0, "AX"), reference(8, 3, "17"), reference(0, 3, "mm"),
                   conditions=[reference(5, 1, "24"), reference(8, 2, "P3")])
    stub = Reader([claim])
    run = first_read(text, TASK, table_data_rows=2, backend=stub)
    payload, = stub.payloads
    assert payload["output_scope"]["data_rows"] == list(range(1, 9))
    assert not run["result"]["table_results"][0]["issues"]
    assert proof(text, (0, 1, 5, 8), value="17").path


def test_merged_reading_does_not_create_two_individual_measurements():
    text = ('<table><tr><th>Item</th><th>Length (mm)</th></tr>'
            '<tr><td>AX</td><td rowspan="2">24</td></tr><tr><td>BY</td></tr></table>')
    assert not proof(text, (0, 1, 2)).path
    assert not proof(text, (0, 1, 2), subject="BY").path


def test_merged_reading_needs_one_covering_leaf_property_in_either_direction():
    row = ('<table><tr><th>Device</th><th>Length (mm)</th><th>Mass (kg)</th></tr>'
           '<tr><td>AX</td><td colspan="2">24</td></tr></table>')
    assert not proof(row, (0, 1)).path
    merged = row.replace("<th>Length (mm)</th><th>Mass (kg)</th>", '<th colspan="2">Length (mm)</th>')
    assert proof(merged, (0, 1)).path
    rotated = ('<table><tr><th>Property</th><th>AX</th></tr>'
               '<tr><td>Length (mm)</td><td rowspan="2">24</td></tr><tr><td>Mass (kg)</td></tr></table>')
    assert not proof(rotated, (0, 1, 2)).path


@pytest.mark.parametrize("missing", ["N/A", "not measured (cm)"])
def test_textual_missing_value_does_not_start_a_new_block(missing):
    text = f"| Item | Length (mm) |\n|---|---|\n| BY | 12 |\n| CX | {missing} |\n| AX | 24 |"
    assert proof(text, (0, 3)).path
    assert not proof(text, (2, 3)).path
    assert not proof(text, (0, 2, 3), "cm").path


@pytest.mark.parametrize("text", [
    SIDE.replace("Device | Length (mm)", "Item | Width (mm)"),
    ROTATED.replace("Metric | AX", "Property | AX").replace("Length (mm)", "Width (mm)"),
])
def test_two_independent_blocks_can_have_different_axis_titles_and_properties(text):
    assert not proof(text, (0, 1), "mm", "BY").path
    assert proof(text, (0, 1)).path
    horizontal = text.startswith("| Device")
    claim = (record(reference(1, 0, "BY"), reference(1, 3, "24"), reference(0, 3, "mm")) if horizontal else
             record(reference(0, 1, "BY"), reference(1, 3, "24"), reference(1, 2, "mm"), axis="column"))
    out = first_read(text, TASK, backend=Reader([claim]))
    assert any(i["code"] == "citation_outside_local_panel" and i["field"] == "entity"
               for i in out["result"]["table_results"][0]["issues"])


def test_local_marker_only_attaches_to_its_own_section():
    text = (STACK.replace("(cm)", "(cm)a").replace("(mm)", "(mm)b") +
            "\n\n<sup>a</sup>At 1 h. <sup>b</sup>At 3 h.")
    ctx = Source(text, {"readings": [], "subjects": [], "experiments": []})
    table = ctx.tables[0]
    def check(note):
        spans = [{"start": table.span.start, "end": table.span.end, "quote": text[:table.span.end]},
                 {"start": text.index(note), "end": text.index(note) + len(note), "quote": note}]
        return ctx.check({"field": "length", "subject": "AX", "value": "24",
                          "spans": spans, "unit": "mm", "partner": ""})

    assert not check("At 1 h.").path
    assert [e["quote"] for e in check("At 3 h.").path["condition_context"]] == ["At 3 h."]


def test_neighboring_continuation_cannot_borrow_another_tables_header():
    source = "<table>" + CM + "</table>\n\nContinued.\n\n<table>" + MM + "</table>"
    ctx = Source(source, {"readings": [], "subjects": [], "experiments": []})
    def check(rows, unit):
        spans = [{"start": r.start, "end": r.end, "quote": source[r.start:r.end]} for r in rows]
        return ctx.check({"field": "length", "subject": "AX", "value": "24",
                          "spans": spans, "unit": unit, "partner": ""})

    a, b = ctx.tables
    assert check(b.rows, "mm").path
    assert not check([a.rows[0], b.rows[1]], "cm").path


@pytest.mark.parametrize("lead,caption", [
    ("Table 12 Device dimensions.\r\n\r\n", "Table 12 Device dimensions."),
    ("Table 12 shows the results.\n\n", None),
    ("This paragraph refers to the next table.\n\n", None),
])
def test_audit_only_retains_local_headers_and_shown_numbered_caption_hints(lead, caption):
    text = lead + STACK
    claim = record(reference(3, 0, "AX"), reference(3, 1, "24"), reference(2, 1, "mm"))
    run = first_read(text, TASK, backend=Reader([], [claim]))
    context = run["audit"]["records"][0]["table_context"]
    assert [(h["quote"], h["certainty"]) for h in context["headers"]] == [("Length (mm)", "explicit")]
    expected = [(caption, "possible")] if caption else []
    assert [(c["quote"], c["certainty"]) for c in context["captions"]] == expected
    assert all(text[c["start"]:c["end"]] == c["quote"] for c in context["headers"] + context["captions"])
    old = ExtractionResult.model_validate(run["result"]).model_copy(update={"package_version": "0.1.0a6.dev11"})
    legacy = audit_pass(text, build_structure(text), old, run["plan"], run["audit"]["jobs"])
    assert "table_context" not in legacy["records"][0]


def test_td_titles_stay_possible_and_partial_answers_do_not_gain_context():
    text = STACK.replace("<th>", "<td>").replace("</th>", "</td>")
    text = text.replace("<table>", "<table><caption>Dimensions</caption>")
    claim = record(reference(3, 0, "AX"), reference(3, 1, "24"), reference(2, 1, "mm"))
    audit = first_read(text, TASK, backend=Reader([claim]))["audit"]
    header, = audit["records"][0]["table_context"]["headers"]
    caption, = audit["records"][0]["table_context"]["captions"]
    assert (header["quote"], header["certainty"]) == ("Length (mm)", "possible")
    assert (caption["quote"], caption["certainty"]) == ("Dimensions", "explicit")
    partial = first_read(text, TASK, backend=Reader([claim, {"unknown": True}]))["audit"]
    assert "table_context" not in partial["records"][0]


@pytest.mark.parametrize("symbol", ["1/A(×10-4)", "1 / Z₁ (×10⁻⁴)", "1/P0(×10-4)"])
def test_reciprocal_symbol_does_not_hide_unmarked_headers(symbol):
    text = ("<table><tr><td>Parameter</td><td>k / m² (×10-13)</td><td>n</td>"
            f"<td>{symbol}</td></tr><tr><td>AX</td><td>32</td><td>4</td><td>24</td></tr></table>")
    value = reference(1, 3, "24")
    claim = record(reference(1, 0, "AX"), value, reference(0, 3, symbol))
    claim["fields"]["unit"] = {"value": None, "sources": [], "relation": None}
    audit = first_read(text, TASK, backend=Reader([claim]))["audit"]
    header, = audit["records"][0]["table_context"]["headers"]
    assert header["quote"] == symbol and header["certainty"] == "possible"
    assert not PanelLayout(build_table_input(text.replace(symbol, "24 mm"))).headers_at


@pytest.mark.parametrize("missing", ["", "—", "N/A"])
def test_reciprocal_title_survives_sparse_first_row_and_separate_answer_batches(missing):
    title = "1/P0(×10-4)"
    text = ("<table><tr><td>Item</td><td>k</td><td>n</td>"
            f"<td>{title}</td></tr><tr><td>AX</td><td>13</td><td>{missing}</td><td>{missing}</td></tr>"
            "<tr><td>BY</td><td></td><td>5</td><td>24</td></tr></table>")
    claim = record(reference(2, 0, "BY"), reference(2, 3, "24"), reference(0, 3, title))
    claim["fields"]["unit"] = {"value": None, "sources": [], "relation": None}
    run = first_read(text, TASK, table_data_rows=1, backend=Reader([], [], [claim]))
    row, = run["audit"]["records"]
    header, = row["table_context"]["headers"]
    assert (header["quote"], header["certainty"]) == (title, "possible")
    assert text[header["start"]:header["end"]] == title
    assert text[row["value_span"]["start"]:row["value_span"]["end"]] == "24"
    assert not PanelLayout(build_table_input(text.replace(">24<", ">—<"))).headers_at
    assert not PanelLayout(build_table_input(text.replace(title, "1/2"))).headers_at


def test_reciprocal_title_does_not_separate_nested_groups_in_a_wide_table():
    text = ('<table><tr><td>Item</td><td>Time (s)</td><td>Channel</td><td>Length (mm)</td>'
            '<td>n</td><td>1/P0(×10-4)</td></tr>'
            '<tr><td rowspan="4">AX</td><td rowspan="2">10</td><td>Left</td><td>15</td><td>7</td><td></td></tr>'
            '<tr><td>Right</td><td>18</td><td>8</td><td>4</td></tr>'
            '<tr><td rowspan="2">20</td><td>Left</td><td>24</td><td>9</td><td>6</td></tr>'
            '<tr><td>Right</td><td>21</td><td>5</td><td>3</td></tr></table>')
    claim = record(reference(1, 0, "AX"), reference(3, 3, "24"), reference(0, 3, "mm"),
                   conditions=[reference(3, 1, "20"), reference(3, 2, "Left")])
    run = first_read(text, TASK, backend=Reader([claim]))
    assert not run["result"]["table_results"][0]["issues"]
    row, = run["audit"]["records"]
    assert len({tuple(panel) for panel in row["panels"].values()}) == 1
    header, = row["table_context"]["headers"]
    assert (header["quote"], header["certainty"]) == ("Length (mm)", "possible")


def test_transposed_audit_records_only_metric_in_the_local_block():
    claim = record(reference(0, 3, "AX"), reference(1, 3, "24"), reference(1, 2, "mm"), axis="column")
    audit = first_read(ROTATED, TASK, backend=Reader([claim]))["audit"]
    header, = audit["records"][0]["table_context"]["headers"]
    assert (header["quote"], header["certainty"]) == ("Length (mm)", "possible")
