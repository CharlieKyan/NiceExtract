"""Only complete, readable evidence can support a partial dataset row."""

import json

import pytest

from niceextract import ContextOptions, ExecutionOptions, assemble_dataset, extract
from niceextract.models import BackendResponse
from niceextract.table_routes import build_table_input
from niceextract.verification_sources import reading_uses_unread, unread_ranges


class TableReply:
    name = "synthetic-partial-grid"
    mode = "live"
    output_protocol = "flat-v1"

    def __init__(self, source, *, cite_note=False):
        self.cite_note = cite_note
        cells = {e["quote"].strip(): {"ref": e["ref"], "quote": e["quote"]}
                 for e in build_table_input(source)["entries"]}
        self.records = []
        self.calls = []
        for field, value, header, unit in [("width", "8", "Width (mm)", "mm"), ("load", "17", "Load (N)[^a]", "N")]:
            self.records.append({"record_id": field, "record_type": field, "scope": "individual",
                "scope_sources": [], "anchors": [cells[value]], "statement_basis": "reported",
                "reported_use": "measured", "name_handling": "as_reported", "row_relation": None,
                "source_property": field.capitalize(), "fields": {
                    "entity": {"value": "Unit P", "relation": "row", "sources": [cells["Unit P"]]},
                    "value": {"value": value, "relation": "anchor", "sources": [cells[value]]},
                    "unit": {"value": unit, "relation": "column", "sources": [dict(cells[header], quote=unit)]},
                    "conditions": {"value": header, "relation": "column", "sources": [cells[header]]}}})

    def generate(self, request):
        self.calls.append(request.chunk_id)
        assert request.chunk_id.startswith("table-")
        if self.cite_note:
            entries = json.loads(request.messages[-1]["content"])["table"]["entries"]
            neighboring, = [e for e in entries if e["kind"] == "neighbor_after"]
            self.records[1]["fields"]["conditions"] = {"value": "a model estimate", "relation": "context",
                "sources": [{"ref": neighboring["ref"], "quote": "Unit P load is a model estimate."}]}
        return BackendResponse(text=json.dumps({"records": self.records}))


@pytest.mark.parametrize("policy", ["legacy", "formal", "research"])
@pytest.mark.parametrize("cited, note_marker", [(False, "[^a] "), (True, "[^a] "), (False, "")])
def test_unread_footnote_only_withholds_the_marked_column_and_blocks_reread(tmp_path, policy, cited, note_marker):
    note = note_marker + "Unit P load is a model estimate. Unit Q load was 90."
    source = "| Unit | Width (mm) | Load (N)[^a] |\n|---|---|---|\n| Unit P | 8 | 17 |\n\n" + note
    task = {"prompt_description": "Collect reported measurements for each unit.",
            "field_list": {"name": "Unit name", "width": "Width", "load": "Load"}}
    backend = TableReply(source, cite_note=cited)
    result = extract(source, task, backend=backend, backend_identity="synthetic", table_subject="Named units",
        context=ContextOptions(mode="neighbors" if cited else "none"), progress="quiet",
        max_analysis_calls=1, output_dir=tmp_path,
        execution=ExecutionOptions(adaptive_chunking=False, max_model_calls=1),
        dataset_options={"row_policy": policy, "subject_label_field": "name"})
    assert result.format_status == "partial_execution" and len(backend.calls) == 1
    assert len(result.table_results[0].candidates) == 2
    items = {o["value"]: o for o in result.dataset["observations"]}
    if cited:
        rejected, = result.dataset["lineage"]["quarantined"]
        assert (rejected["value"], rejected["reason"]) == ("17", "evidence_in_unread_source")
        assert "17" not in items
    else:
        assert items["17"]["table_context"]["unread_note_spans"]
        assert not items["17"]["row_ids"] and items["17"]["filing_suppressed"]
    assert not items["8"].get("filing_suppressed") and items["8"]["row_ids"]
    assert not [row for row in result.dataset["rows"] if row.get("load")]

    quote = "Unit Q load was 90."
    review = {"source_sha256": result.source.sha256, "reviewed_by": "synthetic",
              "readings": [{"field": "load", "entity": "Unit Q", "value": "90",
                            "quote": quote, "start": source.index(quote), "end": len(source),
                            "statement_basis": "reported", "reported_use": "measured",
                            "reason": "The archived reread marked this statement as supported."}]}
    dataset = assemble_dataset(source, result.model_dump(mode="json"), result.analysis, reading_review=review,
                               row_policy=policy, subject_label_field="name")
    addition, = [obs for obs in dataset["observations"] if obs["value"] == "90"]
    assert addition["filing_suppressed"] and not addition["row_ids"]
    assert any(row.get("width") == "8" for row in dataset["rows"])
    assert not [row for row in dataset["rows"] if row.get("load")]


