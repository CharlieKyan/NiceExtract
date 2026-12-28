"""A marked footnote can qualify a result only on its own table and header axis."""

import pytest

from niceextract.dataset_citation import check_reading
from niceextract.dataset_io import _annotation_items
from niceextract.dataset_resolution_table import TablePaths, reconcile_table_unit
from niceextract.structure import build_structure
from niceextract.table_routes import build_table_input


def measurement(*, marker="a", note="Read after 8 hours.", quoted=None, middle="2 × 105",
                header="Travel (mm)a", unit="mm", between="", relation="column", condition_header=None):
    source = (
        "<table><tr><td>Gauge</td><td>Cycles</td><td>" + header + "</td></tr>"
        "<tr><td>Unit P</td><td>" + middle + "</td><td>3</td></tr>"
        "<tr><td>Unit Q</td><td>400</td><td>9</td></tr></table>\n\n"
        + between + "<sup>" + marker + "</sup>" + note
    )
    doc = build_structure(source)
    entries = build_table_input(source, structure=doc)["entries"]
    def cell(quote):
        e, = (e for e in entries if e["quote"] == quote)
        return {**e, "selected_start": e["start"], "selected_end": e["end"], "selected_quote": e["quote"]}
    cited = quoted or note
    start = source.index(cited, source.index("</table>"))
    end = start + len(cited)
    ref = {"ref": "neighbor_after", "kind": "neighbor_after", "selected_start": start,
           "selected_end": end, "selected_quote": cited}
    selected_header = cell(condition_header or header)
    resolved = {"value": [cell("3")], "entity": [cell("Unit P")], "unit": [cell(header)],
                "conditions": [selected_header, ref]}
    record = {"scope": "individual", "resolved_fields": resolved, "fields": {"conditions": {"relation": relation}}}
    mismatch = selected_header if relation == "context" else ref
    obs = {"entity": "Unit P", "value": "3", "unit": unit, "source_kind": "table",
           "source_evidence": [{"fields": [key], "span": {"start": s["start"], "end": s["end"]},
                                "quote": s["quote"]} for key in ("unit", "value") for s in resolved[key]],
           "blockers": [{"code": "relation_geometry_mismatch", "field": "conditions",
                         "source": {"ref": mismatch["ref"], "quote": mismatch["selected_quote"]}}]}
    path = TablePaths(source, doc).path(obs, record, doc.tables[0].table_id)
    checked = reconcile_table_unit(obs, path)
    citation = check_reading(source, {**checked, "table_context": path}, allow_search=False)
    return path, checked, citation


@pytest.mark.parametrize("relation", ["column", "context"])
def test_mixed_heading_and_note_keep_original_evidence_and_warning(relation):
    path, obs, citation = measurement(relation=relation)
    assert path["owner"]["quote"] == "Unit P"
    assert path["condition_context"][0]["quote"] == "Read after 8 hours."
    assert obs["blockers"] == [] and obs["archived_blockers"] == obs["resolved_table_checks"]
    assert citation["citation_status"] == "located"
    assert [e["quote"] for e in citation["citation_evidence"]] == ["3", "Travel (mm)a"]


@pytest.mark.parametrize("changes", [
    {"marker": "b"},
    {"note": "Local protocol. <sup>b</sup>Read after 8 hours.", "quoted": "Read after 8 hours."},
    {"note": "For Unit Q: read after 8 hours.", "quoted": "read after 8 hours."},
    {"note": "For unit q: read after 8 hours.", "quoted": "read after 8 hours."},
    {"note": "Do not read after 8 hours.", "quoted": "read after 8 hours."},
    {"note": "For the last row: read after 8 hours.", "quoted": "read after 8 hours."},
    {"note": "Read after 8 hours for controls only; others ran for 4 hours.", "quoted": "Read after 8 hours"},
    {"note": "For individual groups: read after 8 hours.", "quoted": "read after 8 hours."},
    {"note": "When heated, read after 8 hours.", "quoted": "read after 8 hours."},
    {"note": "Read after 8 hours, provided the chamber is dry.", "quoted": "Read after 8 hours"},
    {"note": "Read after 8 hours, except for the last group.", "quoted": "Read after 8 hours"},
    {"note": "Read after 8 hours. This applies to cooled samples.", "quoted": "Read after 8 hours."},
    {"note": "Read after 8 hours. This interval represents the wait for cooled parts.", "quoted": "Read after 8 hours."},
    {"note": "Read after 8 hours. This instruction means that heated units use the previous interval.",
     "quoted": "Read after 8 hours."},
    {"note": "Unheated readings used a different schedule. Read after 8 hours.", "quoted": "Read after 8 hours."},
    {"between": "Text about another experiment.\n\n"},
    {"middle": "second panel"},
    {"relation": "context", "condition_header": "Cycles"},
    {"relation": "context", "condition_header": "2 × 105"},
    {"relation": "column", "condition_header": "2 × 105"},
])
def test_other_scope_never_clears_the_original_warning(changes):
    path, obs, citation = measurement(**changes)
    assert path.get("qualifier_gap") or path.get("gap")
    assert obs["blockers"] and citation["citation_status"] == "unverified"


