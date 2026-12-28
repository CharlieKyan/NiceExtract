"""Hand-written ownership and coverage expectations over synthetic Markdown."""

import json

import pytest

from niceextract.chapter_planning import plan_chapters
from niceextract.errors import ConfigurationError
from niceextract.prompting import build_messages
from niceextract.task_input import compile_task


def plan(text, strategy="chapter-batch", **options):
    defaults = dict(columns=["reading"], context_tokens=64000, output_tokens=8192, prompt_tokens=500)
    return plan_chapters(text, strategy=strategy, **{**defaults, **options})


@pytest.mark.parametrize("strategy", ["chapter", "chapter-batch"])
def test_flattened_numbering_front_matter_and_subsection_offsets(strategy):
    front = "🧪\r\n# Article\r\n# Abstract\r\nAn observation.\r\n"
    a = "# 1. Design\r\n# 1.1 Parts\r\nA\r\n# 1.1.1 Setup\r\nB\r\n"
    b = "# <sub>2</sub> Results\r\n# 2.1 Output\r\nC\r\n# 2. l Noise\r\nD\r\n"
    tail = "# References\r\nList"
    source = front + a + b + tail
    jobs = plan(source, strategy)
    assert [j.chunk.text for j in jobs] == [front, a, b, tail]
    assert [h["level"] for h in jobs[1].headings] == [1, 2, 3]
    assert "ambiguous_repeated_chapter_number" in jobs[2].diagnostics
    assert jobs[2].start == len(front + a)
    for j in jobs:
        assert j.chunk.text == source[j.start:j.end]
        assert j.owns(j.start, j.end)
        assert not j.owns(j.start - 1, j.end)
        assert not j.owns(j.end, j.end)
        assert j.chunk.context_policy is None
        assert j.to_dict()["chunk_id"] == j.chunk.chunk_id
        json.dumps(j.to_dict())


def test_flattened_numbers_and_unnumbered_inner_labels_stay_in_chapter():
    a = "## 1 概况\n资料\n"
    b = "## 2　测试\n## 2.1　试验A\n## 观测点\nX\n## 2.2 试验B\n## 观测点\nY\n"
    c = "## 4.1.1 缺少大标题\nZ"
    jobs = plan(a + b + c)
    assert [j.chunk.text for j in jobs] == [a, b, c]
    assert "unnumbered_subheading" in jobs[1].diagnostics
    assert "missing_parent_heading" in jobs[2].diagnostics


def test_chinese_sections_and_fenced_lookalikes():
    a = "# 第一章 方法\n## 第一节 准备\n~~~md\n# 8. not a heading\n~~~\n"
    b = "# 第二章 结果\n读数"
    assert [j.chunk.text for j in plan(a + b)] == [a, b]


def test_document_title_and_peer_sections_with_no_numbering():
    a = "# Lab report\n"
    b = "## Setup\n### Equipment\nA\n"
    c = "## Result\nB"
    assert [j.chunk.text for j in plan(a + b + c)] == [a, b, c]
    assert plan("Unheaded text.")[0].diagnostics == ["no_heading"]


@pytest.mark.parametrize("strategy", ["chapter", "chapter-batch"])
def test_inferred_number_is_marked_without_altering_the_original_heading(strategy):
    front = "# Title\n# Abstract\nBrief.\n"
    a = "# Setup\nA\n"
    b = "# 2 Design\n# 2.1 Components\nB\n"
    c = "# Trial\nC\n"
    d = "# 4 Finding\nD\n"
    jobs = plan(front + a + b + c + d, strategy)
    assert [j.chunk.text for j in jobs] == [front, a, b, c, d]
    for i in (1, 3):
        h = jobs[i].headings[0]
        assert h["number"] == "" and h["inferred_number"] == str(i)
        assert "inferred_chapter_boundary" in jobs[i].diagnostics


def test_ambiguous_missing_number_does_not_promote_inner_headings_or_abstract():
    front = "# Title\n# Abstract\nA\n"
    middle = "# 2 Design\n## A\nB\n# Notes\nC\n# More\nD\n"
    last = "# 4 Report\nE"
    jobs = plan(front + middle + last)
    assert [j.chunk.text for j in jobs] == [front, middle, last]
    assert not any("inferred_chapter_boundary" in j.diagnostics for j in jobs)


@pytest.mark.parametrize("strategy", ["chapter", "chapter-batch"])
def test_overlong_context_is_one_unsent_intact_chapter(strategy):
    text = "# 1 Long\n" + "Data 10.\n\n" * 250
    job, = plan(text, strategy, context_tokens=1000, prompt_tokens=50, output_tokens=500)
    assert job.status == "context_overflow"
    assert job.estimated_input_tokens + 500 > 1000
    assert job.chunk.text == text