def test_statement_boundaries_keep_independent_facts_on_both_sides_of_an_interior_gap():
    source = "A measured 4.2 mm. B measured 2 mm during calibration only. C measured 5 mm."
    start = source.index("during")
    gap = {"chunk_id": "prose-2", "body_segments": [{"start": start, "end": start + len("during")}]}
    bounds = unread_ranges([gap], [], source=source)
    assert bounds == [{"start": source.index("B measured"), "end": source.index("C measured")}]
    assert reading_uses_unread({"table_context": {"condition_context": [{
        "start": 0, "end": 1, "full_claim": {"start": 0, "end": start}}]}}, bounds)
    assert not reading_uses_unread({"related": [{"start": start, "end": start + 1}],
                                     "table_context": {"value": {"start": 0, "end": 1}}}, bounds)


@pytest.mark.parametrize("policy", ["legacy", "formal", "research"])
@pytest.mark.parametrize("indent", ["    ", "\t", ""])
def test_unread_continuation_of_markdown_footnote(tmp_path, policy, indent):
    definition = "[^a]: Additional details about the load measurements follow."
    tail = indent + ("For Unit P that number is simulated, not measured." if indent
                     else "An unrelated unit was used in a later experiment.")
    source = "| Unit | Width (mm) | Load (N)[^a] |\n|---|---|---|\n| Unit P | 8 | 17 |\n\n" + definition + "\n\n" + tail
    task = {"prompt_description": "Collect reported measurements for each unit.",
            "field_list": {"name": "Unit name", "width": "Width", "load": "Load"}}

    class TableAndDefinition(TableReply):
        def generate(self, request):
            if request.chunk_id.startswith("table-"):
                return super().generate(request)
            self.calls.append(request.chunk_id)
            assert definition in request.messages[-1]["content"]
            assert tail.strip() not in request.messages[-1]["content"]
            return BackendResponse(text='{"records":[]}')

    backend = TableAndDefinition(source)
    result = extract(source, task, backend=backend, backend_identity="synthetic", table_subject="Named units",
        context=ContextOptions(mode="none"), progress="quiet", max_analysis_calls=1, output_dir=tmp_path,
        max_chunk_chars=64, execution=ExecutionOptions(adaptive_chunking=False, max_model_calls=2),
        dataset_options={"row_policy": policy, "subject_label_field": "name"})
    assert result.format_status == "partial_execution" and len(backend.calls) == 2
    failure, = result.chunk_failures
    gap, = failure["body_segments"]
    assert source[gap["start"]:gap["end"]].strip() == tail.strip()
    assert any(r.get("width") == "8" for r in result.dataset["rows"])
    reported = any(r.get("load") == "17" for r in result.dataset["rows"])
    load, = [o for o in result.dataset["observations"] if o["value"] == "17"]
    if indent:
        assert not reported
        section, = load["table_context"]["unread_note_spans"]
        assert source[section["start"]:section["end"]].endswith(tail)
        assert load["filing_suppressed"] and not load["row_ids"]
    else:
        assert not load["table_context"].get("unread_note_spans") and not load.get("filing_suppressed")
        if policy == "legacy":
            assert reported
