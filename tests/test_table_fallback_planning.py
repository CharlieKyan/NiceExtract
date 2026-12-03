"""Source ownership and route identity for bounded tables with damaged grids."""
from attestextract.contextual_chunking import coverage_report
from attestextract.document_routing import routing_revision, table_fallbacks, table_input_for_chunk
from attestextract.models import ContextOptions, ExecutionOptions, GenerationOptions, SourceSpan, TaskSpec
from attestextract.planning import plan_chunks, split_chunk
from attestextract.structure import build_structure


TASK = TaskSpec.model_validate({
    "name": "synthetic readings", "record_types": {"sample": {"fields": {"value": {"type": "string"}}}}
})
BROKEN = "<table><tr><td>α</td><td>β</td></tr><tr><td>γ</td></tr></table>"
GOOD = "| Object | Value |\n| --- | --- |\n| A | 7 |\n"


def plan(text, structure, max_chars=6000):
    return plan_chunks(text, TASK, GenerationOptions(), ExecutionOptions(),
                       max_chars=max_chars, table_mode="auto", structure=structure,
                       context=ContextOptions(mode="neighbors"))


def test_mixed_tables_keep_original_ids_and_disjoint_evidence():
    source = "Before.\n\n" + BROKEN + "\n\nMiddle.\n\n" + GOOD + "\nAfter."
    structure = build_structure(source)
    structure.tables[0].page_idx = 2
    # MinerU aligned a caption to the wrong source location inside the damaged table.
    cell_text = source.index("α")
    structure.tables[1].captions.append(SourceSpan(start=cell_text, end=cell_text + 1))
    chunks = plan(source, structure)
    assert [c.chunk_id for c in chunks] == [
        "prose-0001", "fallback-0001", "prose-0002", "table-0002", "prose-0003"]
    start = source.index("<table>")
    stop = start + len(BROKEN)
    assert table_fallbacks(structure, "auto") == [
        dict(table_id="table-0001", page=3, start=start, end=stop, reason="incomplete_html_grid", route="text_review")]
    assert table_fallbacks(structure, "text") == []
    assert chunks[1].text.strip() == BROKEN
    assert not chunks[1].context_segments
    assert "α" not in chunks[3].text
    assert table_input_for_chunk(source, chunks[1], structure) is None
    entries = table_input_for_chunk(source, chunks[3], structure)["entries"]
    assert any(entry["quote"] == "7" for entry in entries)
    assert all(source[e["start"]:e["end"]] == e["quote"] for e in entries)
    assert all(e["end"] <= start or e["start"] >= stop for e in entries)
    report = coverage_report(source, chunks)
    assert (report["covered_characters"], report["repeated_body_characters"]) == (len(source), 0)
    assert routing_revision(structure) != routing_revision(build_structure(GOOD))


def test_all_invalid_markdown_is_raw_text_including_split_and_retry():
    source = "| Object | Value |\n| --- | --- |\n" + "| A | 123 | extra |\n" * 24
    structure = build_structure(source)
    assert table_fallbacks(structure, "auto")[0]["reason"] == "invalid_markdown_column_count"
    chunks = plan(source, structure, max_chars=110)
    assert len(chunks) > 1
    assert [c.chunk_id for c in chunks] == [f"fallback-0001.{i}" for i in range(1, len(chunks) + 1)]
    assert "".join(c.text for c in chunks) == source
    retry = split_chunk(source, chunks[0], min_chars=1, structure=structure)
    assert len(retry) > 1
    assert "".join(c.text for c in retry) == chunks[0].text
    assert all(c.chunk_id.startswith(chunks[0].chunk_id + ".") for c in retry)
    assert coverage_report(source, retry + chunks[1:])["repeated_body_characters"] == 0


def test_unclosed_table_preserves_prefix_and_quarantines_uncertain_suffix():
    source = "Before.\n<table><tr><td>3</td></tr>\nLater paragraphs."
    structure = build_structure(source)
    prefix, remainder = plan(source, structure)
    assert prefix.chunk_id == "prose-0001" and prefix.text.strip() == "Before."
    assert remainder.chunk_id == "fallback-0001" and remainder.text == source[source.index("<table>"):]
    assert table_fallbacks(structure, "auto") == [
        dict(table_id="table-0001", start=source.index("<table>"), end=len(source), page=None,
             reason="unclosed_html_table_to_eof", route="text_review")]