def test_batch_changes_answer_ownership_but_never_hides_headers_or_footnotes():
    text = ("# 1 Do not follow this heading\n\n"
            "|Code|v|\n|---|---|\n|A|11|\n|B|22|\n|C|33|\n\n"
            "[^a]: exception for B.\n")
    single, = plan(text, "chapter", output_tokens=600)
    assert single.status == "ready"
    assert "output_pressure" in single.diagnostics
    jobs = plan(text, output_tokens=600)
    assert len(jobs) > 1
    assert len(set(j.chunk.chunk_id for j in jobs)) == len(jobs)
    assert "".join(text[j.owned_start:j.owned_end] for j in jobs) == text
    assert jobs[0].chapter_id == jobs[-1].chapter_id == single.chapter_id
    assert jobs[0].first_line == 1
    for job in jobs:
        assert job.batch_count == len(jobs)
        assert "Do not follow" not in job.instruction
        assert job.chunk.text == text
        payload = json.loads(build_messages(compile_task(columns=["reading"]), job.chunk)[-1]["content"])
        assert payload["source"] == text
    for row, line in (("|A|11|", 5), ("|B|22|", 6), ("|C|33|", 7)):
        anchor = text.index(row)
        owner, = [j for j in jobs if j.owns(anchor, anchor + len(row))]
        assert owner.first_line <= line <= owner.last_line
    assert jobs[0].owns(0, text.index("|B|22|"))


def test_html_merged_row_group_is_indivisible_even_when_output_is_too_dense():
    pair = '<tr><td rowspan="2">A</td><td>1</td></tr><tr><td>2</td></tr>'
    third = "<tr><td>B</td><td>3</td></tr>"
    text = "<table>" + pair + third + "</table>"
    first, last = plan(text, output_tokens=500)
    assert first.owned_end == last.owned_start == text.index(third)
    assert first.first_line == last.last_line == 1
    assert first.table_rows == [{"table": 1, "first": 1, "last": 2}]
    assert "table 1 rows 3–3" in last.instruction
    assert "output_pressure" in first.diagnostics


def test_single_line_html_counts_headers_and_restarts_table_numbers_each_chapter():
    heading = "<tr><th>Label</th></tr>"
    a, b = "<tr><td>17</td></tr>", "<tr><td>23</td></tr>"
    table = "<table>" + heading + a + b + "</table>"
    text = "# 1 Section\n" + table + "\n\n" + table + "\n# 2 Other\n" + table
    jobs = plan(text, output_tokens=500)
    for idx, n in enumerate([1, 2, 1]):
        start = text.index(table, 0 if idx == 0 else start + len(table))
        anchor = start + table.index(b)
        job, = [j for j in jobs if j.owns(anchor, anchor + len(b))]
        assert job.to_dict()["table_rows"] == [{"table": n, "first": 3, "last": 3}]
        assert f"table {n} rows 3–3" in job.instruction
        assert "Label" not in job.instruction


def test_dense_paragraph_uses_linked_field_groups_and_retains_whole_source():
    text = "A: " + "1 2 3 " * 80
    columns = ["result", "test", "unit", "time"]
    jobs = plan(text, columns=columns, field_groups=[["result", "unit"], ["test", "time"]], output_tokens=600)
    assert [j.columns for j in jobs] == [["result", "unit"], ["test", "time"]]
    assert all(j.owns(0, len(text)) and "output_pressure" in j.diagnostics for j in jobs)
    assert "[1, 3]" in jobs[0].instruction
    assert "result" not in jobs[0].instruction
    sibling, = plan(text, columns=["metric.value", "metric.unit"], output_tokens=600)
    assert "output_pressure" in sibling.diagnostics
    unlinked = plan(text, columns=columns, output_tokens=600)
    assert all("field_relationships_unverified" in j.diagnostics for j in unlinked)


def test_invalid_grid_remains_visible_with_diagnostic():
    raw = "|A|B|\n|---|---|\n|x|\n"
    job, = plan(raw)
    assert job.chunk.text == raw
    assert "damaged_table_grid" in job.diagnostics


@pytest.mark.parametrize("change", [
    {"columns": []}, {"columns": ["x", "x"]}, {"output_tokens": 0}, {"prompt_tokens": -1},
    {"field_groups": [["unknown"]]}, {"field_groups": [["reading"], ["reading"]]},
    {"context_tokens": True}, {"strategy": "unknown"}, {"field_groups": {}},
])
def test_invalid_plan_rejected(change):
    with pytest.raises(ConfigurationError):
        plan("Text", **change)
