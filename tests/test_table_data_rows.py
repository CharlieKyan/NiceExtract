"""Synthetic first-pass controls over the unmodified physical table and evidence."""
import json

import pytest

from niceextract import BackendResponse, compare_views, first_read
from niceextract.errors import ConfigurationError
from niceextract.numeric_focus import numeric_focus


TASK = {"columns": ["item", "reading"], "prompt_description": "List the readings of each item."}
HEADER = "|item|reading|\r\n|---|---|\r\n"
SHEET = HEADER + "|α|0|\r\n|β|0|\r\n|γ|fair|\r\n"
HTML = ('<table><tr><td rowspan="2">Unit</td><td colspan="2">Intensity</td></tr>'
        '<tr><td>Left</td><td>Right</td></tr>'
        '<tr><td>A</td><td>4</td><td>8</td></tr>'
        '<tr><td>B</td><td>7</td><td>8</td></tr>'
        '<tr><td>C</td><td>3</td><td>9</td></tr></table>')


class Reader:
    name = "mock-service"

    def __init__(self, *answers):
        self.answers = iter(answers)
        self.payloads = []

    def generate(self, request):
        self.payloads.append(json.loads(request.messages[1]["content"]))
        reply = next(self.answers)
        if isinstance(reply, BackendResponse):
            return reply
        return BackendResponse(text=json.dumps({"records": reply}))


def record(identity, row, column, value):
    ref = {"ref": f"table-0001-r{row:04}-c{column:04}", "quote": value}
    empty = {"value": None, "sources": [], "relation": None}
    return {"record_id": identity, "record_type": "reading",
            "fields": {"value": {"value": value, "sources": [ref], "relation": "anchor"},
                       "entity": empty, "conditions": empty, "unit": empty},
            "anchors": [ref], "scope": "individual", "scope_sources": []}


@pytest.mark.parametrize("strategy", ["original", "chapter", "chapter-batch"])
def test_full_source_is_partitioned_and_budgeted_before_dispatch(strategy):
    backend = Reader([], [])
    options = dict(table_policy="separate", strategy=strategy, table_data_rows=2)
    plan = first_read(SHEET, TASK, check=True, **options)["plan"]
    assert plan["planned_calls"] == 2
    assert plan["coverage"]["covered_characters"] == len(SHEET)
    assert plan["coverage"]["repeated_body_characters"] == 0
    assert [j["table_scope"]["data_rows"] for j in plan["jobs"]] == [[1, 2], [3]]
    with pytest.raises(ConfigurationError, match="max_calls"):
        first_read(SHEET, TASK, backend=backend, max_calls=1, **options)
    assert not backend.payloads
    first_read(SHEET, TASK, backend=backend, max_calls=2, **options)
    assert [r["output_scope"]["data_rows"] for r in backend.payloads] == [[1, 2], [3]]
    for payload in backend.payloads:
        assert payload["table"]["table_source"] == SHEET
        assert payload["output_scope"]["header_rows"] == [0]


def test_header_only_record_retained_separately_without_losing_siblings(tmp_path):
    bad = record("title", 0, 1, "reading")
    good = record("observation", 1, 1, "0")
    good["fields"]["conditions"] = {"value": "reading", "relation": "column", "sources": bad["anchors"]}
    backend = Reader([bad, {"unknown": True}, good])
    run = first_read(SHEET, TASK, table_data_rows=4, backend=backend, output_dir=tmp_path)
    table, = run["result"]["table_results"]
    assert [r["record_id"] for r in table["candidates"]] == ["observation"]
    assert table["parsed"]["record_indices"] == [2]
    assert [r["index"] for r in table["rejections"]] == [1]
    deferred, = run["audit"]["jobs"][0]["deferred"]
    assert deferred["reason"] == "header_value" and deferred["response_index"] == 0
    assert deferred["evidence_scope"] == "explicit_header"
    assert deferred["raw"]["fields"]["value"]["value"] == "reading"
    receipt = json.loads((tmp_path / "initial/table-0001.json").read_text())
    assert receipt["deferred"] == [deferred]
    assert run["audit"]["records"][0]["value_span"]["start"] == SHEET.index("|0|") + 1