def test_linked_note_does_not_validate_a_different_unit():
    _, _, citation = measurement(header="Travel (cm)a")
    assert citation["citation_status"] == "unverified"


@pytest.mark.parametrize(("note", "quoted"), [
    ("Read after 8 hours. This applies to cooled samples.", None),
    ("Read after 8 hours. AX denotes horizontal displacement.", "Read after 8 hours."),
])
def test_complete_note_or_condition_with_separate_legend_is_traceable(note, quoted):
    path, obs, citation = measurement(note=note, quoted=quoted)
    selected, = path["condition_context"]
    assert selected["quote"] == (quoted or note)
    assert selected["note_end"] - selected["note_start"] == len(note)
    assert obs["blockers"] == [] and citation["citation_status"] == "located"


def test_semicolon_condition_keeps_the_entire_original_sentence_in_the_delivered_reading():
    sentence = "The chamber stays at 4 °C; read after 8 hours."
    path, obs, citation = measurement(note=sentence, quoted="read after 8 hours.")
    proof, = path["condition_context"]
    original = proof["full_claim"]
    assert original["quote"] == sentence and original["end"] - original["start"] == len(sentence)
    observation = {**obs, "table_context": path, "conditions": "8 hours", "observation_id": "obs1"}
    item, = _annotation_items("3", [observation], "Unit P", series=False, research=True)
    assert sentence in item["conditions"] and observation["conditions"] == "8 hours"
    assert citation["citation_status"] == "located" and not obs["blockers"]


@pytest.mark.parametrize("transpose", [False, True])
@pytest.mark.parametrize("attached", [False, True])
def test_mark_on_a_single_reading_stays_with_its_own_cell(transpose, attached):
    rows = [["Gauge", "Width (mm)"], ["P", "7[^a]"], ["Q", "7"]]
    if transpose:
        rows = list(zip(*rows))
    body = "<table>" + "".join("<tr>" + "".join(f"<td>{v}</td>" for v in row) + "</tr>" for row in rows) + "</table>"
    note = "Read after cooling."
    if attached:
        source = body + "\n[^a]: " + note
        meta = [{"type": "table", "table_body": body, "table_footnote": ["[^a]: " + note]}]
    else:
        source = body + "\n[^z]: A different note.\n[^a]: " + note
        meta = None
    table = build_structure(source, mineru_content=meta)
    assert bool(table.tables[0].footnotes) == attached
    entries = build_table_input(source)["entries"]
    def select(label):
        e, = (e for e in entries if e["quote"] == label)
        return {**e, "selected_start": e["start"], "selected_end": e["end"], "selected_quote": e["quote"]}
    after = {"ref": "neighbor_after", "kind": "neighbor_after", "selected_quote": note,
             "selected_start": source.index(note), "selected_end": len(source)}
    for label, reading in (("P", "7[^a]"), ("Q", "7")):
        for with_note in (True, False):
            fields = {"entity": [select(label)], "value": [select(reading)], "unit": [select("Width (mm)")],
                      "conditions": [after] if with_note else []}
            record = {"scope": "individual", "fields": {}, "resolved_fields": fields}
            obs = {"entity": label, "source_kind": "table", "value": "7", "unit": "mm",
                   "source_evidence": [{"fields": [k], "span": {"start": e["start"], "end": e["end"]},
                                        "quote": e["quote"]} for k in ("value", "unit") for e in fields[k]]}
            path = TablePaths(source, table).path(obs, record, table.tables[0].table_id)
            checked = check_reading(source, {**obs, "table_context": path}, allow_search=False)
            assert (checked["citation_status"] == "located") is ((label == "P") == with_note)
