import json

import pytest

from attestextract import ExtractionResult, extract
from attestextract.backends import ReplayBackend
from attestextract.pdf_evidence import document_from_mineru
from attestextract.reporting import render_markdown_report


PDF_HASH = "a" * 64


def text_block(text, *, kind="text"):
    return {"type": "text", "lines": [{"spans": [{"type": kind, "content": text}]}]}


def table_block(html):
    return {"type": "table", "blocks": [{"type": "table_body", "lines": [
        {"spans": [{"type": "table", "html": html}]}]}]}


def converted(markdown, content, physical):
    middle = {"pdf_info": [{"page_idx": i, "preproc_blocks": blocks}
                           for i, blocks in enumerate(physical)]}
    return document_from_mineru(markdown, source_name="synthetic.pdf", pdf_sha256=PDF_HASH,
                                content=content, middle=middle)


def test_verified_prose_and_caption_locations_round_trip_through_public_extract():
    paragraph = "样品甲在 20 ℃ 时容量为 12.5。"
    caption = "图二：乙样品的独立测量。"
    text = paragraph + "\r\n\r\n" + caption
    document = converted(text, [{"type": "text", "text": paragraph, "page_idx": 0},
                                {"type": "image", "image_caption": [caption], "page_idx": 1}],
                         [[text_block(paragraph)], [text_block(caption)]])
    task = {"name": "Synthetic PDF", "record_types": {"reading": {"fields": {"value": {"type": "string"}}}}}
    records = [{"record_type": "reading", "fields": {"value": {"value": quote, "quote": quote}}}
               for quote in ["12.5", "乙样品"]]
    result = extract(document, task, backend=ReplayBackend([json.dumps({"records": records}, ensure_ascii=False)],
                                                            output_protocol="native-v1"))
    loaded = ExtractionResult.model_validate_json(result.model_dump_json())
    assert loaded.pdf_source.sha256 == PDF_HASH
    for candidate, expected in zip(loaded.candidates, [1, 2], strict=True):
        evidence = candidate.fields["value"].evidence
        assert text[evidence.start:evidence.end] == evidence.quote
        assert loaded.pdf_source.page_for(evidence.start, evidence.end) == expected
    report = render_markdown_report(loaded)
    assert "PDF 第 1 页" in report and "PDF 第 2 页" in report


def test_table_and_repeated_values_stay_bound_to_their_physical_page():
    table = "<table><tr><th rowspan=\"2\">A</th><th>量</th></tr><tr><td>12.5</td></tr></table>"
    prose = "Study B recorded 12.5."
    text = table + "\n\n" + prose
    document = converted(text, [{"type": "table", "table_body": table, "page_idx": 0},
                                {"type": "text", "text": prose, "page_idx": 1}],
                         [[table_block(table)], [text_block(prose)]])
    source = document.structure.pdf_source
    assert document.structure.tables[0].page_idx == 0
    start = text.index("12.5")
    assert source.page_for(start, start + 4) == 1
    start = text.rindex("12.5")
    assert source.page_for(start, start + 4) == 2
    assert source.page_for(0, len(text)) is None
    empty = json.dumps({"records": []})
    task = {"name": "Synthetic", "record_types": {"reading": {"fields": {"value": {"type": "string"}}}}}
    result = extract(document, task, backend=ReplayBackend([empty, empty], output_protocol="native-v1"))
    assert len(result.table_results) == 1
    report = render_markdown_report(result)
    assert any("12.5".replace(".", "\\.") in line and "PDF 第 1 页" in line for line in report.splitlines())


def test_merged_html_and_ambiguous_prose_do_not_inherit_first_page():
    first = "<table><tr><td>甲</td></tr></table>"
    last = "<table><tr><td>乙</td></tr></table>"
    merged = "<table><tr><td>甲</td></tr><tr><td>乙</td></tr></table>"
    text = "相同\n\n" + merged
    content = [{"type": "table", "table_body": merged, "page_idx": 0, "bbox": [0, 0, 1, 1]},
               {"type": "text", "text": "相同", "page_idx": 0}]
    doc = converted(text, content, [[table_block(first), text_block("相同")],
                                    [table_block(last), text_block("相同")]])
    assert doc.structure.pdf_source.locations == []
    assert doc.structure.tables[0].page_idx is None
    assert doc.structure.tables[0].bbox is None


def test_invalid_artifact_page_numbers_are_rejected():
    with pytest.raises(ValueError, match="existing PDF page"):
        converted("A", [{"type": "text", "text": "A", "page_idx": 2}], [[text_block("A")]])