def test_header_value_cannot_hide_behind_a_data_anchor():
    bad = record("disguised", 0, 1, "reading")
    bad["anchors"] = record("unrelated", 1, 1, "0")["anchors"]
    run = first_read(SHEET, TASK, table_data_rows=3, backend=Reader([bad]))
    assert run["audit"]["records"] == []
    assert run["audit"]["deferred_count"] == 1 and run["status"] == "needs_check"
    assert run["audit"]["jobs"][0]["check_reason"] == "header_value"
    assert run["audit"]["jobs"][0]["deferred"][0]["evidence_scope"] == "mixed_refs"


def test_all_rejected_records_are_a_format_error_not_an_empty_reply():
    backend = Reader([{"unknown": True}])
    run = first_read(SHEET, TASK, table_data_rows=3, backend=backend)
    receipt, = run["audit"]["jobs"]
    assert receipt["status"] == "partial_format_error"
    assert receipt["recorded"] == 0 and receipt["rejected"] == 1
    assert "check_reason" not in receipt
    assert run["audit"]["coverage"]["unresolved"][0]["reason"] == "partial_format_error"
    assert run["result"]["table_results"][0]["rejections"][0]["raw"] == {"unknown": True}


@pytest.mark.parametrize("value", ["reading", "0", "not cited"])
def test_mixed_header_refs_must_locate_the_actual_value_in_an_anchored_data_cell(value):
    candidate = record("mixed", 0, 1, "reading")
    pair = candidate["anchors"] + record("data", 1, 1, "0")["anchors"]
    candidate["anchors"] = pair
    candidate["fields"]["value"].update(value=value, sources=pair)
    run = first_read(SHEET, TASK, table_data_rows=2, backend=Reader([candidate], []))
    audit = run["audit"]
    if value == "0":
        assert audit["deferred_count"] == 0
        start = SHEET.index("|0|") + 1
        assert audit["records"][0]["value_span"] == {"start": start, "end": start + 1}
    else:
        assert audit["records"] == [] and audit["deferred_count"] == 1
        held, = audit["jobs"][0]["deferred"]
        assert held["evidence_scope"] == "mixed_refs" and held["raw"]["record_id"] == "mixed"


@pytest.mark.parametrize("anchor,source", [("old", "new"), ("new", "old"), ("new", "false quote")])
def test_mixed_header_refs_cannot_borrow_an_uncited_value_from_the_same_cell(anchor, source):
    text = SHEET.replace("|0|", "|old new|", 1)
    candidate = record("mixed", 0, 1, "reading")
    candidate["anchors"] += record("data", 1, 1, anchor)["anchors"]
    binding = candidate["fields"]["value"]
    binding["value"] = "new"
    binding["sources"] += record("data", 1, 1, source)["anchors"]
    audit = first_read(text, TASK, table_data_rows=2, backend=Reader([candidate], []))["audit"]
    assert not audit["records"] and audit["jobs"][0]["deferred"][0]["evidence_scope"] == "mixed_refs"


def test_unmarked_stacked_headings_stay_in_context_and_can_be_reviewed():
    backend = Reader([record("label", 1, 1, "Left"), record("one", 2, 2, "8"),
                      record("two", 3, 2, "8")], [record("three", 4, 1, "3")])
    run = first_read(HTML, TASK, table_data_rows=2, backend=backend)
    assert [p["output_scope"]["data_rows"] for p in backend.payloads] == [[2, 3], [4]]
    assert all(p["output_scope"]["possible_header_rows"] == [0, 1] for p in backend.payloads)
    assert [r["value_span"]["start"] for r in run["audit"]["records"]] == [
        HTML.index(">8<") + 1, HTML.rindex(">8<") + 1, HTML.index(">3<") + 1]
    assert run["audit"]["jobs"][0]["deferred"][0]["raw"]["record_id"] == "label"
    assert run["audit"]["jobs"][0]["deferred"][0]["evidence_scope"] == "possible_header"
    assert all(c["content_hint"] == "possible_header" for c in run["audit"]["cells"] if c["row"] < 2)
    assert run["audit"]["requires_review"]


