"""Check research-facing views without trusting values, model text or markup."""

import csv
from html.parser import HTMLParser
import json

from niceextract.joint_export import write_dataset, write_index


class Tags(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        assert tag not in {"script", "img", "iframe", "form", "object", "svg"}
        if tag == "a":
            self.links.append(dict(attrs)["href"])


def _data():
    quote = 'Unit AX delivered 19 V. <script>alert(42)</script>'
    ref = {"start": 7, "end": 7 + len(quote), "quote": quote}
    return {
        "schema": ["unit", "voltage", "time", "逐格原文摘录"],
        "subject_label_field": "unit", "identity_fields": ["unit"],
        "rows": [{"unit": "AX", "voltage": "19", "time": "3", "逐格原文摘录": None}],
        "lineage": {"rows": [{"row_id": "r", "subject_label": "AX",
            "cells": {"unit": ["v", "t"], "voltage": ["v"], "time": ["t"]},
            "grades": {"voltage": "A", "time": "B"},
            "reasons": {"voltage": "已核对", "time": "未核实单位"}}]},
        "observations": [
            {"observation_id": "v", "field": "voltage", "entity": "AX", "value": "19", "unit": "V",
             "delivery": "confirmed", "citation_evidence": [ref]},
            {"observation_id": "t", "field": "time", "entity": "AX", "value": "3", "delivery": "provisional"},
            {"observation_id": "c", "field": "time", "entity": "BX", "value": "<img src=x>",
             "grade_reason": "用途冲突", "delivery": "detail"}],
        "coverage_gaps": [{"priority": 2, "reason": "<svg>检查成员", "subject": "AX", "field": "time"}],
        "not_comparable": [{"id": "b7", "partner": "blue", "reason": "未提供旧版关系"}],
        "unread_ranges": [{"start": 801, "end": 899}], "extraction_status": "partial",
    }


def _csv(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def test_quality_report_is_local_escaped_and_has_cell_evidence(tmp_path):
    output = write_dataset(_data(), tmp_path / "result")
    page = (output / "quality.html").read_text("utf8")
    parser = Tags()
    parser.feed(page)
    assert parser.links and all((output / link).is_file() for link in parser.links)
    for phrase in ("A 级 · 1 格", "B 级 · 1 格", "C 级 · 1 条", "部分完成", "801", "899",
                   "单位", "脚注", "用途冲突", "先人工核对", "旧门槛", "未提供旧版关系",
                   "请勿执行", "检查成员", "[7,", "Unit AX", "&lt;script&gt;", "&lt;img"):
        assert phrase in page
    main, = _csv(output / "main.partial.csv")
    enriched, = _csv(output / "main.partial.annotated.csv")
    assert "Unit AX" in enriched.pop("逐格原文摘录_")
    assert enriched == main and main["time"] == "3" and main["逐格原文摘录"] == ""
    strict, = _csv(output / "strict.partial.csv")
    assert strict["time"] == "" and strict["voltage"] == "19"
    assert json.loads((output / "coverage.json").read_text("utf8"))["detail_only"] == 1


def test_empty_views_and_links_to_both_quality_reports(tmp_path):
    data = _data()
    data.update(rows=[], observations=[], lineage={"rows": []})
    path = write_dataset(data, tmp_path / "tables/demo/dataset")
    write_dataset(data, path.parent / "legacy")
    write_index(tmp_path, {"documents": [{"id": "sample", "outputs": [
        {"name": "<img src=x>", "path": "tables/demo/dataset", "partial": True}]}]})
    parser = Tags()
    parser.feed((tmp_path / "index.html").read_text("utf8"))
    assert sum(link.endswith("quality.html") for link in parser.links) == 2
    assert all((tmp_path / link).is_file() for link in parser.links)
    page = (path / "quality.html").read_text("utf8")
    assert "C 级 · 0 条" in page and "无记录" in page