def test_column_index_carries_both_heading_levels_and_exact_cells_for_this_batch():
    backend = Reader([], [])
    first_read(HTML, TASK, table_data_rows=2, backend=backend)
    first, second = [p["output_scope"]["column_index"] for p in backend.payloads]
    title = ["table-0001-r0000-c0001", "Intensity"]
    assert first[1]["headers"] == [title, ["table-0001-r0001-c0001", "Left"]]
    assert first[2]["headers"] == [title, ["table-0001-r0001-c0002", "Right"]]
    assert first[2]["cells"] == [["table-0001-r0002-c0002", "8"], ["table-0001-r0003-c0002", "8"]]
    assert second[2] == {"headers": first[2]["headers"], "cells": [["table-0001-r0004-c0002", "9"]]}
    for payload in backend.payloads:
        entries = {e["ref"]: e for e in payload["table"]["entries"]}
        for column in payload["output_scope"]["column_index"]:
            for ref, quote in column["headers"] + column["cells"]:
                entry = entries[ref]
                assert quote == entry["quote"] == HTML[entry["start"]:entry["end"]]


@pytest.mark.parametrize("reading", ["−1.5", "<span>12.4</span>", r"$\mathrm{12}$",
                                     r'<span class="n">\(\mathbf{−1.8}\)</span>'])
def test_merged_first_group_with_actual_measurements_is_not_a_heading(reading):
    text = HTML.replace("Right", reading)
    plan = first_read(text, TASK, table_data_rows=1, check=True)["plan"]
    assert plan["jobs"][0]["table_scope"]["possible_header_rows"] == []
    assert plan["jobs"][0]["table_scope"]["data_rows"] == [0, 1]
    assert plan["planned_calls"] == 4  # The rowspan is indivisible.


def test_group_is_moved_to_a_fresh_request_if_it_would_overflow_the_limit():
    source = ('<table><tr><th>Room</th><th>Reading</th></tr>'
              '<tr><td>East</td><td>0</td></tr>'
              '<tr><td rowspan="2">West</td><td>20</td></tr>'
              '<tr><td>21</td></tr></table>')
    plan = first_read(source, TASK, table_data_rows=2, check=True)["plan"]
    assert [j["table_scope"]["data_rows"] for j in plan["jobs"]] == [[1], [2, 3]]


def test_row_label_remains_usable_and_trailing_heading_band_is_not_dispatched():
    source = ('<table><tr><th>Room</th><th>Reading</th></tr>'
              '<tr><th scope="row">East</th><td>0</td></tr>'
              '<tr><th>Room</th><th>Reading</th></tr></table>')
    answer = record("source-name", 1, 0, "East")
    answer["record_type"] = "item"
    backend = Reader([answer])
    run = first_read(source, TASK, backend=backend, table_data_rows=1)
    assert len(backend.payloads) == 1 and backend.payloads[0]["output_scope"]["data_rows"] == [1]
    assert run["audit"]["records"][0]["value_span"]["start"] == source.index("East")


def test_header_only_table_remains_auditable_without_a_request():
    backend = Reader()
    run = first_read(HEADER, TASK, table_data_rows=1, backend=backend, max_calls=0)
    assert not backend.payloads and run["plan"]["planned_calls"] == run["result"]["run"]["chunk_count"] == 0
    assert run["audit"]["jobs"][0]["status"] == "header_only"
    assert run["audit"]["coverage"]["processed_body_characters"] == 0
    more = first_read(HEADER, TASK, table_data_rows=1, backend=backend, focus_from=run, view="facts")
    assert more["audit"]["job_statuses"] == {"header_only": 1}


def test_focus_rejects_a_changed_row_assignment_even_when_the_limit_is_unchanged():
    direct = first_read(SHEET, TASK, table_data_rows=2, backend=Reader([], []))
    del direct["audit"]["plan_sha256"]  # A legacy report must still match the fresh plan.
    direct["plan"]["jobs"][0]["table_scope"]["data_rows"] = [2]
    with pytest.raises(ConfigurationError, match="assignments"):
        first_read(SHEET, TASK, table_data_rows=2, view="facts", focus_from=direct, check=True)


@pytest.mark.parametrize("status,rows,received", [("ready", [], "header_only"),
                                                   ("header_only", [1], "header_only"),
                                                   ("header_only", [], "check_empty")])
def test_focus_requires_agreement_on_header_only_jobs(status, rows, received):
    direct = first_read(HEADER, TASK, table_data_rows=1, backend=Reader())
    audit, plan = direct["audit"], direct["plan"]
    del audit["plan_sha256"], audit["evidence_sha256"]
    plan["jobs"][0]["status"] = status
    plan["jobs"][0]["table_scope"]["data_rows"] = rows
    audit["jobs"][0]["status"] = received
    audit["job_statuses"] = {received: 1}
    with pytest.raises(ConfigurationError, match="header-only"):
        numeric_focus(HEADER, plan, audit)


def test_truncated_batch_is_visible_and_does_not_replace_sibling_output():
    backend = Reader(BackendResponse(text='{"records":[]}', finish_reason="length"), [record("last", 3, 1, "fair")])
    run = first_read(SHEET, TASK, backend=backend, table_data_rows=2)
    assert [j["status"] for j in run["audit"]["jobs"]] == ["failed", "observed"]
    assert run["result"]["chunk_failures"][0]["code"] == "truncated_response"
    assert run["plan"]["jobs"][0]["table_scope"]["data_rows"] == [1, 2]
    assert run["audit"]["records"][0]["value_span"]["start"] == SHEET.index("fair")


def test_foreign_refs_are_retained_with_their_original_number_after_deferring_a_header():
    records = [record("header", 0, 1, "reading"), record("foreign", 3, 1, "fair"), record("valid", 1, 1, "0")]
    run = first_read(SHEET, TASK, table_data_rows=2, backend=Reader(records, []))
    table = run["result"]["table_results"][0]
    assert table["parsed"]["record_indices"] == [2]
    rejected, = table["rejections"]
    assert rejected["index"] == 1 and rejected["raw"]["record_id"] == "foreign"
    assert rejected["errors"][0]["type"] == "anchor_outside_window"
    assert run["audit"]["jobs"][0]["deferred"][0]["response_index"] == 0


def test_first_text_row_is_not_assumed_to_be_a_header_or_removed_by_default():
    source = ('<table><tr><td>Room</td><td>Warm</td></tr>'
              '<tr><td>East</td><td>0</td></tr></table>')
    old = first_read(source, TASK, check=True)["plan"]
    assert old["planned_calls"] == 1 and "table_data_rows" not in old
    assert "table_scope" not in old["jobs"][0]
    run = first_read(source, TASK, table_data_rows=1, backend=Reader([record("label", 0, 1, "Warm")], []))
    assert run["audit"]["records"][0]["value_span"]["start"] == source.index("Warm")


def test_incompatible_readouts_cannot_be_mixed():
    first = first_read(SHEET, TASK, table_data_rows=3, backend=Reader([]))
    second = first_read(SHEET, TASK, table_data_rows=4, view="facts", backend=Reader([]))
    with pytest.raises(ValueError):
        compare_views([first["audit"], second["audit"]])
    with pytest.raises(ConfigurationError):
        first_read(SHEET, TASK, focus_from=first, view="facts", check=True, table_data_rows=4)


@pytest.mark.parametrize("options", [{"table_data_rows": 0}, {"table_data_rows": True}, {"table_data_rows": 2.0},
                                     {"table_data_rows": 2, "strategy": "chapter"},
                                     {"table_data_rows": 2, "table_policy": "inline"}])
def test_limits_and_table_mode_are_checked(options):
    with pytest.raises(ConfigurationError):
        first_read(SHEET, TASK, check=True, **options)
